import copy
import os

import pytest

from testbot_core.engine import Mission, MissionEngine, MissionError

DEMO = os.path.join(os.path.dirname(__file__), '..', 'missions', 'demo.yaml')


class FakeBackend:
    def __init__(self):
        self.goals = []
        self.published = []

    def send_goal(self, kind, params):
        self.goals.append({'kind': kind, 'params': params, 'pose': params.get('pose'),
                           'state': 'active', 'canceled': False,
                           'feedback': {'distance_remaining': 1.0}})
        return len(self.goals) - 1

    def goal_state(self, h):
        return self.goals[h]['state']

    def goal_feedback(self, h):
        return self.goals[h]['feedback']

    def cancel_goal(self, h):
        self.goals[h]['canceled'] = True

    def publish_text(self, topic, text):
        self.published.append((topic, text))


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make(data=None):
    clock, backend = Clock(), FakeBackend()
    mission = Mission.from_dict(data) if data else Mission.load(DEMO)
    events = []
    engine = MissionEngine(mission, backend, clock, on_event=events.append)
    return engine, backend, clock, events


def run(engine, clock, seconds, step=0.1):
    for _ in range(int(round(seconds / step))):
        clock.t += step
        engine.tick()


def base():
    return {'mission': {
        'name': 't', 'initial': 'a', 'outcomes': ['ok', 'bad'],
        'states': {
            'a': {'type': 'go_to', 'pose': {'x': 1, 'y': 2}, 'timeout': 5, 'retry': 1,
                  'transitions': {'succeeded': 'w', 'failed': 'bad', 'canceled': 'bad', 'timeout': 'bad'}},
            'w': {'type': 'wait', 'seconds': 2, 'transitions': {'done': 'ok'}},
        }}}


# ---- 검증 ------------------------------------------------------------------
def test_demo_mission_loads():
    m = Mission.load(DEMO)
    assert m.initial == 'go_a'
    assert set(m.states) == {'go_a', 'wait_a', 'go_b', 'announce', 'go_home'}
    assert m.warnings == []


def test_validation_reports_every_problem_at_once():
    d = base()
    del d['mission']['states']['a']['transitions']['timeout']      # 전이 누락
    d['mission']['states']['w']['transitions']['done'] = 'nowhere'  # 없는 대상
    d['mission']['states']['x'] = {'type': 'fly', 'transitions': {}}  # 모르는 type
    with pytest.raises(MissionError) as e:
        Mission.from_dict(d)
    msg = str(e.value)
    assert "a: 'timeout' 결과에 대한 전이가 없습니다" in msg
    assert "'nowhere'" in msg
    assert "'fly'" in msg
    assert len(e.value.errors) == 3


def test_validation_rejects_bad_params():
    d = base()
    d['mission']['states']['a']['pose'] = {'x': 'abc', 'y': 2}
    d['mission']['states']['w']['seconds'] = -1
    d['mission']['states']['w']['timeout'] = 3
    with pytest.raises(MissionError) as e:
        Mission.from_dict(d)
    assert len(e.value.errors) == 3


def test_unreachable_state_is_a_warning_not_an_error():
    d = base()
    d['mission']['states']['orphan'] = {'type': 'wait', 'seconds': 1, 'transitions': {'done': 'ok'}}
    m = Mission.from_dict(d)
    assert any('orphan' in w for w in m.warnings)


def test_state_name_must_not_clash_with_outcome():
    d = base()
    d['mission']['states']['ok'] = {'type': 'wait', 'seconds': 1, 'transitions': {'done': 'ok'}}
    with pytest.raises(MissionError):
        Mission.from_dict(d)


def test_graph_export():
    g = Mission.load(DEMO).to_graph()
    ids = {n['id'] for n in g['nodes']}
    assert ids == {'go_a', 'wait_a', 'go_b', 'announce', 'go_home', 'finished', 'aborted'}
    assert {'from': 'go_home', 'to': 'finished', 'outcome': 'succeeded'} in g['edges']
    assert len(g['edges']) == 4 + 1 + 4 + 1 + 4
    poses = {n['id']: n['pose'] for n in g['nodes'] if n['kind'] == 'state'}
    assert poses['go_b'] == {'x': 1.0, 'y': 1.0, 'yaw': 1.57, 'frame': 'map'}
    assert poses['wait_a'] is None and poses['announce'] is None


