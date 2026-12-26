"""임무 엔진: ROS에 의존하지 않는 순수 Python 코어.

임무는 상태 그래프이고, 엔진은 바깥(ROS 노드)이 일정 주기로 tick()을 불러줄 때마다
현재 상태를 한 걸음씩 진행합니다. 블로킹 대기가 없으므로 단일 스레드로 충분합니다.

Backend(실제로는 Nav2 어댑터, 테스트에서는 가짜)가 구현해야 하는 메서드:
    send_goal(kind: 'go_to'|'drive'|'rotate', params: dict) -> handle
    goal_state(handle) -> 'pending' | 'active' | 'succeeded' | 'failed' | 'canceled'
    goal_feedback(handle) -> dict
    cancel_goal(handle) -> None
    publish_text(topic: str, text: str) -> None
"""
from collections import deque
from dataclasses import dataclass, field
import math

# 상태 종류별로 낼 수 있는 결과(outcome). 모든 결과에 대해 전이를 적어야 합니다.
ACTION_OUTCOMES = ('succeeded', 'failed', 'canceled', 'timeout')
# Nav2에 목표를 보내고 결과를 기다리는 상태들. go_to는 절대 좌표, drive/rotate는 현재 위치 기준 상대 이동입니다.
ACTION_TYPES = ('go_to', 'drive', 'rotate')
STATE_TYPES = {
    'go_to': ACTION_OUTCOMES,
    'drive': ACTION_OUTCOMES,
    'rotate': ACTION_OUTCOMES,
    'wait': ('done',),
    'publish': ('done',),
}
DEFAULT_DRIVE_SPEED = 0.15      # m/s
DEFAULT_XY_TOLERANCE = 0.25     # m   go_to 도착으로 치는 거리 오차
DEFAULT_YAW_TOLERANCE_DEG = 20.0  # 도   go_to 도착으로 치는 방향 오차 (None이면 방향 무시)


class MissionError(ValueError):
    """임무 파일 검증 실패. errors에 모든 문제가 모여 있습니다."""

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__('; '.join(self.errors))


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


@dataclass
class StateDef:
    name: str
    type: str
    params: dict
    transitions: dict
    timeout: float = None       # 한 번 시도의 제한 시간(초)
    retry: int = 0              # 실패/시간 초과 뒤 다시 시도하는 횟수. -1 = 끝없이 (give_up_after나 stop까지)
    retry_wait: float = 0.0     # 다시 시도하기 전에 기다리는 시간(초). 장애물이 치워질 틈을 줌
    give_up_after: float = None  # 첫 시도부터 이 시간(초)이 지나면 더 시도하지 않고 'timeout'으로 끝냄

    def detail(self):
        if self.type == 'go_to':
            p = self.params['pose']
            return f"({p['x']:g}, {p['y']:g})"
        if self.type == 'drive':
            d = self.params['distance']
            return f"{'전진' if d > 0 else '후진'} {abs(d):g} m"
        if self.type == 'rotate':
            a = self.params['degrees']
            return f"{'좌' if a > 0 else '우'}회전 {abs(a):g}°"
        if self.type == 'wait':
            return f"{self.params['seconds']:g}s"
        return self.params['topic']


