'use strict';
/* ---------- 데모 모드: ROS 없이 같은 메시지를 흉내냅니다 (?mock=1) ----------
   임무 실행(성공 경로만 따라감), 지도, 임무 적용/저장/불러오기까지 서버와 같은 모양의 메시지로 응답합니다.
   저장된 임무는 이 페이지를 닫으면 사라집니다. */

const MOCK_FAIL = { failed: 'aborted', canceled: 'aborted', timeout: 'aborted' };
const mockT = (next, fail = MOCK_FAIL) => ({ succeeded: next, ...fail });
const MOCK_SAMPLES = {
  demo: { mission: {
    name: 'demo_patrol', initial: 'go_a', outcomes: ['finished', 'aborted'],
    states: {
      go_a: { type: 'go_to', pose: { x: 1.0, y: 0.0, yaw: 0.0, frame: 'map' }, xy_tolerance: 0.25, yaw_tolerance_deg: 20, timeout: 120, retry: 1, transitions: mockT('wait_a', { failed: 'go_home', canceled: 'aborted', timeout: 'go_home' }) },
      wait_a: { type: 'wait', seconds: 3, transitions: { done: 'go_b' } },
      go_b: { type: 'go_to', pose: { x: 1.0, y: 1.0, yaw: 1.57, frame: 'map' }, xy_tolerance: 0.25, yaw_tolerance_deg: 20, timeout: 120, retry: 1, transitions: mockT('announce', { failed: 'go_home', canceled: 'aborted', timeout: 'go_home' }) },
      announce: { type: 'publish', topic: '/mission/announce', text: '순찰 지점 도착', transitions: { done: 'go_home' } },
      go_home: { type: 'go_to', pose: { x: 0.0, y: 0.0, yaw: 0.0, frame: 'map' }, timeout: 120, retry: 2, transitions: mockT('finished') },
    } } },
  relative_demo: { mission: {
    name: 'relative_demo', initial: 'fwd', outcomes: ['finished', 'aborted'],
    states: {
      fwd: { type: 'drive', distance: 1.0, speed: 0.15, transitions: mockT('turn') },
      turn: { type: 'rotate', degrees: 90, transitions: mockT('back') },
      back: { type: 'drive', distance: -0.5, speed: 0.15, transitions: mockT('finished') },
    } } },
};

// 서버(engine.py)의 상세 문구와 같게 만듭니다.
function mockDetail(s) {
  if (s.type === 'go_to') return `(${+s.pose.x.toFixed(4)}, ${+s.pose.y.toFixed(4)})`;
  if (s.type === 'drive') return `${s.distance > 0 ? '전진' : '후진'} ${Math.abs(s.distance)} m`;
  if (s.type === 'rotate') return `${s.degrees > 0 ? '좌' : '우'}회전 ${Math.abs(s.degrees)}°`;
  if (s.type === 'wait') return `${s.seconds}s`;
  return s.topic;
}

function mockGraph(m) {
  const nodes = [], edges = [], lay = m.layout || {};
  Object.entries(m.states).forEach(([id, s]) => {
    const params = {};
    if (s.type === 'go_to') {
      params.pose = { frame: 'map', ...s.pose };
      params.xy_tolerance = s.xy_tolerance ?? 0.25;
      params.yaw_tolerance_deg = s.yaw_tolerance_deg === undefined ? 20 : s.yaw_tolerance_deg;
    }
    else if (s.type === 'drive') Object.assign(params, { distance: s.distance, speed: s.speed ?? 0.15 });
    else if (s.type === 'rotate') params.degrees = s.degrees;
    else if (s.type === 'wait') params.seconds = s.seconds;
    else Object.assign(params, { topic: s.topic, text: s.text });
    nodes.push({ id, kind: 'state', type: s.type, detail: mockDetail({ ...s, ...params }), timeout: s.timeout ?? null,
      retry: s.retry || 0, retry_wait: s.retry_wait || 0, give_up_after: s.give_up_after ?? null, params, pose: s.type === 'go_to' ? params.pose : null, ui: lay[id] || null });
    Object.entries(s.transitions).forEach(([o, to]) => edges.push({ from: id, to, outcome: o }));
  });
  m.outcomes.forEach((id) => nodes.push({ id, kind: 'outcome', type: 'outcome', ui: lay[id] || null }));
  return { name: m.name, initial: m.initial, nodes, edges };
}