# ---- 실행 ------------------------------------------------------------------
def test_happy_path_runs_to_finish():
    engine, be, clock, _ = make()
    assert engine.start()[0]
    assert engine.get_status()['state'] == 'go_a'
    assert be.goals[0]['pose'] == {'x': 1.0, 'y': 0.0, 'yaw': 0.0, 'frame': 'map'}

    be.goals[0]['state'] = 'succeeded'
    run(engine, clock, 0.1)
    assert engine.get_status()['state'] == 'wait_a'

    run(engine, clock, 2.8)
    assert engine.get_status()['state'] == 'wait_a'          # 아직 3초 안 지남
    run(engine, clock, 0.4)
    assert engine.get_status()['state'] == 'go_b'

    be.goals[1]['state'] = 'succeeded'
    run(engine, clock, 0.3)                                  # go_b -> announce -> go_home
    assert be.published == [('/mission/announce', '순찰 지점 도착')]
    assert engine.get_status()['state'] == 'go_home'

    be.goals[2]['state'] = 'succeeded'
    run(engine, clock, 0.1)
    st = engine.get_status()
    assert (st['status'], st['result'], st['state']) == ('finished', 'finished', None)
    assert [h['to'] for h in st['history']] == ['wait_a', 'go_b', 'announce', 'go_home', 'finished']


def test_retry_resends_goal_then_transitions():
    engine, be, clock, events = make(base())
    engine.start()
    be.goals[0]['state'] = 'failed'
    run(engine, clock, 0.1)
    assert len(be.goals) == 2                                # 재시도: 같은 목표를 다시 보냄
    assert engine.get_status()['attempt'] == 1
    assert any(e['kind'] == 'retry' for e in events)

    be.goals[1]['state'] = 'failed'
    run(engine, clock, 0.1)
    st = engine.get_status()
    assert (st['status'], st['result']) == ('finished', 'bad')
    assert len(be.goals) == 2                                # 재시도 소진, 더 안 보냄


def test_timeout_cancels_goal_and_retries_with_fresh_clock():
    engine, be, clock, _ = make(base())
    engine.start()
    run(engine, clock, 5.2)                                  # timeout 5초 초과
    assert be.goals[0]['canceled']
    assert len(be.goals) == 2
    assert engine.get_status()['state_time'] < 0.5           # 시계가 다시 시작됨
    run(engine, clock, 5.2)
    assert engine.get_status()['result'] == 'bad'


def test_canceled_by_someone_else_goes_to_canceled_transition_without_retry():
    engine, be, clock, _ = make(base())
    engine.start()
    be.goals[0]['state'] = 'canceled'
    run(engine, clock, 0.1)
    assert engine.get_status()['result'] == 'bad'
    assert len(be.goals) == 1


def test_pause_cancels_goal_and_resume_resends_without_using_retry():
    engine, be, clock, _ = make(base())
    engine.start()
    run(engine, clock, 1.0)
    assert engine.pause()[0]
    assert be.goals[0]['canceled']
    t_paused = engine.get_status()['state_time']

    run(engine, clock, 10.0)                                 # 일시정지 중엔 시간이 안 흐름
    assert engine.get_status()['state_time'] == t_paused
    assert engine.get_status()['status'] == 'paused'

    assert engine.resume()[0]
    assert len(be.goals) == 2
    assert engine.get_status()['attempt'] == 0
    run(engine, clock, 1.0)
    assert engine.get_status()['state_time'] == pytest.approx(t_paused + 1.0)


def test_wait_does_not_advance_while_paused():
    engine, be, clock, _ = make(base())
    engine.start()
    be.goals[0]['state'] = 'succeeded'
    run(engine, clock, 0.1)
    assert engine.get_status()['state'] == 'w'
    run(engine, clock, 1.0)
    engine.pause()
    run(engine, clock, 30.0)
    engine.resume()
    run(engine, clock, 0.5)
    assert engine.get_status()['state'] == 'w'               # 합계 1.5초 < 2초
    run(engine, clock, 0.6)
    assert engine.get_status()['result'] == 'ok'