@dataclass
class Mission:
    name: str
    initial: str
    outcomes: list
    states: dict
    warnings: list = field(default_factory=list)
    layout: dict = field(default_factory=dict)      # 편집기용 노드 위치 {이름: {x, y}}. 실행에는 쓰이지 않음

    @classmethod
    def load(cls, path):
        import yaml
        with open(path, encoding='utf-8') as f:
            return cls.from_dict(yaml.safe_load(f))

    @classmethod
    def from_dict(cls, data):
        errors = []
        if not isinstance(data, dict) or not isinstance(data.get('mission'), dict):
            raise MissionError(["최상위에 'mission:' 항목이 필요합니다"])
        m = data['mission']

        outcomes = m.get('outcomes')
        if (not isinstance(outcomes, list) or not outcomes
                or not all(isinstance(o, str) for o in outcomes)):
            errors.append("outcomes: 종료 결과 이름 목록이 필요합니다 (예: [finished, aborted])")
            outcomes = []

        raw_states = m.get('states')
        if not isinstance(raw_states, dict) or not raw_states:
            errors.append('states: 상태가 하나 이상 필요합니다')
            raw_states = {}

        states = {}
        for name, raw in raw_states.items():
            sd = cls._parse_state(str(name), raw, errors)
            if sd is not None:
                states[sd.name] = sd

        for name in states:
            if name in outcomes:
                errors.append(f"'{name}': 상태 이름이 종료 결과 이름과 겹칩니다")

        # 정의는 됐지만 파싱에 실패한 상태는 이미 위에서 오류로 보고됐으므로,
        # "없는 상태" 오류를 연쇄로 또 내지 않도록 선언된 이름 기준으로 확인합니다.
        declared = {str(n) for n in raw_states}
        initial = m.get('initial')
        if str(initial) not in declared:
            errors.append(f"initial: '{initial}' 상태가 없습니다")

        for sd in states.values():
            for outcome, target in sd.transitions.items():
                if target not in declared and target not in outcomes:
                    errors.append(
                        f"{sd.name}.{outcome}: 전이 대상 '{target}'이(가) 상태도 종료 결과도 아닙니다")

        if errors:
            raise MissionError(errors)

        mission = cls(name=str(m.get('name', 'mission')), initial=str(initial),
                      outcomes=list(outcomes), states=states,
                      layout=cls._parse_layout(m.get('layout')))
        reachable = mission._reachable()
        for name in states:
            if name not in reachable:
                mission.warnings.append(f"'{name}' 상태는 initial에서 도달할 수 없습니다")
        return mission

    @staticmethod
    def _parse_layout(raw):
        layout = {}
        if isinstance(raw, dict):
            for name, pos in raw.items():
                if isinstance(pos, dict) and _is_num(pos.get('x')) and _is_num(pos.get('y')):
                    layout[str(name)] = {'x': float(pos['x']), 'y': float(pos['y'])}
        return layout

    @staticmethod
    def _parse_state(name, raw, errors):
        if not isinstance(raw, dict):
            errors.append(f'{name}: 상태 정의는 key: value 형태여야 합니다')
            return None
        stype = raw.get('type')
        if stype not in STATE_TYPES:
            errors.append(f"{name}: type '{stype}'을(를) 알 수 없습니다 (가능: {', '.join(STATE_TYPES)})")
            return None

        ok = True
        params = {}
        if stype == 'go_to':
            pose = raw.get('pose')
            if (not isinstance(pose, dict) or not _is_num(pose.get('x'))
                    or not _is_num(pose.get('y'))):
                errors.append(f'{name}: go_to에는 pose: {{x: 숫자, y: 숫자}}가 필요합니다')
                ok = False
            else:
                yaw = pose.get('yaw', 0.0)
                if not _is_num(yaw):
                    errors.append(f'{name}: pose.yaw는 숫자여야 합니다')
                    ok = False
                params['pose'] = {'x': float(pose['x']), 'y': float(pose['y']),
                                  'yaw': float(yaw) if _is_num(yaw) else 0.0,
                                  'frame': str(pose.get('frame', 'map'))}
            # 도착 판정: Nav2가 성공을 알려 주기 전이라도 로봇이 이 범위 안에 들어오면 엔진이 도착으로 처리합니다.
            xy_tol = raw.get('xy_tolerance', DEFAULT_XY_TOLERANCE)
            if not _is_num(xy_tol) or not 0 < xy_tol <= 5:
                errors.append(f'{name}: xy_tolerance는 0보다 크고 5 이하인 미터여야 합니다')
                ok = False
            yaw_tol = raw.get('yaw_tolerance_deg', DEFAULT_YAW_TOLERANCE_DEG) if 'yaw_tolerance_deg' in raw \
                else DEFAULT_YAW_TOLERANCE_DEG
            if yaw_tol is not None and (not _is_num(yaw_tol) or not 0 < yaw_tol <= 180):
                errors.append(f'{name}: yaw_tolerance_deg는 0보다 크고 180 이하인 각도여야 합니다 (null이면 방향을 보지 않음)')
                ok = False
            if ok:
                params['xy_tolerance'] = float(xy_tol)
                params['yaw_tolerance_deg'] = None if yaw_tol is None else float(yaw_tol)
        elif stype == 'drive':
            dist, speed = raw.get('distance'), raw.get('speed', DEFAULT_DRIVE_SPEED)
            if not _is_num(dist) or dist == 0 or abs(dist) > 20:
                errors.append(f'{name}: drive에는 distance(0이 아닌 미터, 양수=전진 음수=후진, 20 이하)가 필요합니다')
                ok = False
            if not _is_num(speed) or not 0 < speed <= 1.0:
                errors.append(f'{name}: drive의 speed는 0보다 크고 1 이하인 m/s여야 합니다')
                ok = False
            if ok:
                params = {'distance': float(dist), 'speed': float(speed)}
        elif stype == 'rotate':
            deg = raw.get('degrees')
            if not _is_num(deg) or deg == 0 or abs(deg) > 720:
                errors.append(f'{name}: rotate에는 degrees(0이 아닌 각도, 양수=왼쪽 음수=오른쪽, 720 이하)가 필요합니다')
                ok = False
            else:
                params['degrees'] = float(deg)
        elif stype == 'wait':
            sec = raw.get('seconds')
            if not _is_num(sec) or sec < 0:
                errors.append(f'{name}: wait에는 seconds(0 이상 숫자)가 필요합니다')
                ok = False
            else:
                params['seconds'] = float(sec)
        else:
            topic, text = raw.get('topic'), raw.get('text')
            if not isinstance(topic, str) or not topic.startswith('/'):
                errors.append(f"{name}: publish에는 topic('/'로 시작)이 필요합니다")
                ok = False
            if not isinstance(text, str):
                errors.append(f'{name}: publish에는 text(문자열)가 필요합니다')
                ok = False
            if ok:
                params = {'topic': topic, 'text': text}

        timeout, retry = raw.get('timeout'), raw.get('retry', 0)
        retry_wait, give_up = raw.get('retry_wait', 0), raw.get('give_up_after')
        if stype not in ACTION_TYPES:
            if any(k in raw for k in ('timeout', 'retry', 'retry_wait', 'give_up_after')):
                errors.append(f'{name}: timeout/retry/retry_wait/give_up_after는 go_to/drive/rotate에서만 쓸 수 있습니다')
                ok = False
        else:
            if timeout is not None and (not _is_num(timeout) or timeout <= 0):
                errors.append(f'{name}: timeout은 0보다 큰 숫자여야 합니다')
                ok = False
            if not isinstance(retry, int) or isinstance(retry, bool) or retry < -1:
                errors.append(f'{name}: retry는 0 이상의 정수여야 합니다 (-1이면 끝없이 다시 시도)')
                ok = False
            if not _is_num(retry_wait) or retry_wait < 0:
                errors.append(f'{name}: retry_wait는 0 이상의 숫자(초)여야 합니다')
                ok = False
            if give_up is not None and (not _is_num(give_up) or give_up <= 0):
                errors.append(f'{name}: give_up_after는 0보다 큰 숫자(초)여야 합니다')
                ok = False

        transitions = raw.get('transitions')
        if not isinstance(transitions, dict):
            errors.append(f'{name}: transitions가 필요합니다')
            return None
        valid = STATE_TYPES[stype]
        for outcome in transitions:
            if outcome not in valid:
                errors.append(f"{name}: '{outcome}'은(는) {stype}의 결과가 아닙니다 (가능: {', '.join(valid)})")
                ok = False
        for outcome in valid:
            if outcome not in transitions:
                errors.append(f"{name}: '{outcome}' 결과에 대한 전이가 없습니다")
                ok = False
        if not ok:
            return None

        return StateDef(name=name, type=stype, params=params,
                        transitions={k: str(v) for k, v in transitions.items()},
                        timeout=float(timeout) if timeout is not None else None,
                        retry=retry if stype in ACTION_TYPES else 0,
                        retry_wait=float(retry_wait) if stype in ACTION_TYPES else 0.0,
                        give_up_after=float(give_up) if give_up is not None and stype in ACTION_TYPES else None)

    def _reachable(self):
        seen, stack = set(), [self.initial]
        while stack:
            n = stack.pop()
            if n in seen or n not in self.states:
                continue
            seen.add(n)
            stack.extend(self.states[n].transitions.values())
        return seen

    def to_dict(self):
        """from_dict()가 다시 읽을 수 있는 yaml/JSON 호환 dict (편집기 저장용)."""
        states = {}
        for s in self.states.values():
            d = {'type': s.type}
            if s.type == 'go_to':
                p = s.params['pose']
                d['pose'] = {'x': p['x'], 'y': p['y'], 'yaw': p['yaw']}
                if p['frame'] != 'map':
                    d['pose']['frame'] = p['frame']
                d['xy_tolerance'] = s.params['xy_tolerance']
                d['yaw_tolerance_deg'] = s.params['yaw_tolerance_deg']
            else:
                d.update(s.params)
            if s.type in ACTION_TYPES:
                if s.timeout is not None:
                    d['timeout'] = s.timeout
                if s.retry:
                    d['retry'] = s.retry
                if s.retry_wait:
                    d['retry_wait'] = s.retry_wait
                if s.give_up_after is not None:
                    d['give_up_after'] = s.give_up_after
            d['transitions'] = dict(s.transitions)
            states[s.name] = d
        m = {'name': self.name, 'initial': self.initial, 'outcomes': list(self.outcomes), 'states': states}
        if self.layout:
            m['layout'] = {k: dict(v) for k, v in self.layout.items()}
        return {'mission': m}

    def to_graph(self):
        """웹 뷰어/편집기가 그릴 수 있는 JSON 호환 dict."""
        nodes = []
        for s in self.states.values():
            nodes.append({'id': s.name, 'kind': 'state', 'type': s.type,
                          'detail': s.detail(), 'timeout': s.timeout, 'retry': s.retry,
                          'retry_wait': s.retry_wait, 'give_up_after': s.give_up_after,
                          'params': {k: (dict(v) if isinstance(v, dict) else v) for k, v in s.params.items()},
                          'pose': dict(s.params['pose']) if s.type == 'go_to' else None,
                          'ui': self.layout.get(s.name)})
        for o in self.outcomes:
            nodes.append({'id': o, 'kind': 'outcome', 'type': 'outcome', 'ui': self.layout.get(o)})
        edges = [{'from': s.name, 'to': t, 'outcome': o}
                 for s in self.states.values() for o, t in s.transitions.items()]
        return {'name': self.name, 'initial': self.initial, 'nodes': nodes, 'edges': edges}