const MOCK_OUT = { go_to: ['succeeded', 'failed', 'canceled', 'timeout'], drive: ['succeeded', 'failed', 'canceled', 'timeout'],
  rotate: ['succeeded', 'failed', 'canceled', 'timeout'], wait: ['done'], publish: ['done'] };
const mNum = (v) => typeof v === 'number' && Number.isFinite(v);

// 서버(Mission.from_dict)가 보고하는 것과 같은 종류의 오류를 모아서 돌려줍니다.
function mockValidate(data) {
  const e = [], m = data && data.mission;
  if (!m || typeof m !== 'object') return ["최상위에 'mission:' 항목이 필요합니다"];
  if (!Array.isArray(m.outcomes) || !m.outcomes.length) e.push('outcomes: 종료 결과 이름 목록이 필요합니다');
  const names = Object.keys(m.states || {});
  if (!names.length) e.push('states: 상태가 하나 이상 필요합니다');
  if (!names.includes(m.initial)) e.push(`initial: '${m.initial}' 상태가 없습니다`);
  names.forEach((n) => {
    const s = m.states[n], valid = MOCK_OUT[s.type];
    if (!valid) { e.push(`${n}: type '${s.type}'을(를) 알 수 없습니다`); return; }
    if (s.type === 'go_to' && !(s.pose && mNum(s.pose.x) && mNum(s.pose.y) && mNum(s.pose.yaw))) e.push(`${n}: go_to에는 pose: {x: 숫자, y: 숫자, yaw: 숫자}가 필요합니다`);
    if (s.type === 'drive' && !(mNum(s.distance) && s.distance !== 0 && Math.abs(s.distance) <= 20)) e.push(`${n}: drive에는 distance(0이 아닌 미터, 20 이하)가 필요합니다`);
    if (s.type === 'drive' && s.speed != null && !(mNum(s.speed) && s.speed > 0 && s.speed <= 1)) e.push(`${n}: drive의 speed는 0보다 크고 1 이하인 m/s여야 합니다`);
    if (s.type === 'rotate' && !(mNum(s.degrees) && s.degrees !== 0 && Math.abs(s.degrees) <= 720)) e.push(`${n}: rotate에는 degrees(0이 아닌 각도, 720 이하)가 필요합니다`);
    if (s.type === 'wait' && !(mNum(s.seconds) && s.seconds >= 0)) e.push(`${n}: wait에는 seconds(0 이상 숫자)가 필요합니다`);
    if (s.type === 'publish' && !(typeof s.topic === 'string' && s.topic.startsWith('/') && typeof s.text === 'string')) e.push(`${n}: publish에는 topic('/'로 시작)과 text가 필요합니다`);
    if (s.timeout != null && !(mNum(s.timeout) && s.timeout > 0)) e.push(`${n}: timeout은 0보다 큰 숫자여야 합니다`);
    valid.forEach((o) => { if (!(o in s.transitions)) e.push(`${n}: '${o}' 결과에 대한 전이가 없습니다`); });
    Object.entries(s.transitions).forEach(([o, to]) => {
      if (!names.includes(to) && !(m.outcomes || []).includes(to)) e.push(`${n}.${o}: 전이 대상 '${to}'이(가) 상태도 종료 결과도 아닙니다`);
    });
  });
  return e;
}

