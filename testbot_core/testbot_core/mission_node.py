"""임무 엔진을 ROS2에 붙이는 어댑터.

    mission.yaml -> MissionEngine --(Nav2Backend)--> Nav2 액션
        go_to  -> navigate_to_pose,  drive -> drive_on_heading / backup,  rotate -> spin
    /mission/start|stop|pause|resume  (std_srvs/Trigger)   <- 제어
    /mission/status                   (std_msgs/String, JSON) -> 현재 상태
    /mission/graph                    (std_msgs/String, JSON) -> 상태 그래프(웹 뷰어/편집기용)
    /mission/load                     (std_msgs/String, JSON) <- 임무 적용/저장/열기 요청
    /mission/load_result              (std_msgs/String, JSON) -> 위 요청의 결과(오류 목록 포함)
    /mission/safety                   (std_msgs/String, JSON) -> 충돌 감시기 상태(clear/slow/stop/off), 장애물 대기 누적
    /mission/list                     (std_srvs/Trigger)      -> 저장된 임무 이름 목록
"""
import json
import math
import os
import re

from action_msgs.msg import GoalStatus
from ament_index_python.packages import get_package_share_directory
from geometry_msgs.msg import PoseStamped, Twist
from builtin_interfaces.msg import Duration
from nav2_msgs.action import BackUp, DriveOnHeading, NavigateToPose, Spin
import rclpy
from rclpy.action import ActionClient
from rclpy.node import Node
from std_msgs.msg import String
from std_srvs.srv import Trigger
from tf2_ros import Buffer, TransformException, TransformListener
import yaml

from testbot_core import mapio
from testbot_core.engine import Mission, MissionEngine, MissionError
from testbot_core.safety import SafetyTracker

NAME_RE = re.compile(r'^[\w\-]{1,48}$')          # 파일 이름으로 쓰는 임무 이름(한글 허용, 경로 문자 불가)
AUTO = ('', 'auto')

# Nav2 액션 이름과 종류. drive는 방향에 따라 둘 중 하나를 씁니다.
ACTION_SPECS = {
    'navigate_to_pose': NavigateToPose,
    'drive_on_heading': DriveOnHeading,
    'backup': BackUp,
    'spin': Spin,
}


class _Goal:
    """Nav2 목표 하나의 진행 상태. 엔진은 이 객체를 handle로만 다룹니다."""

    def __init__(self, kind, params):
        self.kind = kind
        self.params = params
        self.state = 'pending'
        self.feedback = {}
        self.goal_handle = None
        self.sent = False
        self.cancel_requested = False

    @property
    def action(self):
        if self.kind == 'go_to':
            return 'navigate_to_pose'
        if self.kind == 'rotate':
            return 'spin'
        return 'drive_on_heading' if self.params['distance'] > 0 else 'backup'


def _duration(seconds):
    sec = int(seconds)
    return Duration(sec=sec, nanosec=int((seconds - sec) * 1e9))