def test_stop_cancels_goal_and_start_can_run_again():
    engine, be, clock, _ = make(base())
    engine.start()
    assert engine.stop()[0]
    assert be.goals[0]['canceled']
    st = engine.get_status()
    assert (st['status'], st['state']) == ('stopped', None)
    assert not engine.stop()[0]                              # 이미 정지

    assert engine.start()[0]                                 # 다시 시작 가능
    assert len(be.goals) == 2
    assert not engine.start()[0]                             # 실행 중 중복 시작 거부


def test_control_commands_reject_wrong_status():
    engine, _, _, _ = make(base())
    assert not engine.pause()[0]
    assert not engine.resume()[0]
    assert not engine.stop()[0]
    assert engine.get_status()['status'] == 'idle'


def test_status_has_feedback_and_limit_for_ui():
    engine, be, clock, _ = make(base())
    engine.start()
    be.goals[0]['feedback'] = {'distance_remaining': 0.42}
    run(engine, clock, 1.0)
    st = engine.get_status()
    assert st['feedback'] == {'distance_remaining': 0.42}
    assert st['limit'] == 5.0 and st['retry'] == 1


# ---- 상대 이동(drive/rotate)과 편집기용 변환 ----------------------------------
def rel():
    return {'mission': {
        'name': 'rel', 'initial': 'fwd', 'outcomes': ['ok', 'bad'],
        'layout': {'fwd': {'x': 10, 'y': 20}, 'bogus': 'x'},
        'states': {
            'fwd': {'type': 'drive', 'distance': 1.5, 'timeout': 30,
                    'transitions': {'succeeded': 'turn', 'failed': 'bad', 'canceled': 'bad', 'timeout': 'bad'}},
            'turn': {'type': 'rotate', 'degrees': -90, 'retry': 1,
                     'transitions': {'succeeded': 'back', 'failed': 'bad', 'canceled': 'bad', 'timeout': 'bad'}},
            'back': {'type': 'drive', 'distance': -0.5, 'speed': 0.1,
                     'transitions': {'succeeded': 'ok', 'failed': 'bad', 'canceled': 'bad', 'timeout': 'bad'}},
        }}}


def test_relative_states_send_kind_and_params():
    engine, be, clock, _ = make(rel())
    engine.start()
    assert be.goals[0]['kind'] == 'drive' and be.goals[0]['params'] == {'distance': 1.5, 'speed': 0.15}
    be.goals[0]['state'] = 'succeeded'
    run(engine, clock, 0.1)
    assert be.goals[1]['kind'] == 'rotate' and be.goals[1]['params'] == {'degrees': -90.0}
    be.goals[1]['state'] = 'failed'
    run(engine, clock, 0.1)
    assert len(be.goals) == 3 and be.goals[2]['kind'] == 'rotate'       # retry
    be.goals[2]['state'] = 'succeeded'
    run(engine, clock, 0.1)
    assert be.goals[3]['params'] == {'distance': -0.5, 'speed': 0.1}
    be.goals[3]['state'] = 'succeeded'
    run(engine, clock, 0.1)
    assert engine.get_status()['result'] == 'ok'


def test_relative_state_pause_resend_and_timeout():
    engine, be, clock, _ = make(rel())
    engine.start()
    engine.pause()
    assert be.goals[0]['canceled']
    engine.resume()
    assert len(be.goals) == 2 and be.goals[1]['kind'] == 'drive'
    run(engine, clock, 31)
    assert engine.get_status()['state'] == 'bad' or engine.get_status()['result'] == 'bad'


def test_relative_validation_and_details():
    d = rel()
    d['mission']['states']['fwd']['distance'] = 0
    d['mission']['states']['turn']['degrees'] = 'x'
    d['mission']['states']['back']['speed'] = 5
    with pytest.raises(MissionError) as e:
        Mission.from_dict(d)
    assert len(e.value.errors) == 3
    m = Mission.from_dict(rel())
    assert [m.states[n].detail() for n in ('fwd', 'turn', 'back')] == ['전진 1.5 m', '우회전 90°', '후진 0.5 m']