// room_layout.yaml과 같은 배치를 캔버스에 그려서 get_map 응답처럼 돌려줍니다 (해상도 0.05, 원점 -3.65).
function mockMapMeta() {
  const res = 0.05, ox = -3.65, oy = -3.65, w = 166, h = 146;
  const c = document.createElement('canvas'); c.width = w; c.height = h;
  const g = c.getContext('2d');
  const P = (x, y) => [(x - ox) / res, h - (y - oy) / res];
  g.fillStyle = 'rgb(205,205,205)'; g.fillRect(0, 0, w, h);
  const [x0, y0] = P(-3.0, 3.0), [x1, y1] = P(4.0, -3.0);
  g.fillStyle = 'rgb(254,254,254)'; g.fillRect(x0, y0, x1 - x0, y1 - y0);
  g.fillStyle = 'rgb(0,0,0)';
  const box = (cx, cy, bw, bh, yawDeg = 0) => {
    const [px, py] = P(cx, cy);
    g.save(); g.translate(px, py); g.rotate(-yawDeg * Math.PI / 180);
    g.fillRect(-bw / 2 / res, -bh / 2 / res, bw / res, bh / res); g.restore();
  };
  box(0.5, 3.075, 7.3, 0.15); box(0.5, -3.075, 7.3, 0.15); box(-3.075, 0, 0.15, 6.0); box(4.075, 0, 0.15, 6.0);
  box(1.8, 1.2, 0.7, 0.7); box(2.2, -1.3, 1.6, 0.15); box(-1.6, 1.4, 0.15, 1.4); box(3.0, 1.8, 0.5, 0.5, 20);
  const [qx, qy] = P(-1.2, -1.6); g.beginPath(); g.arc(qx, qy, 0.25 / res, 0, 7); g.fill();
  return { resolution: res, origin: [ox, oy, 0], width: w, height: h, png_base64: c.toDataURL('image/png').split(',')[1] };
}

const mClone = (o) => JSON.parse(JSON.stringify(o));
const mWrap = (a) => Math.atan2(Math.sin(a), Math.cos(a));

class MockSocket {
  constructor() {
    this.saved = {};                                   // 이 페이지 안에서만 유지되는 '내 임무'
    this.setMission(mClone(MOCK_SAMPLES.demo.mission));
    this.sim = { status: 'idle', cur: null, t: 0, prog: 0, hist: [], clock: 0, pose: [0, 0, 0], v: 0, result: null, seq: 0,
      obs: null, obsDone: false, stopTotal: 0, episodes: 0 };      // obs: 데모용 장애물(go_b 중간에 한 번 나타남)
    this.subs = new Set(); this.tickN = 0;
    setTimeout(() => this.onopen && this.onopen({}), 60);
    this.timer = setInterval(() => this.step(0.1), 100);
  }
  setMission(m) { this.mission = m; this.graph = mockGraph(m); }
  close() { clearInterval(this.timer); if (this.onclose) this.onclose({}); }
  emit(obj) { setTimeout(() => this.onmessage && this.onmessage({ data: JSON.stringify(obj) }), 30); }
  out(topic, msg) { if (this.onmessage) this.onmessage({ data: JSON.stringify({ op: 'publish', topic, msg }) }); }

  send(str) {
    const m = JSON.parse(str);
    if (m.op === 'subscribe') this.subs.add(m.topic);
    else if (m.op === 'publish' && m.topic === '/mission/load') this.onLoad(JSON.parse(m.msg.data));
    else if (m.op === 'call_service') this.onService(m);
  }

  onService(m) {
    const reply = (success, message) => this.emit({ op: 'service_response', id: m.id, result: true, values: { success, message } });
    const name = m.service.split('/').pop(), s = this.sim;
    if (name === 'get_map') { setTimeout(() => reply(true, JSON.stringify(mockMapMeta())), 50); return; }
    if (name === 'list') { reply(true, JSON.stringify({ current: this.mission.name, user: Object.keys(this.saved).sort(), samples: Object.keys(MOCK_SAMPLES) })); return; }
    const ok = { start: ['idle', 'finished', 'stopped'], pause: ['running'], resume: ['paused'], stop: ['running', 'paused'] }[name].includes(s.status);
    if (ok) {
      if (name === 'start') { s.hist = []; s.status = 'running'; s.result = null; s.obs = null; s.obsDone = false; s.stopTotal = 0; s.episodes = 0; this.enter(this.mission.initial); }
      if (name === 'pause') s.status = 'paused';
      if (name === 'resume') s.status = 'running';
      if (name === 'stop') { s.status = 'stopped'; s.cur = null; s.result = 'stopped'; }
      s.seq++;
    }
    setTimeout(() => this.pubStatus(), 60);
    reply(ok, ok ? { start: '임무 시작', pause: '일시정지', resume: '재개', stop: '정지' }[name] : '지금은 할 수 없는 동작입니다');
  }

