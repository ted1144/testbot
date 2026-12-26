'use strict';
const $ = (id) => document.getElementById(id);
const qs = new URLSearchParams(location.search);
const MOCK = qs.has('mock');                       // ?mock=1 : ROS 없이 화면만 확인하는 데모 모드
const DEFAULT_URL = qs.get('ws') || `ws://${location.hostname || 'localhost'}:9090`;
const STALE_MS = 3000;

const SUBS = [
  { topic: '/mission/status', type: 'std_msgs/msg/String' },
  { topic: '/mission/graph', type: 'std_msgs/msg/String' },
  { topic: '/mission/robot_pose', type: 'std_msgs/msg/String' },
  { topic: '/mission/load_result', type: 'std_msgs/msg/String' },
  { topic: '/mission/safety', type: 'std_msgs/msg/String' },
  { topic: '/odom', type: 'nav_msgs/msg/Odometry', throttle_rate: 200, queue_length: 1 },
  { topic: '/amcl_pose', type: 'geometry_msgs/msg/PoseWithCovarianceStamped', throttle_rate: 200, queue_length: 1 },
];

const S = { graph: null, graphKey: '', status: null, odom: null, odomAt: 0, amcl: null, amclAt: 0, conn: 'closed',
  pose: null, poseAt: 0, safety: null, safetyAt: 0, map: null, mapPending: false, mapRetry: null, k: 1 };
let ws = null, retry = null, reqId = 0;
const pending = {};

/* ---------- 연결 ---------- */
function setConn(c) {
  S.conn = c;
  const p = $('connPill');
  p.className = 'pill' + (c === 'open' ? ' ok' : c === 'connecting' ? ' warn' : '');
  p.textContent = MOCK && c === 'open' ? '데모 모드' : { open: '연결됨', connecting: '연결 중…', closed: '연결 안 됨' }[c];
  updateButtons();
}

function connect(url) {
  clearTimeout(retry);
  if (ws) { ws.onclose = null; ws.close(); }
  setConn('connecting');
  try { ws = MOCK ? new MockSocket() : new WebSocket(url); }
  catch (e) { setConn('closed'); retry = setTimeout(() => connect(url), 2000); return; }
  ws.onopen = () => { setConn('open'); SUBS.forEach((s) => ws.send(JSON.stringify({ op: 'subscribe', ...s }))); S.mapPending = false; requestMap(); };
  ws.onmessage = (ev) => handle(JSON.parse(ev.data));
  ws.onclose = () => { setConn('closed'); retry = setTimeout(() => connect(url), 2000); };
  ws.onerror = () => {};
}

function handle(m) {
  if (m.op === 'service_response') { onService(m); return; }
  if (m.op !== 'publish') return;
  const now = Date.now();
  switch (m.topic) {
    case '/mission/status': S.status = JSON.parse(m.msg.data); renderMission(); flowStatus(); drawMap(); break;
    case '/mission/graph':
      if (m.msg.data !== S.graphKey) {
        S.graphKey = m.msg.data; S.graph = JSON.parse(m.msg.data); flowGraph(); drawMap();
      }
      break;
    case '/mission/load_result': if (typeof editorOnLoadResult === 'function') editorOnLoadResult(JSON.parse(m.msg.data)); break;
    case '/mission/safety': S.safety = JSON.parse(m.msg.data); S.safetyAt = now; renderSafety(); drawMap(); break;
    case '/mission/robot_pose': S.pose = JSON.parse(m.msg.data); S.poseAt = now; drawMap(); break;
    case '/odom': S.odom = m.msg; S.odomAt = now; break;
    case '/amcl_pose': S.amcl = m.msg; S.amclAt = now; break;
  }
}

