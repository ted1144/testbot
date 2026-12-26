from testbot_core.safety import CLEAR, SLOW, STOP, SafetyTracker


def feed(tr, t, in_cmd, out_cmd):
    tr.on_input(t, *in_cmd)
    tr.on_output(t + 0.01, *out_cmd)
    tr.tick(t + 0.01)


def test_passthrough_is_clear():
    tr = SafetyTracker()
    feed(tr, 0.0, (0.15, 0.0), (0.15, 0.0))
    assert tr.state == CLEAR


def test_stop_and_slow_and_back_to_clear():
    tr = SafetyTracker()
    feed(tr, 0.0, (0.15, 0.0), (0.075, 0.0))
    assert tr.state == SLOW and abs(tr.ratio - 0.5) < 1e-6
    feed(tr, 0.1, (0.15, 0.0), (0.0, 0.0))
    assert tr.state == STOP
    feed(tr, 0.2, (0.15, 0.0), (0.15, 0.0))
    assert tr.state == STOP                         # 낮은 상태는 release_delay(0.4초) 지속돼야 받아들임
    feed(tr, 0.7, (0.15, 0.0), (0.15, 0.0))
    assert tr.state == CLEAR


def test_flicker_between_stop_and_slow_does_not_show_or_count_twice():
    tr = SafetyTracker()
    feed(tr, 0.00, (0.15, 0.0), (0.0, 0.0))
    feed(tr, 0.11, (0.15, 0.0), (0.075, 0.0))      # 경계에서 깜빡
    assert tr.state == STOP
    feed(tr, 0.15, (0.15, 0.0), (0.0, 0.0))
    assert tr.state == STOP and tr.episodes == 1


def test_rotation_only_command_counts():
    tr = SafetyTracker()
    feed(tr, 0.0, (0.0, 0.8), (0.0, 0.0))
    assert tr.state == STOP


def test_controller_zero_command_is_not_blamed_on_the_monitor():
    tr = SafetyTracker()
    feed(tr, 0.0, (0.0, 0.0), (0.0, 0.0))
    assert tr.state == CLEAR
    feed(tr, 0.1, (0.15, 0.0), (0.0, 0.0))
    assert tr.state == STOP
    feed(tr, 0.2, (0.0, 0.0), (0.0, 0.0))          # 컨트롤러가 멈추라고 한 순간엔 판단 못 함 -> 상태 유지
    assert tr.state == STOP


def test_state_decays_to_clear_when_pairs_stop_arriving():
    tr = SafetyTracker(hold=1.0)
    feed(tr, 0.0, (0.15, 0.0), (0.0, 0.0))
    assert tr.state == STOP
    tr.tick(0.5)
    assert tr.state == STOP
    tr.tick(1.5)
    assert tr.state == CLEAR


def test_unpaired_output_is_ignored():
    tr = SafetyTracker(pair_window=0.3)
    tr.on_input(0.0, 0.15, 0.0)
    tr.on_output(1.0, 0.0, 0.0)                    # 입력이 너무 오래 전 -> 짝이 아님
    assert tr.state == CLEAR


def test_totals_episodes_and_reset():
    tr = SafetyTracker()
    t = 0.0
    for _ in range(10):                            # 1초 정지
        feed(tr, t, (0.15, 0.0), (0.0, 0.0))
        t += 0.1
    snap = tr.snapshot(t)
    assert snap['state'] == STOP and snap['episodes'] == 1
    assert 0.8 < snap['stop_total'] < 1.1 and snap['for'] > 0.8
    for _ in range(25):                            # 2.5초 풀림 (release_delay 지나 clear, episode_gap도 지남)
        t += 0.1
        feed(tr, t, (0.15, 0.0), (0.15, 0.0))
    assert tr.state == CLEAR
    for _ in range(5):                             # 다시 정지 -> 두 번째 에피소드
        t += 0.1
        feed(tr, t, (0.15, 0.0), (0.0, 0.0))
    assert tr.episodes == 2
    tr.reset()
    s = tr.snapshot(t)
    assert s['stop_total'] == 0 and s['episodes'] == 0 and s['state'] == STOP     # 상태는 그대로, 누적만 비움