  onLoad(req) {
    const res = { id: req.id, ok: false, message: '', errors: [], warnings: [], name: null };
    const done = () => setTimeout(() => this.out('/mission/load_result', { data: JSON.stringify(res) }), 80);
    if (this.sim.status === 'running' || this.sim.status === 'paused') { res.message = '임무가 실행 중입니다. 먼저 정지한 뒤 적용하세요'; return done(); }
    let data;
    if (req.open != null) {
      data = this.saved[req.open] || (MOCK_SAMPLES[req.open] && mClone(MOCK_SAMPLES[req.open]));
      if (!data) { res.message = `'${req.open}' 임무를 찾을 수 없습니다`; return done(); }
    } else data = req.mission;
    const errs = mockValidate(data);
    if (errs.length) { res.message = `임무에 문제가 ${errs.length}개 있습니다`; res.errors = errs; return done(); }
    const mission = mClone(data.mission);
    if (req.save_as != null) {
      if (!/^[\p{L}\p{N}_-]{1,48}$/u.test(req.save_as)) { res.message = '저장 이름은 글자·숫자·밑줄·하이픈만 48자까지 쓸 수 있습니다'; return done(); }
      mission.name = req.save_as;
      this.saved[req.save_as] = { mission: mClone(mission) };
    }
    this.setMission(mission);
    Object.assign(this.sim, { status: 'idle', cur: null, hist: [], result: null, v: 0 }); this.sim.seq++;
    this.out('/mission/graph', { data: JSON.stringify(this.graph) });
    this.pubStatus();
    res.ok = true; res.name = mission.name; res.message = `임무 '${mission.name}' 적용` + (req.save_as != null ? ` · ${req.save_as}.yaml로 저장` : '');
    done();
  }

  // ---- 가짜 실행: 항상 성공 경로(succeeded/done)로 진행 ----
  enter(name) {
    const s = this.sim, st = this.mission.states[name], from = s.pose.slice();
    let to = null, dur = 0.3;
    if (st.type === 'go_to') { to = [st.pose.x, st.pose.y, st.pose.yaw]; dur = Math.max(1.5, Math.hypot(to[0] - from[0], to[1] - from[1]) / 0.5); }
    else if (st.type === 'drive') { to = [from[0] + Math.cos(from[2]) * st.distance, from[1] + Math.sin(from[2]) * st.distance, from[2]]; dur = Math.abs(st.distance) / (st.speed || 0.15); }
    else if (st.type === 'rotate') { to = [from[0], from[1], from[2] + st.degrees * Math.PI / 180]; dur = Math.abs(st.degrees) * Math.PI / 180 / 0.8; }
    else if (st.type === 'wait') dur = st.seconds;
    s.cur = { name, st, from, to, dur }; s.t = 0; s.prog = 0; s.wait = null; s.attempt = 0;
  }