/* ---------- 서비스 호출(제어 버튼) ---------- */
function callService(name) {
  if (!ws || S.conn !== 'open') return;
  const id = 'c' + (++reqId);
  pending[id] = name;
  ws.send(JSON.stringify({ op: 'call_service', service: `/mission/${name}`, type: 'std_srvs/srv/Trigger', id }));
}
function onService(m) {
  if (m.id === 'getmap') { onMapResponse(m); return; }
  if (String(m.id).startsWith('ed_')) { if (typeof editorOnService === 'function') editorOnService(m); return; }
  const name = pending[m.id]; delete pending[m.id];
  const v = m.values || {};
  toast(m.result === false ? `${name} 호출 실패` : (v.message || (v.success ? '완료' : '거부됨')));
}
let toastT = null;
function toast(t) {
  const e = $('toast'); e.textContent = t; e.classList.add('show');
  clearTimeout(toastT); toastT = setTimeout(() => e.classList.remove('show'), 2200);
}
function updateButtons() {
  const open = S.conn === 'open', st = S.status ? S.status.status : 'idle';
  $('bStart').disabled = !open || st === 'running' || st === 'paused';
  $('bPause').disabled = !open || st !== 'running';
  $('bResume').disabled = !open || st !== 'paused';
  $('bStop').disabled = !open || !(st === 'running' || st === 'paused');
  if (typeof editorSync === 'function') editorSync();
}
[['bStart', 'start'], ['bPause', 'pause'], ['bResume', 'resume'], ['bStop', 'stop']]
  .forEach(([id, svc]) => $(id).addEventListener('click', () => callService(svc)));

/* ---------- 임무 패널 ---------- */
const STATUS_LABEL = { idle: '대기', running: '실행 중', paused: '일시정지', finished: '종료', stopped: '정지됨' };
const ACTION_TYPES = ['go_to', 'drive', 'rotate'];                  // Nav2 목표를 보내는 상태들 (엔진과 같은 목록)
const isBadOutcome = (name) => /abort|fail|error|cancel/i.test(name);   // 결과 이름으로 성공/실패 색을 추정
const fmt = (n, d = 2) => (n === null || n === undefined || Number.isNaN(n)) ? '—' : Number(n).toFixed(d);

function renderMission() {
  const s = S.status; if (!s) return;
  const pill = $('missionPill');
  pill.textContent = STATUS_LABEL[s.status] || s.status;
  pill.className = 'pill' + (s.status === 'running' ? ' ok' : s.status === 'paused' ? ' warn'
    : s.status === 'finished' ? (isBadOutcome(s.result) ? ' bad' : ' ok') : '');
  $('stateName').textContent = s.state || (s.result ? `→ ${s.result}` : '—');
  $('stateSub').textContent = s.state ? (s.waiting
    ? `${s.state_type} · 실패해서 ${fmt(s.retry_in, 1)}초 뒤 같은 목표를 다시 시도 (${s.attempt}번째 재시도${s.give_up_after ? `, 총 ${fmt(s.total_time, 0)} / ${fmt(s.give_up_after, 0)}초` : ''})`
    : s.state_type) : (s.status === 'finished' ? '임무가 끝났습니다' : ' ');
  $('mName').textContent = s.mission;
  $('mTime').textContent = s.state ? (s.limit ? `${fmt(s.state_time, 1)} / ${fmt(s.limit, 0)} s` : `${fmt(s.state_time, 1)} s`) : '—';
  $('bar').style.width = s.state && s.limit ? Math.min(100, s.state_time / s.limit * 100) + '%' : '0';
  $('mTry').textContent = s.state && ACTION_TYPES.includes(s.state_type) ? `${s.attempt + 1} / ${s.retry < 0 ? '∞' : s.retry + 1}` : '—';
  const fb = s.feedback || {};
  const arr = fb.arrival;                                          // go_to: 목표와의 실제 거리/방향 오차와 도착 기준
  if (arr) {
    const w = fb.arrive_within || {};
    $('mDist').innerHTML = `${fmt(arr.distance, 2)}<span class="u">m</span> · ${fmt(Math.abs(arr.yaw_deg), 0)}<span class="u">°</span>`;
    $('mDist').title = `도착 기준: 거리 ${w.distance} m 이내` + (w.yaw_deg == null ? ', 방향은 보지 않음' : `, 방향 ${w.yaw_deg}° 이내`);
  } else $('mDist').title = '';
  if (!arr) $('mDist').innerHTML = fb.distance_remaining !== undefined ? `${fmt(fb.distance_remaining, 2)}<span class="u">m</span>`
    : fb.angle_remaining !== undefined ? `${fmt(fb.angle_remaining, 0)}<span class="u">°</span>` : '—';
  $('mResult').textContent = s.result || '—';
  const h = $('hist');
  h.innerHTML = '';
  if (!s.history.length) h.innerHTML = '<li class="muted">아직 없음</li>';
  s.history.slice().reverse().slice(0, 8).forEach((e) => {
    const li = document.createElement('li');
    const a = document.createElement('span'); a.className = 'mono'; a.textContent = `${e.from} → ${e.to}`;
    const b = document.createElement('span'); b.className = 'oc' + (e.outcome === 'succeeded' || e.outcome === 'done' ? '' : ' bad');
    b.textContent = `${e.outcome}${e.dur !== undefined ? ` · ${fmt(e.dur, 1)}초 걸림` : ''}`;
    li.append(a, b); h.append(li);
  });
  updateButtons();
}

