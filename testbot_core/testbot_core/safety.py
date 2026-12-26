"""충돌 감시기(Nav2 Collision Monitor)가 속도를 깎고 있는지 알아내는 순수 Python 코어.

Humble의 collision_monitor는 상태 토픽을 내지 않습니다. 대신 속도 경로가
    velocity_smoother -> cmd_vel_smoothed -> [collision_monitor] -> cmd_vel
이라서, 감시기에 들어가는 명령(in)과 나오는 명령(out)을 비교하면 알 수 있습니다.
개입이 없으면 out은 in을 그대로 복사한 값이고, 정지면 0, 감속이면 같은 비율로 줄어든 값입니다.

판단 규칙
- in이 거의 0이면(컨트롤러가 가만히 있으라고 한 것) 감시기 때문인지 알 수 없으니 판단하지 않습니다.
- in과 out의 비율이 0.1 미만이면 'stop', 0.9 미만이면 'slow', 그 외는 'clear'.
- 명령 쌍이 일정 시간(hold) 안 들어오면 'clear'로 돌아갑니다.
- 상태가 더 낮은 쪽(stop->slow, slow->clear)으로 바뀌는 건 release_delay 동안 계속될 때만 받아들입니다.
  정지 구역 경계에서 라이다 점이 깜빡이면 stop/slow가 0.1초 단위로 번갈아 나오는데, 화면이 깜빡이지 않게 하기 위함입니다.
- 정지 횟수(episodes)는 정지가 끝난 뒤 episode_gap 안에 다시 시작한 건 같은 건으로 셉니다.
"""

CLEAR, SLOW, STOP = 'clear', 'slow', 'stop'


class SafetyTracker:
    def __init__(self, pair_window=0.3, hold=1.0, min_lin=0.02, min_ang=0.05,
                 stop_ratio=0.1, slow_ratio=0.9, release_delay=0.4, episode_gap=1.0):
        self.pair_window = pair_window      # in과 out을 한 쌍으로 보는 최대 시간 간격(초)
        self.hold = hold                    # 쌍이 이 시간 동안 없으면 clear로 복귀
        self.min_lin, self.min_ang = min_lin, min_ang
        self.stop_ratio, self.slow_ratio = stop_ratio, slow_ratio
        self.release_delay, self.episode_gap = release_delay, episode_gap
        self._pending = None                # (더 낮은 상태, 그 상태가 처음 보인 시각)
        self._left_stop = None              # 마지막으로 stop에서 벗어난 시각
        self._in = None                     # (t, lin, ang)
        self.state = CLEAR
        self.since = None
        self._last_pair = None
        self._last_t = None
        self.ratio = 1.0
        self.in_v = self.out_v = 0.0
        self.stop_total = self.slow_total = 0.0
        self.episodes = 0                   # 'stop'에 들어간 횟수

    def reset(self):
        """임무를 새로 시작할 때 누적값만 비웁니다(현재 상태는 유지)."""
        self.stop_total = self.slow_total = 0.0
        self.episodes = 0

    def on_input(self, t, lin, ang):
        self._in = (t, lin, ang)

    def on_output(self, t, lin, ang):
        if self._in is None or t - self._in[0] > self.pair_window:
            return
        _, ilin, iang = self._in
        ratios = []
        if abs(ilin) >= self.min_lin:
            ratios.append(abs(lin) / abs(ilin))
        if abs(iang) >= self.min_ang:
            ratios.append(abs(ang) / abs(iang))
        if not ratios:
            return                          # 컨트롤러가 정지 명령 -> 감시기 때문인지 판단 불가
        self.ratio = min(1.0, min(ratios))
        self.in_v, self.out_v = ilin, lin
        self._last_pair = t
        new = STOP if self.ratio < self.stop_ratio else SLOW if self.ratio < self.slow_ratio else CLEAR
        self._propose(t, new)

    def _propose(self, t, new):
        rank = {CLEAR: 0, SLOW: 1, STOP: 2}
        if rank[new] >= rank[self.state]:
            self._pending = None
            self._set(t, new)
            return
        if self._pending is None or self._pending[0] != new:
            self._pending = (new, t)
        if t - self._pending[1] >= self.release_delay:
            self._pending = None
            self._set(t, new)

    def tick(self, t):
        """주기적으로 호출: 누적 시간 갱신, 쌍이 끊겼으면 clear 복귀."""
        if self._last_t is not None:
            dt = max(0.0, t - self._last_t)
            if self.state == STOP:
                self.stop_total += dt
            elif self.state == SLOW:
                self.slow_total += dt
        self._last_t = t
        if self.state != CLEAR and (self._last_pair is None or t - self._last_pair > self.hold):
            self._set(t, CLEAR)

    def _set(self, t, new):
        if new == self.state:
            return
        if new == STOP and (self._left_stop is None or t - self._left_stop > self.episode_gap):
            self.episodes += 1
        if self.state == STOP and new != STOP:
            self._left_stop = t
        self._pending = None
        self.state = new
        self.since = t

    def snapshot(self, t):
        return {'state': self.state,
                'for': round(t - self.since, 1) if self.since is not None and self.state != CLEAR else 0.0,
                'ratio': round(self.ratio, 2) if self.state != CLEAR else 1.0,
                'stop_total': round(self.stop_total, 1), 'slow_total': round(self.slow_total, 1),
                'episodes': self.episodes}