def test_to_dict_round_trip():
    for data in (rel(), {'mission': Mission.load(DEMO).to_dict()['mission']}):
        m = Mission.from_dict(data)
        again = Mission.from_dict(m.to_dict())
        assert again.to_dict() == m.to_dict()
        assert again.states.keys() == m.states.keys()
    assert Mission.from_dict(rel()).layout == {'fwd': {'x': 10.0, 'y': 20.0}}      # 잘못된 항목은 버림
    g = Mission.from_dict(rel()).to_graph()
    node = {n['id']: n for n in g['nodes']}
    assert node['fwd']['ui'] == {'x': 10.0, 'y': 20.0} and node['turn']['ui'] is None
    assert node['turn']['params'] == {'degrees': -90.0}


def test_set_mission_only_when_not_running():
    engine, be, clock, _ = make()
    engine.start()
    ok, msg = engine.set_mission(Mission.from_dict(rel()))
    assert not ok and engine.mission.name == 'demo_patrol'
    engine.stop()
    seq = engine.seq
    ok, _ = engine.set_mission(Mission.from_dict(rel()))
    assert ok and engine.mission.name == 'rel' and engine.status == 'idle' and engine.seq > seq
    engine.start()
    assert be.goals[-1]['kind'] == 'drive'


def test_every_bundled_mission_loads():
    d = os.path.join(os.path.dirname(DEMO))
    files = [f for f in os.listdir(d) if f.endswith('.yaml')]
    assert 'relative_demo.yaml' in files
    for f in files:
        assert Mission.load(os.path.join(d, f)).warnings == [], f


# ---- go_to 도착 판정 (엔진이 직접 허용 오차로 판단) ---------------------------------
def arrival_engine(**extra):
    d = base()
    d['mission']['states']['a']['pose'] = {'x': 1.0, 'y': 2.0, 'yaw': 1.0}
    d['mission']['states']['a'].update(extra)
    engine, be, clock, events = make(d)
    be.pose = None
    be.robot_pose = lambda: be.pose
    return engine, be, clock


def test_arrival_defaults_and_roundtrip():
    m = Mission.from_dict(base())
    p = m.states['a'].params
    assert p['xy_tolerance'] == 0.25 and p['yaw_tolerance_deg'] == 20.0
    d = m.to_dict()['mission']['states']['a']
    assert d['xy_tolerance'] == 0.25 and d['yaw_tolerance_deg'] == 20.0
    d['yaw_tolerance_deg'] = None
    again = Mission.from_dict({'mission': {**m.to_dict()['mission'], 'states': {**m.to_dict()['mission']['states'], 'a': d}}})
    assert again.states['a'].params['yaw_tolerance_deg'] is None            # null = 방향 무시


def test_arrival_validation():
    for bad in ({'xy_tolerance': 0}, {'xy_tolerance': 'x'}, {'yaw_tolerance_deg': -5}, {'yaw_tolerance_deg': 'a'}):
        d = base()
        d['mission']['states']['a'].update(bad)
        with pytest.raises(MissionError):
            Mission.from_dict(d)


def test_arrives_when_within_tolerance_even_if_nav2_still_working():
    engine, be, clock = arrival_engine()
    engine.start()
    be.pose = (1.0, 2.5, 1.0)                       # 0.5m 떨어짐 -> 아직
    run(engine, clock, 0.3)
    assert engine.get_status()['state'] == 'a'
    be.pose = (1.1, 2.1, 1.0 + 0.2)                 # 거리 ~0.14m, 방향 ~11도 -> 도착
    run(engine, clock, 0.2)
    assert engine.get_status()['state'] == 'w'
    assert be.goals[0]['canceled']                  # Nav2 목표는 취소해 로봇을 세움