/* ---------- 충돌 감시(장애물 때문에 멈춤/감속) ---------- */
// mission_node가 감시기의 입력·출력 속도를 비교해서 /mission/safety로 알려 줍니다. state: clear | slow | stop | off(감시기 꺼짐)
const safeNow = () => (S.safety && Date.now() - S.safetyAt < STALE_MS ? S.safety : null);

function renderSafety() {
  const sf = safeNow(), b = $('safetyBanner');
  const run = S.status && (S.status.status === 'running' || S.status.status === 'paused');
  if (sf && (sf.state === 'stop' || sf.state === 'slow')) {
    const stop = sf.state === 'stop';
    const lim = run && S.status.limit ? ' 이 상태의 제한 시간은 계속 흐릅니다.' : '';
    b.className = 'banner' + (stop ? ' bad' : '');
    b.innerHTML = stop
      ? `<b>장애물 때문에 멈춤</b> · ${fmt(sf.for, 1)}초째<span class="sub">장애물이 치워지면 자동으로 다시 출발합니다.${lim}</span>`
      : `<b>장애물이 가까워 감속 중</b> · 속도 ${Math.round(sf.ratio * 100)}%<span class="sub">더 가까워지면 멈춥니다.</span>`;
    b.hidden = false;
  } else b.hidden = true;

  const bl = $('mBlocked');
  if (sf && sf.monitor && (sf.stop_total > 0 || sf.episodes > 0)) bl.innerHTML = `${fmt(sf.stop_total, 1)}<span class="u">초</span> (${sf.episodes}회)`;
  else bl.textContent = sf && sf.monitor ? '없음' : '—';

  const r = $('rSafe');
  const txt = !sf ? '—' : sf.state === 'off' ? '꺼짐' : sf.state === 'stop' ? '정지' : sf.state === 'slow' ? `감속 ${Math.round(sf.ratio * 100)}%` : '정상';
  r.textContent = txt;
  r.className = !sf || sf.state === 'clear' ? '' : sf.state === 'off' ? 'stale' : '';
  r.style.color = sf && sf.state === 'stop' ? 'var(--bad)' : sf && sf.state === 'slow' ? 'var(--warn)' : '';
  r.title = sf && sf.state === 'off' ? '충돌 감시기가 실행 중이 아닙니다. ros2 launch testbot_nav2 nav2_safe.launch.py 로 실행하면 켜집니다' : '';
}
setInterval(renderSafety, 500);      // 메시지가 끊기면 배너를 거두기 위한 주기 갱신