  step(dt) {
    const s = this.sim; s.clock += dt; this.tickN++;
    if (s.status === 'running' && s.cur) {
      s.t += dt;
      // 데모용 장애물: go_b 시작 1.5초 뒤 앞에 나타나 1.2초 감속 -> 3초 정지 -> 사라짐. 정지 중에도 상태 시간(제한 시간)은 흐릅니다.
      let rate = 1;
      if (s.cur.st.type === 'go_to' && s.cur.name === 'go_b' && !s.obsDone && s.t > 1.5) { s.obs = { t: 0 }; s.obsDone = true; }
      if (s.obs) {
        s.obs.t += dt;
        if (s.obs.t < 1.2) rate = 0.5;
        else if (s.obs.t < 4.2) { rate = 0; s.stopTotal += dt; if (!s.obs.stopped) { s.obs.stopped = true; s.episodes++; } }
        else {
          s.obs = null;
          if (s.cur.st.retry) { s.wait = { left: Math.max(2.5, s.cur.st.retry_wait || 0) }; s.attempt += 1; }   // 막혀서 실패 -> 대기 후 같은 목표 재시도
        }
      }
      if (s.wait) { rate = 0; s.wait.left -= dt; if (s.wait.left <= 0) s.wait = null; }
      s.prog += dt * rate;
      const c = s.cur, from = c.from, f = c.dur > 0 ? Math.min(1, s.prog / c.dur) : 1;
      if (c.to) {
        s.pose = [from[0], from[1], from[2]].map((v, k) => k === 2 ? v + mWrap(c.to[2] - v) * f : v + (c.to[k] - v) * f);
        s.v = f < 1 && c.st.type !== 'rotate' ? rate * Math.hypot(c.to[0] - c.from[0], c.to[1] - c.from[1]) / c.dur : 0;
      } else s.v = 0;
      if (s.prog >= c.dur) {
        const outcome = c.st.type === 'wait' || c.st.type === 'publish' ? 'done' : 'succeeded';
        const next = c.st.transitions[outcome];
        s.hist.push({ t: s.clock, from: c.name, outcome, to: next, dur: +s.t.toFixed(2) });
        s.seq++;
        if (this.mission.outcomes.includes(next)) { s.status = 'finished'; s.result = next; s.cur = null; s.v = 0; }
        else this.enter(next);
        this.pubStatus();
      }
    } else s.v = 0;
    if (this.tickN % 5 === 0) this.pubStatus();
    if (this.tickN % 2 === 0) this.pubSafety();
    if (this.tickN % 20 === 0) this.out('/mission/graph', { data: JSON.stringify(this.graph) });
    this.out('/mission/robot_pose', { data: JSON.stringify({ valid: true, x: s.pose[0], y: s.pose[1], yaw: s.pose[2] }) });
    this.out('/odom', { pose: { pose: { position: { x: s.pose[0], y: s.pose[1] }, orientation: { x: 0, y: 0, z: Math.sin(s.pose[2] / 2), w: Math.cos(s.pose[2] / 2) } } }, twist: { twist: { linear: { x: s.v }, angular: { z: 0 } } } });
  }

  pubSafety() {
    const s = this.sim, o = s.status === 'running' ? s.obs : null;
    const state = !o ? 'clear' : o.t < 1.2 ? 'slow' : 'stop';
    this.out('/mission/safety', { data: JSON.stringify({ state, for: state === 'stop' ? +(o.t - 1.2).toFixed(1) : state === 'slow' ? +o.t.toFixed(1) : 0,
      ratio: state === 'slow' ? 0.5 : 1, stop_total: +s.stopTotal.toFixed(1), slow_total: 0, episodes: s.episodes, monitor: true }) });
  }

  pubStatus() {
    const s = this.sim, c = s.cur, st = c ? c.st : null;
    let fb = {};
    if (st && c.to && (st.type === 'go_to' || st.type === 'drive')) fb = { distance_remaining: Math.hypot(c.to[0] - s.pose[0], c.to[1] - s.pose[1]) };
    if (st && st.type === 'go_to') fb = { ...fb, arrival: { distance: fb.distance_remaining, yaw_deg: mWrap(c.to[2] - s.pose[2]) * 180 / Math.PI },
      arrive_within: { distance: st.xy_tolerance ?? 0.25, yaw_deg: st.yaw_tolerance_deg === undefined ? 20 : st.yaw_tolerance_deg } };
    if (st && st.type === 'rotate') fb = { angle_remaining: Math.abs(mWrap(c.to[2] - s.pose[2])) * 180 / Math.PI };
    this.out('/mission/status', { data: JSON.stringify({
      mission: this.mission.name, status: s.status, state: c ? c.name : null, state_type: st ? st.type : null,
      state_time: s.t, total_time: s.t, waiting: !!s.wait, retry_in: s.wait ? +s.wait.left.toFixed(1) : null, give_up_after: st ? st.give_up_after ?? null : null, limit: st ? (st.type === 'wait' ? st.seconds : st.timeout ?? null) : null, attempt: s.attempt || 0, retry: st ? st.retry ?? 0 : 0,
      feedback: fb, result: s.result || null, history: s.hist.slice(-20), seq: s.seq, stamp: s.clock }) });
  }
}