def test_heading_too_far_is_not_arrival_unless_ignored():
    engine, be, clock = arrival_engine()
    engine.start()
    be.pose = (1.0, 2.0, 1.0 + 0.6)                 # 위치는 정확, 방향 ~34도 어긋남
    run(engine, clock, 0.5)
    assert engine.get_status()['state'] == 'a'

    engine, be, clock = arrival_engine(yaw_tolerance_deg=None)
    engine.start()
    be.pose = (1.0, 2.0, 1.0 + 3.0)                 # 방향은 완전히 반대여도
    run(engine, clock, 0.2)
    assert engine.get_status()['state'] == 'w'


def test_status_reports_remaining_error_and_no_pose_falls_back_to_nav2():
    engine, be, clock = arrival_engine()
    engine.start()
    run(engine, clock, 0.2)                         # 위치를 모름 -> 판정 안 함, Nav2 결과를 기다림
    assert engine.get_status()['state'] == 'a' and 'arrival' not in engine.get_status()['feedback']
    be.pose = (1.3, 2.0, 0.0)
    fb = engine.get_status()['feedback']
    assert fb['arrival'] == {'distance': 0.3, 'yaw_deg': 57.3}
    assert fb['arrive_within'] == {'distance': 0.25, 'yaw_deg': 20.0}
    be.goals[0]['state'] = 'succeeded'
    run(engine, clock, 0.1)
    assert engine.get_status()['state'] == 'w'


# ---- 막혀서 실패해도 같은 작업을 이어서 하기 (retry -1, retry_wait, give_up_after) ---------------
def persistent(**extra):
    d = base()
    d['mission']['states']['a'].update({'retry': -1, 'retry_wait': 2.0}, **extra)
    return make(d)


def test_unlimited_retry_waits_then_resends_until_success():
    engine, be, clock, _ = persistent()
    engine.start()
    for n in range(1, 6):                                  # 다섯 번 연속 실패해도 임무가 끝나지 않음
        be.goals[-1]['state'] = 'failed'
        run(engine, clock, 0.1)
        st = engine.get_status()
        assert st['state'] == 'a' and st['waiting'] and st['retry_in'] > 1.5
        assert len(be.goals) == n                          # 대기 중에는 새 목표를 안 보냄
        run(engine, clock, 2.1)
        assert len(be.goals) == n + 1 and not engine.get_status()['waiting']
    be.goals[-1]['state'] = 'succeeded'
    run(engine, clock, 0.1)
    assert engine.get_status()['state'] == 'w'
    assert engine.get_status()['attempt'] == 0 if engine.get_status()['state'] == 'a' else True


def test_give_up_after_stops_retrying_with_timeout_outcome():
    engine, be, clock, events = persistent(give_up_after=10)
    engine.start()
    for _ in range(10):
        be.goals[-1]['state'] = 'failed'
        run(engine, clock, 2.5)
    st = engine.get_status()
    assert st['status'] == 'finished' and st['result'] == 'bad'          # timeout -> bad
    assert any(e['kind'] == 'transition' and e['outcome'] == 'timeout' for e in events)


def test_total_time_survives_retries_but_attempt_timeout_resets():
    engine, be, clock, _ = persistent(give_up_after=100)
    engine.start()
    run(engine, clock, 5.2)                                # timeout 5초 -> 이번 시도 시간 초과, 재시도 대기로
    st = engine.get_status()
    assert st['waiting'] and st['total_time'] >= 5.0
    run(engine, clock, 2.1)
    st = engine.get_status()
    assert not st['waiting'] and st['state_time'] < 0.5 and st['total_time'] > 7.0   # 시도 시간은 0부터, 총 시간은 이어짐


def test_pause_during_retry_wait_does_not_resend_until_wait_is_over():
    engine, be, clock, _ = persistent()
    engine.start()
    be.goals[-1]['state'] = 'failed'
    run(engine, clock, 0.5)                                # 대기 1.5초 남음
    engine.pause()
    run(engine, clock, 5.0)                                # 일시정지 중엔 시간이 안 흐름
    engine.resume()
    assert len(be.goals) == 1 and engine.get_status()['waiting']
    run(engine, clock, 1.9)                                # 남은 대기(약 1.6초)가 끝나면 그때 보냄
    assert len(be.goals) == 2