/* ---------- 로봇 패널 ---------- */
function quatYaw(q) { return Math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z)); }
function renderRobot() {
  const now = Date.now();
  const tfOk = S.pose && S.pose.valid && now - S.poseAt < STALE_MS;
  const amclOk = S.amcl && now - S.amclAt < STALE_MS, odomOk = S.odom && now - S.odomAt < STALE_MS;
  let pose = null, src = '데이터 없음';
  if (tfOk) { pose = { x: S.pose.x, y: S.pose.y, yaw: S.pose.yaw }; src = 'map 프레임 (TF)'; }
  else if (amclOk) { const a = S.amcl.pose.pose; pose = { x: a.position.x, y: a.position.y, yaw: quatYaw(a.orientation) }; src = 'AMCL · map 프레임'; }
  else if (odomOk) { const a = S.odom.pose.pose; pose = { x: a.position.x, y: a.position.y, yaw: quatYaw(a.orientation) }; src = 'odom 프레임 (map 위치 없음)'; }
  $('poseSrc').textContent = src;
  const set = (id, v, unit, ok) => {
    const e = $(id); e.className = ok ? '' : 'stale';
    e.innerHTML = ok ? `${v}<span class="u">${unit}</span>` : '—';
  };
  set('rX', pose ? fmt(pose.x) : '', 'm', !!pose);
  set('rY', pose ? fmt(pose.y) : '', 'm', !!pose);
  set('rYaw', pose ? fmt(pose.yaw * 180 / Math.PI, 1) : '', '°', !!pose);
  const tw = odomOk ? S.odom.twist.twist : null;
  set('rV', tw ? fmt(tw.linear.x) : '', 'm/s', !!tw);
  set('rW', tw ? fmt(tw.angular.z) : '', 'rad/s', !!tw);
}
setInterval(renderRobot, 250);

/* ---------- 지도 패널 ---------- */
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

function requestMap() {
  if (!ws || S.conn !== 'open' || S.mapPending) return;
  S.mapPending = true;
  ws.send(JSON.stringify({ op: 'call_service', service: '/mission/get_map', type: 'std_srvs/srv/Trigger', id: 'getmap' }));
}

function mapFail(text) {
  S.mapPending = false;
  $('mapNote').textContent = `지도를 불러오지 못했습니다: ${text} (5초 뒤 다시 시도)`;
  clearTimeout(S.mapRetry);
  S.mapRetry = setTimeout(requestMap, 5000);
}

function onMapResponse(m) {
  const v = m.values || {};
  if (m.result === false || !v.success) { mapFail(v.message || '서비스 호출 실패'); return; }
  let meta;
  try { meta = JSON.parse(v.message); } catch (e) { mapFail('응답을 해석할 수 없습니다'); return; }
  const img = new Image();
  img.onerror = () => mapFail('지도 이미지를 읽을 수 없습니다');
  img.onload = () => {
    // 마우스 아래 칸이 장애물인지 알려면 픽셀값이 필요해서, 한 번 1:1로 그려서 읽어 둡니다(회색조라 R 채널만 사용).
    const off = document.createElement('canvas');
    off.width = meta.width; off.height = meta.height;
    const octx = off.getContext('2d');
    octx.drawImage(img, 0, 0);
    const rgba = octx.getImageData(0, 0, meta.width, meta.height).data;
    const gray = new Uint8Array(meta.width * meta.height);
    for (let i = 0; i < gray.length; i++) gray[i] = rgba[i * 4];
    S.mapPending = false;
    S.map = { img, res: meta.resolution, ox: meta.origin[0], oy: meta.origin[1], w: meta.width, h: meta.height, gray };
    $('mapNote').textContent = '';
    $('mapMeta').textContent = `${meta.width}×${meta.height}px · ${meta.resolution} m/px · ${(meta.width * meta.resolution).toFixed(1)}×${(meta.height * meta.resolution).toFixed(1)} m`;
    drawMap();
  };
  img.src = 'data:image/png;base64,' + meta.png_base64;
}

// 임무의 '성공' 경로(succeeded/done)를 initial부터 따라가며 상태를 순서대로 모읍니다.
function routeStates(g) {
  const byId = new Map(g.nodes.map((n) => [n.id, n]));
  const next = new Map();
  g.edges.forEach((e) => { if ((e.outcome === 'succeeded' || e.outcome === 'done') && !next.has(e.from)) next.set(e.from, e.to); });
  const seq = [], seen = new Set();
  let cur = g.initial;
  while (cur && byId.has(cur) && byId.get(cur).kind === 'state' && !seen.has(cur)) { seen.add(cur); seq.push(byId.get(cur)); cur = next.get(cur); }
  return seq;
}

let drawQueued = false;
function drawMap() {
  if (drawQueued) return;
  drawQueued = true;
  requestAnimationFrame(() => { drawQueued = false; paintMap(); });
}