class Nav2Backend:
    def __init__(self, node, pose_fn=None):
        self._node = node
        self._pose_fn = pose_fn          # () -> (x, y, yaw) in map 프레임 또는 None. 엔진의 도착 판정에 씀
        self._clients = {name: ActionClient(node, spec, name) for name, spec in ACTION_SPECS.items()}
        self._pubs = {}

    def prepare(self, mission):
        # publish 상태가 쓸 토픽은 미리 만들어 둬야 구독자와 연결된 뒤에 첫 메시지가 나갑니다.
        for s in mission.states.values():
            if s.type == 'publish':
                self._publisher(s.params['topic'])

    def _publisher(self, topic):
        if topic not in self._pubs:
            self._pubs[topic] = self._node.create_publisher(String, topic, 10)
        return self._pubs[topic]

    # ---- Backend 인터페이스 ----------------------------------------------
    def robot_pose(self):
        return self._pose_fn() if self._pose_fn else None

    def send_goal(self, kind, params):
        g = _Goal(kind, params)
        self._try_send(g)
        return g

    def goal_state(self, g):
        # Nav2가 아직 안 떠 있었다면 뜰 때까지 계속 다시 보냅니다. 제한 시간은 엔진의 timeout이 맡습니다.
        if not g.sent and not g.cancel_requested:
            self._try_send(g)
        return g.state

    def goal_feedback(self, g):
        return dict(g.feedback)

    def cancel_goal(self, g):
        g.cancel_requested = True
        if g.goal_handle is not None:
            g.goal_handle.cancel_goal_async()

    def publish_text(self, topic, text):
        self._publisher(topic).publish(String(data=text))

    # ---- 내부 -------------------------------------------------------------
    def _build_goal(self, g):
        p = g.params
        if g.kind == 'go_to':
            pose = p['pose']
            goal = NavigateToPose.Goal()
            goal.pose = PoseStamped()
            goal.pose.header.frame_id = pose['frame']
            goal.pose.header.stamp = self._node.get_clock().now().to_msg()
            goal.pose.pose.position.x = pose['x']
            goal.pose.pose.position.y = pose['y']
            goal.pose.pose.orientation.z = math.sin(pose['yaw'] / 2.0)
            goal.pose.pose.orientation.w = math.cos(pose['yaw'] / 2.0)
            return goal
        if g.kind == 'rotate':
            rad = math.radians(p['degrees'])
            goal = Spin.Goal()
            goal.target_yaw = float(rad)                        # 현재 방향 기준 상대 각도, 양수 = 왼쪽
            goal.time_allowance = _duration(abs(rad) / 0.3 + 10.0)
            return goal
        # drive: 앞/뒤는 액션이 다릅니다(backup은 거리와 속도를 양수로 받아 스스로 뒤로 감)
        dist, speed = abs(p['distance']), p['speed']
        goal = (DriveOnHeading if p['distance'] > 0 else BackUp).Goal()
        goal.target.x = float(dist)
        goal.speed = float(speed)
        goal.time_allowance = _duration(dist / speed * 2.0 + 10.0)
        return goal

    def _try_send(self, g):
        client = self._clients[g.action]
        if not client.server_is_ready():
            return
        g.sent = True
        future = client.send_goal_async(
            self._build_goal(g), feedback_callback=lambda fb, g=g: self._on_feedback(g, fb))
        future.add_done_callback(lambda f, g=g: self._on_response(g, f))

    def _on_feedback(self, g, msg):
        fb = msg.feedback
        if g.kind == 'go_to':
            g.feedback = {'distance_remaining': round(float(fb.distance_remaining), 3),
                          'recoveries': int(fb.number_of_recoveries)}
        elif g.kind == 'drive':
            g.feedback = {'distance_remaining': round(max(0.0, abs(g.params['distance']) - fb.distance_traveled), 3)}
        else:
            done = abs(math.degrees(fb.angular_distance_traveled))
            g.feedback = {'angle_remaining': round(max(0.0, abs(g.params['degrees']) - done), 1)}

    def _on_response(self, g, future):
        handle = future.result()
        if not handle.accepted:
            g.state = 'failed'
            return
        g.goal_handle = handle
        g.state = 'active'
        if g.cancel_requested:
            handle.cancel_goal_async()
        handle.get_result_async().add_done_callback(lambda f, g=g: self._on_result(g, f))

    def _on_result(self, g, future):
        status = future.result().status
        if status == GoalStatus.STATUS_SUCCEEDED:
            g.state = 'succeeded'
        elif status == GoalStatus.STATUS_CANCELED:
            g.state = 'canceled'
        else:
            g.state = 'failed'