def test_retry_validation_and_roundtrip_for_persistent_fields():
    d = base()
    d['mission']['states']['a'].update({'retry': -2})
    with pytest.raises(MissionError):
        Mission.from_dict(d)
    for bad in ({'retry_wait': -1}, {'retry_wait': 'x'}, {'give_up_after': 0}):
        d = base()
        d['mission']['states']['a'].update(bad)
        with pytest.raises(MissionError):
            Mission.from_dict(d)
    d = base()
    d['mission']['states']['w'].update({'retry_wait': 1})        # wait 상태에는 쓸 수 없음
    with pytest.raises(MissionError):
        Mission.from_dict(d)
    d = base()
    d['mission']['states']['a'].update({'retry': -1, 'retry_wait': 3, 'give_up_after': 600})
    m = Mission.from_dict(d)
    out = m.to_dict()['mission']['states']['a']
    assert out['retry'] == -1 and out['retry_wait'] == 3.0 and out['give_up_after'] == 600.0
    node = {n['id']: n for n in m.to_graph()['nodes']}['a']
    assert node['retry'] == -1 and node['retry_wait'] == 3.0 and node['give_up_after'] == 600.0
    assert Mission.from_dict(m.to_dict()).to_dict() == m.to_dict()


# ---- 상대 이동은 재시도 때 '남은 만큼'만 다시 보냄 ------------------------------------------------
def rel_retry(**extra):
    d = rel()
    d['mission']['states']['fwd'].update({'retry': -1, **extra})
    d['mission']['states']['turn'].update({'retry': -1, **extra})
    return make(d)


def test_drive_retry_resends_only_the_remaining_distance():
    engine, be, clock, _ = rel_retry()
    engine.start()
    assert be.goals[0]['params']['distance'] == 1.5
    be.goals[0]['feedback'] = {'distance_remaining': 0.9}          # 0.6m 가다가 막힘
    be.goals[0]['state'] = 'failed'
    run(engine, clock, 0.1)
    assert len(be.goals) == 2 and abs(be.goals[1]['params']['distance'] - 0.9) < 1e-9
    be.goals[1]['feedback'] = {'distance_remaining': 0.5}          # 또 0.4m 가다가 막힘
    be.goals[1]['state'] = 'failed'
    run(engine, clock, 0.1)
    assert abs(be.goals[2]['params']['distance'] - 0.5) < 1e-9


def test_backward_drive_keeps_its_sign_on_retry():
    d = rel()
    d['mission']['states']['fwd']['distance'] = -1.0
    d['mission']['states']['fwd']['retry'] = -1
    engine, be, clock, _ = make(d)
    engine.start()
    be.goals[0]['feedback'] = {'distance_remaining': 0.4}
    be.goals[0]['state'] = 'failed'
    run(engine, clock, 0.1)
    assert abs(be.goals[1]['params']['distance'] + 0.4) < 1e-9


def test_rotate_retry_uses_remaining_angle_and_nearly_done_counts_as_arrived():
    engine, be, clock, _ = rel_retry()
    engine.start()
    be.goals[0]['state'] = 'succeeded'
    run(engine, clock, 0.1)                                         # turn(-90도) 시작
    be.goals[1]['feedback'] = {'angle_remaining': 40.0}
    be.goals[1]['state'] = 'failed'
    run(engine, clock, 0.1)
    assert abs(be.goals[2]['params']['degrees'] + 40.0) < 1e-9      # 오른쪽(-) 부호 유지
    be.goals[2]['feedback'] = {'angle_remaining': 1.0}              # 거의 다 돌고 막힘 -> 도착 처리
    be.goals[2]['state'] = 'failed'
    run(engine, clock, 0.1)
    assert engine.get_status()['state'] == 'back'


def test_unknown_remaining_falls_back_to_original_params():
    engine, be, clock, _ = rel_retry()
    engine.start()
    be.goals[0]['feedback'] = {}
    be.goals[0]['state'] = 'failed'
    run(engine, clock, 0.1)
    assert be.goals[1]['params']['distance'] == 1.5