function paintMap() {
  const M = S.map;
  if (!M) return;
  const wrap = $('mapWrap'), cv = $('mapCanvas');
  // 카드 폭과 화면 높이 안에 지도 전체가 들어오도록 배율을 정함(스크롤 없이 잘림 방지). 0.25 단위로 내려 또렷함 유지
  const maxH = Math.max(240, Math.min(window.innerHeight * (document.querySelector('.grid.editing') ? 0.62 : 0.7), 720));
  const k = Math.max(0.5, Math.min(6, Math.floor(Math.min((wrap.clientWidth || M.w) / M.w, maxH / M.h) * 4) / 4));
  S.k = k;
  if (cv.width !== M.w * k || cv.height !== M.h * k) { cv.width = M.w * k; cv.height = M.h * k; }
  const g = cv.getContext('2d');
  g.imageSmoothingEnabled = false;
  g.drawImage(M.img, 0, 0, cv.width, cv.height);
  const toC = (x, y) => [(x - M.ox) / M.res * k, (M.h - (y - M.oy) / M.res) * k];
  const accent = css('--accent'), taken = css('--taken'), tgo = css('--t-go'), edge = css('--edge'), surface = css('--surface'), ink = css('--ink');

  const st = S.status, live = st && (st.status === 'running' || st.status === 'paused');
  const visited = new Set();
  if (st) st.history.forEach((h) => { visited.add(h.from); visited.add(h.to); });

  const G = typeof mapGraph === 'function' ? mapGraph() : S.graph;       // 편집 중에는 편집기의 초안을 그림
  if (G) {
    const route = routeStates(G).filter((n) => n.type === 'go_to' && n.pose);
    if (route.length > 1) {                                  // 이동 순서를 점선으로 이음
      g.save(); g.setLineDash([6, 5]); g.strokeStyle = edge; g.lineWidth = 1.5; g.beginPath();
      route.forEach((n, i) => { const [x, y] = toC(n.pose.x, n.pose.y); i ? g.lineTo(x, y) : g.moveTo(x, y); });
      g.stroke(); g.restore();
    }
    const order = new Map(route.map((n, i) => [n.id, i + 1]));
    G.nodes.filter((n) => n.kind === 'state' && n.type === 'go_to' && n.pose).forEach((n) => {
      const [x, y] = toC(n.pose.x, n.pose.y);
      const active = live && st.state === n.id;
      const picked = typeof editorSelected === 'function' && editorSelected() === n.id;
      g.save();
      g.strokeStyle = tgo; g.fillStyle = visited.has(n.id) ? taken : tgo; g.lineWidth = 2;
      g.beginPath(); g.moveTo(x, y);                         // 목표 방향 짧은 화살표
      g.lineTo(x + Math.cos(n.pose.yaw) * 20, y - Math.sin(n.pose.yaw) * 20); g.stroke();
      if (picked) { g.strokeStyle = css('--warn'); g.lineWidth = 3; g.setLineDash([4, 3]); g.beginPath(); g.arc(x, y, 15, 0, 7); g.stroke(); g.setLineDash([]); }
      if (active) { g.strokeStyle = accent; g.fillStyle = css('--accent-soft'); g.lineWidth = 3; g.beginPath(); g.arc(x, y, 13, 0, 7); g.fill(); g.stroke(); }
      g.fillStyle = visited.has(n.id) ? taken : tgo; g.beginPath(); g.arc(x, y, 8, 0, 7); g.fill();
      g.fillStyle = '#fff'; g.font = '600 10px system-ui, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
      g.fillText(order.has(n.id) ? String(order.get(n.id)) : '·', x, y + 0.5);
      g.textAlign = 'left'; g.font = '11px system-ui, sans-serif'; g.lineWidth = 3; g.strokeStyle = surface; g.fillStyle = ink;
      g.strokeText(n.id, x + 14, y - 12); g.fillText(n.id, x + 14, y - 12);
      g.restore();
    });
  }

  const now = Date.now();
  const ok = S.pose && S.pose.valid && now - S.poseAt < STALE_MS;
  if (ok) {
    const [x, y] = toC(S.pose.x, S.pose.y), r = 0.15 / M.res * k;        // 지름 약 30cm = 로봇 몸체 크기
    g.save();
    g.fillStyle = accent; g.globalAlpha = 0.25; g.beginPath(); g.arc(x, y, r, 0, 7); g.fill(); g.globalAlpha = 1;
    g.strokeStyle = accent; g.lineWidth = 1.5; g.beginPath(); g.arc(x, y, r, 0, 7); g.stroke();
    const sf = safeNow();                                    // 장애물 때문에 멈추거나 느려졌으면 로봇 둘레에 표시
    if (sf && (sf.state === 'stop' || sf.state === 'slow')) {
      g.strokeStyle = sf.state === 'stop' ? css('--bad') : css('--warn'); g.lineWidth = 3;
      g.setLineDash(sf.state === 'stop' ? [] : [5, 4]); g.beginPath(); g.arc(x, y, r + 5, 0, 7); g.stroke(); g.setLineDash([]);
    }
    g.translate(x, y); g.rotate(-S.pose.yaw);
    g.fillStyle = accent; g.strokeStyle = surface; g.lineWidth = 1.5;
    g.beginPath(); g.moveTo(Math.max(r, 9), 0); g.lineTo(-5, 6); g.lineTo(-5, -6); g.closePath(); g.fill(); g.stroke();
    g.restore();
  }
  $('mapPose').textContent = ok ? '' : `로봇 위치 없음${S.pose && S.pose.reason ? ' — ' + S.pose.reason : ''} (AMCL 초기 위치가 필요할 수 있습니다)`;
}