class MissionNode(Node):
    def __init__(self):
        super().__init__('mission_node')
        self._sample_dir = os.path.join(get_package_share_directory('testbot_core'), 'missions')
        default_file = os.path.join(self._sample_dir, 'demo.yaml')
        # 'auto'면 마지막에 저장/열어 둔 임무, 없으면 기본 예제로 시작합니다.
        self.declare_parameter('mission_file', 'auto')
        self.declare_parameter('missions_dir', '~/testbot_missions')
        self.declare_parameter('autostart', False)
        self.declare_parameter('tick_rate', 10.0)
        self.declare_parameter('status_rate', 2.0)
        # 웹 지도 패널용. Nav2가 쓰는 지도 yaml과 같은 파일을 가리켜야 화면과 실제가 맞습니다.
        self.declare_parameter('map_yaml_file', '')
        self.declare_parameter('map_frame', 'map')
        self.declare_parameter('base_frame', 'base_footprint')
        self.declare_parameter('pose_rate', 5.0)
        # 충돌 감시기(nav2_safe.launch.py)의 속도 입력/출력 토픽. 둘을 비교해서 감시기가 속도를 깎는지 압니다.
        self.declare_parameter('safety_in_topic', 'cmd_vel_smoothed')
        self.declare_parameter('safety_out_topic', 'cmd_vel')
        self.declare_parameter('safety_node', 'collision_monitor')

        self.current_name = None
        self.mission, path = self._initial_mission(self.get_parameter('mission_file').value, default_file)
        for w in self.mission.warnings:
            self.get_logger().warn(w)
        self.get_logger().info(
            f"임무 '{self.mission.name}' 로드 ({len(self.mission.states)}개 상태): {path}")

        # 웹 브릿지(rosbridge)가 transient_local 래치 메시지를 못 받는 경우가 있어서,
        # 그래프는 일반 QoS로 주기적으로 다시 보냅니다.
        self._status_pub = self.create_publisher(String, '/mission/status', 10)
        self._graph_pub = self.create_publisher(String, '/mission/graph', 10)
        self._graph_json = json.dumps(self.mission.to_graph(), ensure_ascii=False)

        # 로봇의 map 프레임 위치를 TF에서 직접 읽어 내보냅니다. AMCL 토픽은 값이 바뀔 때만 나오고
        # 래치(transient_local) QoS라서 웹 브릿지가 놓칠 수 있어서, 일정 주기로 나오는 별도 토픽을 씁니다.
        self._pose_pub = self.create_publisher(String, '/mission/robot_pose', 10)
        self._tf_buffer = Buffer()
        self._tf_listener = TransformListener(self._tf_buffer, self)
        self.create_timer(1.0 / float(self.get_parameter('pose_rate').value), self._publish_pose)
        self.create_service(Trigger, '/mission/get_map', self._get_map)
        self._map_cache = None          # (경로, 수정시각, json 문자열)

        # 장애물 때문에 멈췄는지/느려졌는지: 감시기 입력(cmd_vel_smoothed)과 출력(cmd_vel)을 비교 (safety.py)
        self._safety = SafetyTracker()
        self._safety_pub = self.create_publisher(String, '/mission/safety', 10)
        self.create_subscription(Twist, self.get_parameter('safety_in_topic').value,
                                 lambda m: self._safety.on_input(self._now(), m.linear.x, m.angular.z), 10)
        self.create_subscription(Twist, self.get_parameter('safety_out_topic').value,
                                 lambda m: self._safety.on_output(self._now(), m.linear.x, m.angular.z), 10)
        self.create_timer(0.2, self._publish_safety)

        self._backend = Nav2Backend(self, pose_fn=self._robot_pose)
        self._backend.prepare(self.mission)
        self.engine = MissionEngine(
            self.mission, self._backend,
            clock=lambda: self.get_clock().now().nanoseconds * 1e-9,
            on_event=self._on_event)

        for name, fn in (('start', self.engine.start), ('stop', self.engine.stop),
                         ('pause', self.engine.pause), ('resume', self.engine.resume)):
            self.create_service(Trigger, f'/mission/{name}', self._make_handler(fn))

        # 웹 편집기에서 임무를 만들어 적용/저장/열기
        self._load_pub = self.create_publisher(String, '/mission/load_result', 10)
        self.create_subscription(String, '/mission/load', self._on_load, 10)
        self.create_service(Trigger, '/mission/list', self._list_missions)

        self._last_pub_seq = -1
        self.create_timer(1.0 / float(self.get_parameter('tick_rate').value), self._tick)
        self.create_timer(1.0 / float(self.get_parameter('status_rate').value), self._publish_status)
        self.create_timer(2.0, self._publish_graph)
        self._publish_graph()
        self._publish_status()

        if self.get_parameter('autostart').value:
            self._autostart = self.create_timer(1.0, self._autostart_once)

    # ---- 임무 파일 -------------------------------------------------------
    def _user_dir(self):
        return os.path.expanduser(self.get_parameter('missions_dir').value)

    def _find_mission(self, name):
        """저장된 임무 이름 -> 파일 경로. 내가 저장한 것이 같은 이름의 예제보다 우선합니다."""
        for d in (self._user_dir(), self._sample_dir):
            path = os.path.join(d, name + '.yaml')
            if NAME_RE.fullmatch(name) and os.path.isfile(path):
                return path
        return None

    def _names_in(self, d):
        try:
            return sorted(f[:-5] for f in os.listdir(d) if f.endswith('.yaml') and NAME_RE.fullmatch(f[:-5]))
        except OSError:
            return []

    def _initial_mission(self, param, default_file):
        if param not in AUTO:
            return Mission.load(param), param           # 직접 지정한 파일은 틀리면 바로 실패시킴
        last = os.path.join(self._user_dir(), '.last')
        try:
            with open(last, encoding='utf-8') as f:
                path = self._find_mission(f.read().strip())
            if path:
                mission = Mission.load(path)
                self.current_name = os.path.basename(path)[:-5]
                return mission, path
        except (OSError, MissionError, yaml.YAMLError) as exc:
            if not isinstance(exc, FileNotFoundError):
                self.get_logger().warn(f'마지막 임무를 못 읽어 기본 예제로 시작합니다: {exc}')
        return Mission.load(default_file), default_file

    def _remember(self, name):
        """다음 실행 때 이 임무로 시작하도록 기록. 이미 적용된 뒤라 실패해도 임무 적용 자체는 성공으로 둡니다."""
        try:
            os.makedirs(self._user_dir(), exist_ok=True)
            with open(os.path.join(self._user_dir(), '.last'), 'w', encoding='utf-8') as f:
                f.write(name)
        except OSError as exc:
            self.get_logger().warn(f'마지막 임무 기록 실패: {exc}')

    def _list_missions(self, request, response):
        response.success = True
        response.message = json.dumps({'current': self.current_name, 'user': self._names_in(self._user_dir()),
                                       'samples': self._names_in(self._sample_dir)}, ensure_ascii=False)
        return response

    def _on_load(self, msg):
        result = {'id': None, 'ok': False, 'message': '', 'errors': [], 'warnings': [], 'name': None}
        try:
            req = json.loads(msg.data)
            result['id'] = req.get('id')
            self._handle_load(req, result)
        except (ValueError, AttributeError, TypeError) as exc:
            result['message'] = f'요청을 해석할 수 없습니다: {exc}'
        except OSError as exc:
            result['message'] = f'파일 처리 실패: {exc}'
        self._load_pub.publish(String(data=json.dumps(result, ensure_ascii=False)))

    def _handle_load(self, req, result):
        if self.engine.status in (self.engine.RUNNING, self.engine.PAUSED):
            result['message'] = '임무가 실행 중입니다. 먼저 정지한 뒤 적용하세요'
            return
        name = None
        if req.get('open') is not None:
            name = str(req['open'])
            path = self._find_mission(name)
            if path is None:
                result['message'] = f"'{name}' 임무를 찾을 수 없습니다"
                return
            with open(path, encoding='utf-8') as f:
                data = yaml.safe_load(f)
        else:
            data = req.get('mission')
            if not isinstance(data, dict):
                result['message'] = "'mission' 또는 'open'이 필요합니다"
                return
        try:
            mission = Mission.from_dict(data)
        except MissionError as exc:
            result['message'] = f'임무에 문제가 {len(exc.errors)}개 있습니다'
            result['errors'] = exc.errors
            return

        save_as = req.get('save_as')
        if save_as is not None:
            if not isinstance(save_as, str) or not NAME_RE.fullmatch(save_as):
                result['message'] = '저장 이름은 글자·숫자·밑줄·하이픈만 48자까지 쓸 수 있습니다'
                return
            os.makedirs(self._user_dir(), exist_ok=True)
            out = mission.to_dict()
            out['mission']['name'] = save_as
            tmp = os.path.join(self._user_dir(), f'.{save_as}.tmp')
            with open(tmp, 'w', encoding='utf-8') as f:
                yaml.safe_dump(out, f, allow_unicode=True, sort_keys=False)
            os.replace(tmp, os.path.join(self._user_dir(), save_as + '.yaml'))     # 쓰다 끊겨도 기존 파일이 안 깨지게
            mission.name = save_as
            name = save_as

        ok, message = self.engine.set_mission(mission)
        if not ok:
            result['message'] = message
            return
        self.mission = mission
        self.current_name = name
        self._backend.prepare(mission)
        self._graph_json = json.dumps(mission.to_graph(), ensure_ascii=False)
        if name:
            self._remember(name)
        self._publish_graph()
        self._publish_status()
        for w in mission.warnings:
            self.get_logger().warn(w)
        self.get_logger().info(f"임무 '{mission.name}' 적용 ({len(mission.states)}개 상태)"
                               + (f", 저장: {name}.yaml" if save_as else ''))
        result.update(ok=True, message=message + (f" · {name}.yaml로 저장" if save_as else ''),
                      warnings=list(mission.warnings), name=mission.name)

    def _make_handler(self, fn):
        def handler(request, response):
            response.success, response.message = fn()
            if response.success and fn == self.engine.start:
                self._safety.reset()            # 장애물 대기 누적은 실행마다 새로 셈
            self._publish_status()
            return response
        return handler

    def _autostart_once(self):
        self._autostart.cancel()
        self.engine.start()

    def _tick(self):
        self.engine.tick()
        if self.engine.seq != self._last_pub_seq:       # 전이가 있었으면 주기를 안 기다리고 바로 알림
            self._publish_status()

    def _publish_status(self):
        self._last_pub_seq = self.engine.seq
        self._status_pub.publish(
            String(data=json.dumps(self.engine.get_status(), ensure_ascii=False)))

    def _publish_graph(self):
        self._graph_pub.publish(String(data=self._graph_json))

    def _robot_pose(self):
        """map 프레임에서의 로봇 (x, y, yaw). 변환이 없으면 None (보통 AMCL 초기 위치가 아직 없는 경우)."""
        try:
            t = self._tf_buffer.lookup_transform(self.get_parameter('map_frame').value,
                                                 self.get_parameter('base_frame').value, rclpy.time.Time())
        except TransformException:
            return None
        q = t.transform.rotation
        yaw = math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))
        return t.transform.translation.x, t.transform.translation.y, yaw

    def _now(self):
        return self.get_clock().now().nanoseconds * 1e-9

    def _publish_safety(self):
        t = self._now()
        self._safety.tick(t)
        monitor = self.get_parameter('safety_node').value in self.get_node_names()
        snap = self._safety.snapshot(t)
        if not monitor:
            snap = {**snap, 'state': 'off', 'for': 0.0, 'ratio': 1.0}
        snap['monitor'] = monitor
        self._safety_pub.publish(String(data=json.dumps(snap)))

    def _publish_pose(self):
        pose = self._robot_pose()
        if pose:
            data = {'valid': True, 'x': round(pose[0], 4), 'y': round(pose[1], 4), 'yaw': round(pose[2], 4)}
        else:
            data = {'valid': False, 'reason': f"{self.get_parameter('map_frame').value} -> "
                                              f"{self.get_parameter('base_frame').value} 변환 없음"}
        self._pose_pub.publish(String(data=json.dumps(data)))

    def _get_map(self, request, response):
        path = self.get_parameter('map_yaml_file').value
        if not path:
            response.success, response.message = False, 'map_yaml_file 파라미터가 비어 있습니다'
            return response
        try:
            mtime = os.path.getmtime(path)
            if self._map_cache is None or self._map_cache[:2] != (path, mtime):
                msg = mapio.map_message(path)
                if len(msg['origin']) > 2 and abs(msg['origin'][2]) > 1e-6:
                    self.get_logger().warn('지도 origin의 yaw가 0이 아닙니다. 웹 지도는 회전을 반영하지 않습니다.')
                self._map_cache = (path, mtime, json.dumps(msg))
                self.get_logger().info(f"지도 전송 준비: {path} ({msg['width']}x{msg['height']})")
            response.success, response.message = True, self._map_cache[2]
        except (mapio.MapError, OSError) as exc:
            self.get_logger().error(f'지도 읽기 실패: {exc}')
            response.success, response.message = False, str(exc)
        return response

    def _on_event(self, e):
        log, kind = self.get_logger(), e['kind']
        if kind == 'enter':
            log.info(f"상태 진입: {e['state']}")
        elif kind == 'transition':
            log.info(f"{e['source']} --{e['outcome']}--> {e['target']}")
        elif kind == 'retry':
            log.warn(f"재시도 {e['attempt']}회: {e['state']} ({e['reason']})")
        elif kind == 'finish':
            log.info(f"임무 종료: {e['result']}")
        else:
            log.info(f'임무 {kind}')

    def shutdown_cleanup(self):
        try:
            self.engine.stop()          # 진행 중인 Nav2 목표를 취소해서 로봇을 세웁니다
        except Exception as exc:        # noqa: BLE001  종료 중이라 컨텍스트가 이미 닫혔을 수 있음
            self.get_logger().debug(f'종료 정리 중 무시된 오류: {exc}')


def main(args=None):
    rclpy.init(args=args)
    try:
        node = MissionNode()
    except (MissionError, OSError, yaml.YAMLError) as exc:
        logger = rclpy.logging.get_logger('mission_node')
        for line in getattr(exc, 'errors', [str(exc)]):
            logger.error(line)
        rclpy.shutdown()
        return 1
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.shutdown_cleanup()
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