class MissionEngine:
    IDLE, RUNNING, PAUSED, FINISHED, STOPPED = 'idle', 'running', 'paused', 'finished', 'stopped'

    def __init__(self, mission, backend, clock, on_event=None, history_len=20):
        self.mission = mission
        self._backend = backend
        self._clock = clock
        self._on_event = on_event
        self._history = deque(maxlen=history_len)
        self.status = self.IDLE
        self.state = None
        self.result = None
        self.seq = 0
        self._handle = None
        self._state_time = 0.0      # 지금 시도를 시작한 뒤 경과 시간 (timeout 기준)
        self._total_time = 0.0      # 이 상태에 처음 들어온 뒤 경과 시간 (give_up_after 기준, 재시도해도 안 지워짐)
        self._wait_left = None      # 재시도 전 대기가 남은 시간. None이면 대기 중이 아님
        self._give_up = False
        self._override = None       # drive/rotate 재시도 때 보낼, 이미 간 만큼 뺀 파라미터
        self._attempt = 0
        self._last_tick = None

    # ---- 제어 -------------------------------------------------------------
    def set_mission(self, mission):
        """실행 중이 아닐 때만 임무를 통째로 바꿉니다. 실패하면 (False, 이유)."""
        if self.status in (self.RUNNING, self.PAUSED):
            return False, '실행 중에는 임무를 바꿀 수 없습니다. 먼저 정지하세요'
        self.mission = mission
        self.status = self.IDLE
        self.state = None
        self.result = None
        self._handle = None
        self._history.clear()
        self.seq += 1
        return True, f"임무 '{mission.name}' 적용"

    def start(self):
        if self.status in (self.RUNNING, self.PAUSED):
            return False, '이미 실행 중입니다'
        self._history.clear()
        self.result = None
        self._last_tick = self._clock()
        self.status = self.RUNNING
        self._emit('start', mission=self.mission.name)
        self._enter(self.mission.initial)
        return True, f"임무 '{self.mission.name}' 시작"

    def stop(self):
        if self.status not in (self.RUNNING, self.PAUSED):
            return False, '실행 중이 아닙니다'
        self._cancel_active()
        self.status = self.STOPPED
        self.result = 'stopped'
        self.state = None
        self._emit('stop')
        return True, '정지'

    def pause(self):
        if self.status != self.RUNNING:
            return False, '실행 중일 때만 일시정지할 수 있습니다'
        # Nav2 목표는 일시정지가 없으므로 취소하고, 재개 때 같은 목표를 다시 보냅니다.
        self._cancel_active()
        self.status = self.PAUSED
        self._emit('pause', state=self.state.name)
        return True, '일시정지'

    def resume(self):
        if self.status != self.PAUSED:
            return False, '일시정지 상태가 아닙니다'
        self._last_tick = self._clock()
        self.status = self.RUNNING
        if self.state.type in ACTION_TYPES and self._wait_left is None:       # 재시도 대기 중이면 대기가 끝난 뒤에 보냄
            self._handle = self._send(self.state)
        self._emit('resume', state=self.state.name)
        return True, '재개'

    # ---- 진행 -------------------------------------------------------------
    def tick(self):
        now = self._clock()
        dt = max(0.0, now - self._last_tick) if self._last_tick is not None else 0.0
        self._last_tick = now
        if self.status != self.RUNNING:
            return
        self._state_time += dt
        self._total_time += dt
        if self._wait_left is not None:
            self._wait_left -= dt
        outcome = self._poll_state()
        if outcome is not None:
            self._on_outcome(outcome)

    def _poll_state(self):
        sd = self.state
        if sd.type in ACTION_TYPES:
            if sd.give_up_after is not None and self._total_time >= sd.give_up_after:
                if self._handle is not None:
                    self._backend.cancel_goal(self._handle)
                self._give_up = True                      # 더 이상 재시도하지 않고 timeout 전이로
                return 'timeout'
            if self._wait_left is not None:               # 재시도 전 대기: 장애물이 치워질 틈을 줌
                if self._wait_left <= 0:
                    self._wait_left = None
                    self._state_time = 0.0
                    self._handle = self._send(sd)
                return None
            if sd.type == 'go_to' and self._arrived(sd):
                self._backend.cancel_goal(self._handle)          # Nav2는 목표 근처에서 방향을 맞추느라 계속 흔들 수 있어서 여기서 멈춤
                return 'succeeded'
            gs = self._backend.goal_state(self._handle)
            if gs in ('succeeded', 'failed', 'canceled'):
                return gs
            if sd.timeout is not None and self._state_time >= sd.timeout:
                self._backend.cancel_goal(self._handle)
                return 'timeout'
            return None
        if sd.type == 'wait':
            return 'done' if self._state_time >= sd.params['seconds'] else None
        return 'done'

    def _arrived(self, sd):
        """로봇이 go_to 목표의 허용 범위 안인가. 위치를 모르거나 좌표 프레임이 다르면 판단하지 않고 Nav2에 맡깁니다."""
        get_pose = getattr(self._backend, 'robot_pose', None)
        pose = get_pose() if get_pose else None
        goal = sd.params['pose']
        if pose is None or goal['frame'] != 'map':
            return False
        x, y, yaw = pose
        if math.hypot(goal['x'] - x, goal['y'] - y) > sd.params['xy_tolerance']:
            return False
        tol = sd.params['yaw_tolerance_deg']
        if tol is None:
            return True
        err = math.atan2(math.sin(goal['yaw'] - yaw), math.cos(goal['yaw'] - yaw))
        return abs(math.degrees(err)) <= tol

    def get_arrival(self):
        """상태 화면용: 지금 go_to 상태의 남은 오차(거리 m, 방향 도). 알 수 없으면 None."""
        sd = self.state
        get_pose = getattr(self._backend, 'robot_pose', None)
        pose = get_pose() if get_pose else None
        if sd is None or sd.type != 'go_to' or pose is None:
            return None
        goal = sd.params['pose']
        err = math.atan2(math.sin(goal['yaw'] - pose[2]), math.cos(goal['yaw'] - pose[2]))
        return {'distance': round(math.hypot(goal['x'] - pose[0], goal['y'] - pose[1]), 3),
                'yaw_deg': round(math.degrees(err), 1)}

    def _on_outcome(self, outcome):
        sd = self.state
        gave_up, self._give_up = self._give_up, False
        if (sd.type in ACTION_TYPES and outcome in ('failed', 'timeout') and not gave_up
                and (sd.retry < 0 or self._attempt < sd.retry)):
            rem = self._remaining_after_failure(sd)
            if isinstance(rem, float) and rem == 0.0:      # 거의 다 가서 막힌 것 -> 도착으로 처리
                outcome = 'succeeded'
            else:
                if rem is not None:
                    self._override = rem                   # 다음 시도는 이미 간 만큼 뺀 양으로
                self._attempt += 1
                self._emit('retry', state=sd.name, attempt=self._attempt, reason=outcome, wait=sd.retry_wait)
                if sd.retry_wait > 0:
                    self._handle = None
                    self._wait_left = sd.retry_wait
                else:
                    self._enter(sd.name, keep_attempt=True)
                return
        target = sd.transitions[outcome]
        self._history.append({'t': self._clock(), 'from': sd.name, 'outcome': outcome, 'to': target,
                              'dur': round(self._total_time, 2)})
        self._emit('transition', source=sd.name, outcome=outcome, target=target)
        if target in self.mission.outcomes:
            self.status = self.FINISHED
            self.result = target
            self.state = None
            self._handle = None
            self._emit('finish', result=target)
        else:
            self._enter(target)

    def _enter(self, name, keep_attempt=False):
        sd = self.mission.states[name]
        self.state = sd
        self._state_time = 0.0
        self._wait_left = None
        self._give_up = False
        if not keep_attempt:
            self._attempt = 0
            self._total_time = 0.0
            self._override = None
        self._handle = None
        if sd.type in ACTION_TYPES:
            self._handle = self._send(sd)
        elif sd.type == 'publish':
            self._backend.publish_text(sd.params['topic'], sd.params['text'])
        self._emit('enter', state=name)

    def _send(self, sd):
        return self._backend.send_goal(sd.type, self._override if self._override is not None else sd.params)

    def _remaining_after_failure(self, sd):
        """전진/회전은 현재 위치 기준 상대 이동이라 그냥 다시 보내면 이미 간 만큼 또 갑니다.
        실패한 시도의 피드백으로 남은 양만 계산해 다음 시도에 씁니다. (None = 남은 양을 모름 -> 원래 값 그대로)
        남은 양이 허용 오차 이하면 0.0을 돌려줘서 도착한 것으로 칩니다."""
        if sd.type not in ('drive', 'rotate') or self._handle is None:
            return None
        fb = self._backend.goal_feedback(self._handle) or {}
        if sd.type == 'drive' and 'distance_remaining' in fb:
            rem = max(0.0, float(fb['distance_remaining']))
            return 0.0 if rem < 0.03 else {**sd.params, 'distance': math.copysign(rem, sd.params['distance'])}
        if sd.type == 'rotate' and 'angle_remaining' in fb:
            rem = max(0.0, float(fb['angle_remaining']))
            return 0.0 if rem < 2.0 else {**sd.params, 'degrees': math.copysign(rem, sd.params['degrees'])}
        return None

    def _cancel_active(self):
        if self.state is not None and self.state.type in ACTION_TYPES and self._handle is not None:
            self._backend.cancel_goal(self._handle)
        self._handle = None

    def _emit(self, kind, **info):
        self.seq += 1
        if self._on_event is not None:
            self._on_event({'kind': kind, 't': self._clock(), **info})

    # ---- 상태 보고 --------------------------------------------------------
    def get_status(self):
        sd = self.state
        limit = None
        feedback = {}
        if sd is not None:
            if sd.type == 'wait':
                limit = sd.params['seconds']
            elif sd.type in ACTION_TYPES:
                limit = sd.timeout
                if self._handle is not None:
                    feedback = self._backend.goal_feedback(self._handle) or {}
                arrival = self.get_arrival()
                if arrival:
                    feedback = {**feedback, 'arrival': arrival,
                                'arrive_within': {'distance': sd.params['xy_tolerance'], 'yaw_deg': sd.params['yaw_tolerance_deg']}}
        return {
            'mission': self.mission.name,
            'status': self.status,
            'state': sd.name if sd else None,
            'state_type': sd.type if sd else None,
            'state_time': round(self._state_time, 2),
            'total_time': round(self._total_time, 2),
            'limit': limit,
            'attempt': self._attempt,
            'retry': sd.retry if sd else 0,
            'waiting': self._wait_left is not None,
            'retry_in': round(max(0.0, self._wait_left), 1) if self._wait_left is not None else None,
            'give_up_after': sd.give_up_after if sd else None,
            'feedback': feedback,
            'result': self.result,
            'history': list(self._history),
            'seq': self.seq,
            'stamp': self._clock(),
        }