$('mapCanvas').addEventListener('mousemove', (ev) => {
  const M = S.map; if (!M) return;
  const cv = ev.currentTarget, r = cv.getBoundingClientRect();
  const px = (ev.clientX - r.left) * (cv.width / r.width), py = (ev.clientY - r.top) * (cv.height / r.height);
  const col = Math.floor(px / S.k), row = Math.floor(py / S.k);
  if (col < 0 || row < 0 || col >= M.w || row >= M.h) return;
  const v = M.gray[row * M.w + col];
  const kind = v < 50 ? '장애물' : v >= 240 ? '자유' : '미지';
  $('mapHover').textContent = `x ${((M.ox + px / S.k * M.res)).toFixed(2)}  y ${(M.oy + (M.h - py / S.k) * M.res).toFixed(2)} m · ${kind}`;
});
$('mapCanvas').addEventListener('mouseleave', () => { $('mapHover').textContent = '지도 위에 마우스를 올려보세요'; });
new ResizeObserver(drawMap).observe($('mapWrap'));
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', drawMap);

/* ---------- 그래프 층 계산 (그래프 그리기는 editor.js의 flow 캔버스가 맡음) ---------- */
function computeLayers(g) {
  const byId = new Map(g.nodes.map((n) => [n.id, n]));
  const out = new Map(g.nodes.map((n) => [n.id, []]));
  g.edges.forEach((e) => out.get(e.from).push(e.to));
  const color = new Map(), back = new Set(), post = [];
  const dfs = (u) => {
    color.set(u, 1);
    for (const v of out.get(u)) {
      if (byId.get(v).kind === 'outcome') continue;
      const c = color.get(v) || 0;
      if (c === 1) back.add(u + '>' + v); else if (c === 0) dfs(v);
    }
    color.set(u, 2); post.push(u);
  };
  dfs(g.initial);
  g.nodes.filter((n) => n.kind === 'state' && !color.has(n.id)).forEach((n) => dfs(n.id));
  const depth = new Map(g.nodes.map((n) => [n.id, 0]));
  for (const u of post.reverse()) {                      // 역후위 순서 = 위상 정렬(역방향 엣지 제외)
    for (const v of out.get(u)) {
      if (byId.get(v).kind === 'outcome' || back.has(u + '>' + v)) continue;
      depth.set(v, Math.max(depth.get(v), depth.get(u) + 1));
    }
  }
  const maxState = Math.max(0, ...g.nodes.filter((n) => n.kind === 'state').map((n) => depth.get(n.id)));
  g.nodes.filter((n) => n.kind === 'outcome').forEach((n) => depth.set(n.id, maxState + 1));
  return depth;
}
