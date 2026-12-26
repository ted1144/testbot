'use strict';
/* ---------- 임무 편집기 ----------
   팔레트에서 상태(이동/전진/회전/대기/메시지)를 캔버스로 끌어다 놓고, 오른쪽 포트에서 다음 상태로 선을 이어서 임무를 만듭니다.
   이동 좌표는 지도를 클릭(위치)·드래그(방향)해서 정합니다. "저장하고 적용"을 누르면 /mission/load 로 서버가 검증한 뒤 적용합니다.
   app.js가 부르는 진입점(editorOnGraph 등)만 전역에 내보내고 나머지는 이 함수 안에 가둡니다. */
(() => {
  const NODE_W = 212, HEAD_H = 62, PORT_H = 22, OUT_W = 118, OUT_H = 38;
  const FAIL = ['failed', 'canceled', 'timeout'];
  const FAIL_LABEL = { failed: '실패', canceled: '취소', timeout: '시간 초과' };
  const NAME_OK = /^[\p{L}\p{N}_-]{1,48}$/u;       // 서버(mission_node.NAME_RE)와 같은 규칙
  const STATE_NAME_OK = /^[\p{L}\p{N}_-]{1,32}$/u;
  const TYPES = {
    go_to: { label: '이동', sub: '좌표로', color: 'var(--t-go)', prefix: 'go' },
    drive: { label: '전진·후진', sub: '거리만큼', color: 'var(--t-rel)', prefix: 'drive' },
    rotate: { label: '회전', sub: '각도만큼', color: 'var(--t-rel)', prefix: 'turn' },
    wait: { label: '대기', sub: '잠시 멈춤', color: 'var(--t-wait)', prefix: 'wait' },
    publish: { label: '메시지', sub: '토픽 발행', color: 'var(--t-pub)', prefix: 'say' },
  };
  const isAction = (t) => t === 'go_to' || t === 'drive' || t === 'rotate';
  const okKey = (t) => (isAction(t) ? 'succeeded' : 'done');

  const E = { on: false, d: null, sel: null, dirty: false, split: new Set(), undo: [], drag: null,
    pending: null, reload: false, advWs: null, lists: { user: [], samples: [] }, msg: null, seq: 0, fields: [] };
  const clone = (o) => JSON.parse(JSON.stringify(o));
  const num = (v) => (v === '' || v === null || v === undefined ? NaN : Number(v));
  const good = (v) => Number.isFinite(v);

  // 작은 DOM 도우미
  function h(tag, attrs = {}, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') e.className = v; else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
      else if (v !== false && v !== null && v !== undefined) e.setAttribute(k, v === true ? '' : v);
    }
    kids.flat().forEach((c) => e.append(c));
    return e;
  }

  /* ---------- 초안 <-> 서버 그래프 ---------- */
  function fromGraph(g) {
    const d = { name: g.name, initial: g.initial, outcomes: g.nodes.filter((n) => n.kind === 'outcome').map((n) => n.id), states: {}, layout: {} };
    g.nodes.forEach((n) => {
      if (n.ui) d.layout[n.id] = { x: n.ui.x, y: n.ui.y };
      if (n.kind === 'outcome') return;
      const st = { type: n.type, ...clone(n.params || (n.pose ? { pose: n.pose } : {})), transitions: {}, detail: n.detail };
      if (n.timeout != null) st.timeout = n.timeout;
      if (n.retry) st.retry = n.retry;
      if (n.retry_wait) st.retry_wait = n.retry_wait;
      if (n.give_up_after != null) st.give_up_after = n.give_up_after;
      d.states[n.id] = st;
    });
    g.edges.forEach((e) => { d.states[e.from].transitions[e.outcome] = e.to; });
    ensureLayout(d);
    return d;
  }

  function toMission(d, nameOverride) {
    const states = {};
    Object.entries(d.states).forEach(([id, s]) => {
      const o = { type: s.type };
      if (s.type === 'go_to') {
        o.pose = { x: s.pose.x, y: s.pose.y, yaw: s.pose.yaw, frame: s.pose.frame || 'map' };
        o.xy_tolerance = s.xy_tolerance === undefined ? 0.25 : s.xy_tolerance;                    // 예전 서버 그래프엔 없어서 기본값
        o.yaw_tolerance_deg = s.yaw_tolerance_deg === undefined ? 20 : s.yaw_tolerance_deg;       // null = 방향 무시
      }
      else if (s.type === 'drive') { o.distance = s.distance; o.speed = s.speed; }
      else if (s.type === 'rotate') o.degrees = s.degrees;
      else if (s.type === 'wait') o.seconds = s.seconds;
      else { o.topic = s.topic; o.text = s.text; }
      if (isAction(s.type)) {
        if (s.timeout !== null && s.timeout !== undefined) o.timeout = s.timeout;
        if (s.retry) o.retry = s.retry;
        if (s.retry_wait) o.retry_wait = s.retry_wait;
        if (s.give_up_after !== null && s.give_up_after !== undefined) o.give_up_after = s.give_up_after;
      }
      o.transitions = { ...s.transitions };
      states[id] = o;
    });
    const layout = {};
    Object.entries(d.layout).forEach(([id, p]) => { if (states[id] || d.outcomes.includes(id)) layout[id] = { x: Math.round(p.x), y: Math.round(p.y) }; });
    return { mission: { name: nameOverride || d.name, initial: d.initial, outcomes: [...d.outcomes], states, layout } };
  }

  // 지도 패널과 레이아웃 계산이 쓰는 '그래프' 모양으로
  function draftGraph(d) {
    const nodes = [], edges = [];
    Object.entries(d.states).forEach(([id, s]) => {
      nodes.push({ id, kind: 'state', type: s.type, pose: s.type === 'go_to' ? s.pose : null });
      Object.entries(s.transitions).forEach(([o, to]) => { if (d.states[to] || d.outcomes.includes(to)) edges.push({ from: id, to, outcome: o }); });
    });
    d.outcomes.forEach((id) => nodes.push({ id, kind: 'outcome', type: 'outcome' }));
    return { name: d.name, initial: d.initial, nodes, edges };
  }

  function detailOf(s) {
    const need = { go_to: 'pose', drive: 'distance', rotate: 'degrees', wait: 'seconds', publish: 'topic' }[s.type];
    if (s[need] === undefined && s.detail !== undefined) return s.detail;          // 예전 서버 그래프는 서버가 만든 문구를 그대로 씀
    if (s.type === 'go_to') return `(${+s.pose.x.toFixed(2)}, ${+s.pose.y.toFixed(2)}) · ${Math.round(s.pose.yaw * 180 / Math.PI)}°`;
    if (s.type === 'drive') return good(s.distance) ? `${s.distance > 0 ? '전진' : '후진'} ${Math.abs(s.distance)} m` : '거리 입력 필요';
    if (s.type === 'rotate') return good(s.degrees) ? `${s.degrees > 0 ? '왼쪽' : '오른쪽'} ${Math.abs(s.degrees)}°` : '각도 입력 필요';
    if (s.type === 'wait') return good(s.seconds) ? `${s.seconds} 초` : '시간 입력 필요';
    return s.topic || '토픽 입력 필요';
  }

  /* ---------- 배치 ---------- */
  function portsOf(id) {
    const s = E.d.states[id], t = s.transitions;
    if (!isAction(s.type)) return [{ key: 'done', label: '다음', outs: ['done'], ok: true }];
    const ports = [{ key: 'succeeded', label: '성공하면', outs: ['succeeded'], ok: true }];
    if (!E.split.has(id) && t.failed === t.canceled && t.canceled === t.timeout) ports.push({ key: 'fail', label: '실패·취소·시간 초과', outs: FAIL });
    else FAIL.forEach((o) => ports.push({ key: o, label: FAIL_LABEL[o], outs: [o] }));
    return ports;
  }

  function geom(id) {
    const p = E.d.layout[id];
    if (E.d.states[id]) { const ports = portsOf(id); return { x: p.x, y: p.y, w: NODE_W, h: HEAD_H + ports.length * PORT_H + 6, ports }; }
    return { x: p.x, y: p.y, w: OUT_W, h: OUT_H, ports: [] };
  }

  // 위치가 없는 노드(서버에서 막 불러온 임무 등)를 단계별로 자동 배치
  // 위치가 없는 노드(저장된 배치가 없는 임무)를 단계별 열로 자동 배치. 열이 화면 폭을 넘으면 다음 줄로 접어서 글씨 크기를 지킴
  function ensureLayout(d) {
    const missing = [...Object.keys(d.states), ...d.outcomes].filter((id) => !d.layout[id]);
    if (!missing.length) return;
    let depth = new Map();
    if (d.initial && d.states[d.initial]) depth = computeLayers(draftGraph(d));      // app.js의 층 계산 재사용
    const lastCol = 1 + Math.max(0, ...Object.keys(d.states).map((n) => depth.get(n) || 0));
    const cols = new Map();
    missing.forEach((id) => { const c = d.outcomes.includes(id) ? lastCol : (depth.get(id) || 0); (cols.get(c) || cols.set(c, []).get(c)).push(id); });
    const heightOf = (id) => {
      const st = d.states[id];
      if (!st) return OUT_H;
      const t = st.transitions, same = t.failed === t.canceled && t.canceled === t.timeout;
      return HEAD_H + (isAction(st.type) ? (same ? 2 : 4) : 1) * PORT_H + 6;
    };
    const pitch = NODE_W + 80, avail = ($('edWrap').clientWidth || 900) - 40;
    const perRow = Math.max(2, Math.floor(avail / pitch));
    const order = [...cols.keys()].sort((x, y) => x - y);
    const rowTop = [];                                      // 줄마다 가장 큰 열 높이만큼 아래로 내려 겹치지 않게
    order.forEach((c) => {
      const r = Math.floor(c / perRow);
      const h = cols.get(c).reduce((sum, id) => sum + heightOf(id) + 34, 0);
      rowTop[r] = Math.max(rowTop[r] || 0, h);
    });
    const rowY = [36];
    rowTop.forEach((h, r) => { rowY[r + 1] = rowY[r] + (h || 0) + 26; });
    order.forEach((c) => {
      const r = Math.floor(c / perRow);
      let y = rowY[r];
      cols.get(c).forEach((id) => {
        d.layout[id] = { x: 30 + (c % perRow) * pitch, y };
        y += heightOf(id) + 34;
      });
    });
  }

  function freeSpot(x, y, w = NODE_W, h = 110, skip = null) {
    for (let i = 0; i < 40; i++) {
      const clash = Object.keys(E.d.layout).some((id) => {
        if (id === skip || !(E.d.states[id] || E.d.outcomes.includes(id))) return false;
        const g = geom(id);
        return x < g.x + g.w + 10 && x + w + 10 > g.x && y < g.y + g.h + 10 && y + h + 10 > g.y;
      });
      if (!clash) break;
      y += 24;
    }
    return { x, y };
  }

  const goodOutcome = () => E.d.outcomes.find((o) => !isBadOutcome(o)) || E.d.outcomes[0];
  const badOutcome = () => E.d.outcomes.find((o) => isBadOutcome(o)) || E.d.outcomes[E.d.outcomes.length - 1];

  function reachable(d) {
    const seen = new Set(), stack = d.initial ? [d.initial] : [];
    while (stack.length) {
      const n = stack.pop();
      if (seen.has(n) || !d.states[n]) continue;
      seen.add(n);
      stack.push(...Object.values(d.states[n].transitions));
    }
    return seen;
  }

  /* ---------- 편집 동작 ---------- */
  function snap() { E.undo.push(JSON.stringify({ d: E.d, sel: E.sel, split: [...E.split] })); if (E.undo.length > 60) E.undo.shift(); }
  function undo() {
    const s = E.undo.pop();
    if (!s) { toast('되돌릴 내용이 없습니다'); return; }
    const o = JSON.parse(s);
    E.d = o.d; E.sel = o.sel; E.split = new Set(o.split); E.dirty = true;
    refresh(true);
  }
  function touch() { E.dirty = true; E.msg = null; renderHints(); }

  function uniqueName(type) {
    const prefix = TYPES[type].prefix;
    for (let i = 1; ; i++) if (!E.d.states[`${prefix}_${i}`] && !E.d.outcomes.includes(`${prefix}_${i}`)) return `${prefix}_${i}`;
  }

  function defaultState(type) {
    const good1 = goodOutcome(), bad = badOutcome(), t = {};
    if (isAction(type)) { t.succeeded = good1; FAIL.forEach((o) => { t[o] = bad; }); } else t.done = good1;
    const here = S.pose && S.pose.valid ? S.pose : null;
    const base = {
      go_to: { type, pose: { x: here ? +here.x.toFixed(2) : 0, y: here ? +here.y.toFixed(2) : 0, yaw: here ? +here.yaw.toFixed(2) : 0, frame: 'map' }, xy_tolerance: 0.25, yaw_tolerance_deg: 20, timeout: 120, retry: -1, retry_wait: 3, give_up_after: 600 },
      drive: { type, distance: 1, speed: 0.15, timeout: null, retry: 0 },
      rotate: { type, degrees: 90, timeout: null, retry: 0 },
      wait: { type, seconds: 3 },
      publish: { type, topic: '/mission/announce', text: '안녕하세요' },
    }[type];
    return { ...base, transitions: t };
  }

  // pos가 있으면 그 자리에(끌어다 놓기), 없으면 선택한 상태 뒤에 이어 붙임(클릭)
  function addNode(type, pos) {
    snap();
    const d = E.d, id = uniqueName(type), st = defaultState(type);
    d.states[id] = st;
    const after = !pos && E.sel && d.states[E.sel] ? E.sel : null;
    if (after) {
      const prev = d.states[after], k = okKey(prev.type);
      st.transitions[okKey(type)] = prev.transitions[k];            // 새 상태가 이전의 다음 목적지를 이어받고
      prev.transitions[k] = id;                                     // 이전 상태는 새 상태로 연결
      const g = geom(after);
      pos = freeSpot(g.x + g.w + 64, g.y, NODE_W, HEAD_H + 3 * PORT_H, id);
    } else if (!pos) {
      const wrap = $('edWrap');
      pos = freeSpot(wrap.scrollLeft + 30, wrap.scrollTop + 30, NODE_W, HEAD_H + 3 * PORT_H, id);
    }
    pos = freeSpot(Math.max(4, Math.round(pos.x / 10) * 10), Math.max(4, Math.round(pos.y / 10) * 10), NODE_W, HEAD_H + 3 * PORT_H, id);   // 겹치면 아래로 밀어 놓음
    d.layout[id] = { x: pos.x, y: pos.y };
    if (!d.initial || !d.states[d.initial] || Object.keys(d.states).length === 1) d.initial = id;
    E.sel = id;
    touch();
    refresh(true);
    if (type === 'go_to') toast('지도를 클릭해서 이동할 위치를 정하세요 (드래그하면 방향)');
  }

  function removeState(id) {
    const d = E.d, gone = d.states[id];
    if (!gone) return;
    snap();
    const next = gone.transitions[okKey(gone.type)];             // 지운 상태를 건너뛰어 이전 상태가 그 다음으로 이어지게 함
    delete d.states[id]; delete d.layout[id]; E.split.delete(id);
    const skipTo = d.states[next] || d.outcomes.includes(next) ? next : goodOutcome();
    Object.values(d.states).forEach((s) => Object.keys(s.transitions).forEach((o) => {
      if (s.transitions[o] === id) s.transitions[o] = FAIL.includes(o) ? badOutcome() : skipTo;     // 실패 경로는 실패 결과로, 성공 경로는 건너뜀
    }));
    if (d.initial === id) d.initial = d.states[next] ? next : (Object.keys(d.states)[0] || null);
    E.sel = null;
    touch();
    refresh(true);
  }

  function connect(fromId, port, toId) {
    if (fromId === toId) { toast('자기 자신으로는 연결할 수 없습니다'); return; }
    snap();
    port.outs.forEach((o) => { E.d.states[fromId].transitions[o] = toId; });
    touch();
    refresh(false);
  }

  function rename(id, raw) {
    const name = raw.trim();
    if (name === id) return true;
    if (!STATE_NAME_OK.test(name)) { toast('이름은 글자·숫자·밑줄·하이픈만, 32자까지'); return false; }
    if (E.d.states[name] || E.d.outcomes.includes(name)) { toast(`'${name}' 이름이 이미 있습니다`); return false; }
    snap();
    const d = E.d, rebuilt = {};
    Object.entries(d.states).forEach(([k, s]) => { rebuilt[k === id ? name : k] = s; });     // 순서 유지
    d.states = rebuilt;
    Object.values(d.states).forEach((s) => Object.keys(s.transitions).forEach((o) => { if (s.transitions[o] === id) s.transitions[o] = name; }));
    d.layout[name] = d.layout[id]; delete d.layout[id];
    if (d.initial === id) d.initial = name;
    if (E.split.delete(id)) E.split.add(name);
    E.sel = name;
    touch();
    return true;
  }

  /* ---------- 캔버스 그리기 ---------- */
  const SVGNS = 'http://www.w3.org/2000/svg';
  function s(tag, attrs = {}, ...kids) {
    const e = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    kids.flat().forEach((c) => e.append(c));
    return e;
  }

  function render() {
    const svg = $('edSvg'), d = E.d, wrap = $('edWrap'), view = !E.on;
    svg.replaceChildren();
    svg.removeAttribute('viewBox');
    if (!d) {
      svg.setAttribute('width', Math.max(200, wrap.clientWidth - 2)); svg.setAttribute('height', 160);
      svg.append(s('text', { x: 20, y: 80, fill: 'var(--soft)', 'font-size': 14 }, '로봇에 연결되면 임무 그래프가 여기 나타납니다.'));
      return;
    }
    const live = reachable(d);
    const mk = (id, cls) => s('marker', { id, viewBox: '0 0 10 10', refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: 'auto' }, s('path', { d: 'M0,0 L10,5 L0,10 z', class: cls }));
    svg.append(s('defs', {}, mk('ed-ok', 'ah-hot'), mk('ed-bad', 'ah'), mk('ed-rub', 'ah-hot'), mk('ed-taken', 'ah-taken'), mk('ed-hot', 'ah-hot')));

    // 실시간 보기: 실행 기록으로 지나온 상태/선과 현재 상태를 칠함
    const st = view ? S.status : null, running = !!st && (st.status === 'running' || st.status === 'paused');
    const hist = st ? st.history : [], visited = new Set(), lastH = hist.length ? hist[hist.length - 1] : null;
    hist.forEach((h) => { visited.add(h.from); visited.add(h.to); });

    const ids = [...Object.keys(d.states), ...d.outcomes];
    let maxX = 0, maxY = 0;
    const edgeLayer = s('g'), nodeLayer = s('g');
    ids.forEach((id) => {
      const g = geom(id);
      maxX = Math.max(maxX, g.x + g.w); maxY = Math.max(maxY, g.y + g.h);
      g.ports.forEach((p, i) => {
        const tid = d.states[id].transitions[p.outs[0]];
        if (!d.states[tid] && !d.outcomes.includes(tid)) return;
        const t = geom(tid), x1 = g.x + g.w, y1 = g.y + HEAD_H + i * PORT_H + PORT_H / 2, x2 = t.x, y2 = t.y + t.h / 2;
        const dx = Math.max(46, Math.abs(x2 - x1) / 2);
        const taken = view && hist.some((h) => h.from === id && h.to === tid && p.outs.includes(h.outcome));
        const hot = taken && running && lastH && lastH.from === id && lastH.to === tid && p.outs.includes(lastH.outcome);
        edgeLayer.append(s('path', { d: `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`,
          class: `ed-e ${p.ok ? 'ok' : 'bad'}${hot ? ' hot' : taken ? ' taken' : ''}`,
          'marker-end': `url(#${hot ? 'ed-hot' : taken ? 'ed-taken' : p.ok ? 'ed-ok' : 'ed-bad'})` }));
      });
    });

    ids.forEach((id) => {
      const sd = d.states[id], g = geom(id), isOut = !sd;
      const cls = ['en'];
      if (isOut) cls.push('out', isBadOutcome(id) ? 'badout' : 'good');
      if (E.on && E.sel === id) cls.push('sel');
      if (!isOut && !live.has(id)) cls.push('orphan');
      if (E.drag && E.drag.kind === 'connect' && E.drag.over === id) cls.push('target');
      if (view && visited.has(id)) cls.push('visited');
      if (view && running && st.state === id) cls.push('active', st.status === 'paused' ? 'paused' : 'run');
      if (view && st && st.status === 'finished' && st.result === id) cls.push('result');
      const grp = s('g', { class: cls.join(' '), 'data-node': id, style: isOut ? '' : `--c:${TYPES[sd.type].color}` });
      if (!isOut) grp.append(s('rect', { class: 'ring', x: g.x - 4, y: g.y - 4, width: g.w + 8, height: g.h + 8, rx: 12 }));
      grp.append(s('rect', { class: 'box', x: g.x, y: g.y, width: g.w, height: g.h, rx: isOut ? g.h / 2 : 9 }));
      if (isOut) {
        grp.append(s('text', { class: 'nm', x: g.x + g.w / 2, y: g.y + g.h / 2 + 5, 'text-anchor': 'middle' }, id));
        grp.append(s('title', {}, `종료 결과: ${id}`));
      } else {
        grp.append(s('text', { class: 'ty', x: g.x + 12, y: g.y + 18 }, TYPES[sd.type].label));
        grp.append(s('text', { class: 'nm', x: g.x + 12, y: g.y + 38 }, id));
        grp.append(s('text', { class: 'dt', x: g.x + 12, y: g.y + 55 }, detailOf(sd)));
        if (d.initial === id) grp.append(s('text', { class: 'start', x: g.x + g.w - 10, y: g.y + 18, 'text-anchor': 'end' }, '▶ 시작'));
        g.ports.forEach((p, i) => {
          const cy = g.y + HEAD_H + i * PORT_H + PORT_H / 2;
          grp.append(s('text', { class: `pl ${p.ok ? 'ok' : 'bad'}`, x: g.x + g.w - 14, y: cy + 4 }, p.label));
          grp.append(s('circle', { class: `port ${p.ok ? 'ok' : 'bad'}`, cx: g.x + g.w, cy, r: 6 }));
          grp.append(s('circle', { class: 'portHit', cx: g.x + g.w, cy, r: 12, 'data-port': `${id}|${p.key}` }));
        });
        if (!live.has(id)) grp.append(s('title', {}, '시작 상태에서 이어지지 않아 실행되지 않습니다'));
      }
      nodeLayer.append(grp);
    });
    svg.append(edgeLayer, nodeLayer);

    if (E.drag && E.drag.kind === 'connect') {
      const g = geom(E.drag.from), i = E.drag.i;
      const x1 = g.x + g.w, y1 = g.y + HEAD_H + i * PORT_H + PORT_H / 2, x2 = E.drag.x, y2 = E.drag.y, dx = Math.max(46, Math.abs(x2 - x1) / 2);
      svg.append(s('path', { d: `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`, class: 'ed-e rubber', 'marker-end': 'url(#ed-rub)' }));
    }
    if (!Object.keys(d.states).length) {
      svg.append(s('text', { x: 40, y: 110, fill: 'var(--soft)', 'font-size': 14 }, '위의 상태 버튼을 이곳으로 끌어다 놓아 임무를 시작하세요.'));
    }
    if (view) {
      // 실시간 보기: 카드 폭에 맞춰 줄이되 글씨가 너무 작아지지 않게 65%까지만 줄임. 넘치면 가로 스크롤
      const w = maxX + 36, hgt = maxY + 28, k = Math.min(1, Math.max(0.65, (wrap.clientWidth - 2) / w));
      svg.setAttribute('viewBox', `0 0 ${w} ${hgt}`);
      svg.setAttribute('width', w * k); svg.setAttribute('height', hgt * k);
      E.viewScale = k;
    } else {
      svg.setAttribute('width', Math.max(wrap.clientWidth - 2, maxX + 160));
      svg.setAttribute('height', Math.max(wrap.clientHeight - 2, maxY + 120));
      E.viewScale = 1;
    }
  }

  // 현재 상태가 화면 밖이면 그 상태가 보이도록 스크롤
  function followActive() {
    const st = S.status, wrap = $('edWrap');
    if (E.on || !E.d || !st || !(st.status === 'running' || st.status === 'paused')) { if (!E.on) E.followed = null; return; }
    if (st.state === E.followed || !E.d.states[st.state]) return;
    E.followed = st.state;
    const g = geom(st.state), k = E.viewScale || 1;
    const cx = (g.x + g.w / 2) * k, cy = (g.y + g.h / 2) * k;
    const inX = cx > wrap.scrollLeft + 40 && cx < wrap.scrollLeft + wrap.clientWidth - 40;
    const inY = cy > wrap.scrollTop + 20 && cy < wrap.scrollTop + wrap.clientHeight - 20;
    if (!inX || !inY) wrap.scrollTo({ left: Math.max(0, cx - wrap.clientWidth / 2), top: Math.max(0, cy - wrap.clientHeight / 2) });
  }

  // 서버에서 받은 그래프를 읽기 전용으로 보여 줌 (편집 중이 아닐 때)
  function viewLoad() {
    if (E.on) return;
    if (!S.graph) { E.d = null; render(); return; }
    E.d = fromGraph(S.graph); E.split = new Set(); E.sel = null; E.followed = null;
    $('graphMeta').textContent = `${S.graph.name} · 상태 ${S.graph.nodes.filter((n) => n.kind === 'state').length}개`;
    render(); followActive();
  }

  let rafPending = false;
  const renderSoon = () => { if (!rafPending) { rafPending = true; requestAnimationFrame(() => { rafPending = false; render(); }); } };

  /* ---------- 캔버스 상호작용 ---------- */
  function svgPoint(ev) { const r = $('edSvg').getBoundingClientRect(); return { x: ev.clientX - r.left, y: ev.clientY - r.top }; }

  function nodeAt(p, skip) {
    const ids = [...Object.keys(E.d.states), ...E.d.outcomes].reverse();
    return ids.find((id) => { if (id === skip) return false; const g = geom(id); return p.x >= g.x && p.x <= g.x + g.w && p.y >= g.y && p.y <= g.y + g.h; }) || null;
  }

  function initCanvas() {
    const svg = $('edSvg');
    svg.addEventListener('pointerdown', (ev) => {
      if (!E.on || ev.button !== 0) return;
      const p = svgPoint(ev), portEl = ev.target.closest('[data-port]'), nodeEl = ev.target.closest('[data-node]');
      if (portEl) {
        const [from, key] = portEl.dataset.port.split('|'), ports = geom(from).ports, i = ports.findIndex((q) => q.key === key);
        E.drag = { kind: 'connect', from, port: ports[i], i, x: p.x, y: p.y, over: null };
        svg.setPointerCapture(ev.pointerId);
        select(from, false);
      } else if (nodeEl) {
        const id = nodeEl.dataset.node, g = geom(id);
        E.drag = { kind: 'move', id, dx: p.x - g.x, dy: p.y - g.y, moved: false };
        svg.setPointerCapture(ev.pointerId);
        select(id, true);
      } else select(null, true);
      ev.preventDefault();
    });
    svg.addEventListener('pointermove', (ev) => {
      const dr = E.drag; if (!dr) return;
      const p = svgPoint(ev);
      if (dr.kind === 'move') {
        if (!dr.moved) { snap(); dr.moved = true; }
        E.d.layout[dr.id] = { x: Math.max(4, Math.round((p.x - dr.dx) / 10) * 10), y: Math.max(4, Math.round((p.y - dr.dy) / 10) * 10) };
      } else { dr.x = p.x; dr.y = p.y; dr.over = nodeAt(p, dr.from); }
      renderSoon();
    });
    const end = (ev) => {
      const dr = E.drag; if (!dr) return;
      E.drag = null;
      if (dr.kind === 'connect') { const to = nodeAt(svgPoint(ev), dr.from); if (to) connect(dr.from, dr.port, to); else render(); }
      else { if (dr.moved) touch(); render(); }
    };
    svg.addEventListener('pointerup', end);
    svg.addEventListener('pointercancel', () => { E.drag = null; render(); });

    // 팔레트에서 끌어다 놓기
    const wrap = $('edWrap');
    wrap.addEventListener('dragover', (ev) => { if (E.on) { ev.preventDefault(); wrap.classList.add('dropping'); } });
    wrap.addEventListener('dragleave', () => wrap.classList.remove('dropping'));
    wrap.addEventListener('drop', (ev) => {
      wrap.classList.remove('dropping');
      const t = ev.dataTransfer.getData('text/plain');
      if (!E.on || !t.startsWith('edtype:')) return;
      ev.preventDefault();
      const p = svgPoint(ev);
      addNode(t.slice(7), { x: p.x - NODE_W / 2, y: p.y - 20 });
    });
  }

  function select(id, rerenderInspector) {
    const changed = E.sel !== id;
    E.sel = id;
    render();
    if (changed || rerenderInspector) renderInspector();
    drawMap();
    renderMapHint();
  }

  /* ---------- 지도 클릭으로 위치 정하기 ---------- */
  function poseCheck(x, y) {
    const M = S.map;
    if (!M) return { level: 'soft', text: '지도를 불러오면 장애물 여부를 알려 드립니다' };
    const toRow = (yy) => Math.floor(M.h - (yy - M.oy) / M.res), toCol = (xx) => Math.floor((xx - M.ox) / M.res);
    const col = toCol(x), row = toRow(y);
    if (col < 0 || row < 0 || col >= M.w || row >= M.h) return { level: 'bad', text: '지도 밖입니다' };
    const v = M.gray[row * M.w + col];
    if (v < 50) return { level: 'bad', text: '장애물 위입니다. 로봇이 갈 수 없는 곳이에요' };
    if (v < 240) return { level: 'warn', text: '지도에서 아직 알 수 없는 영역입니다' };
    const r = Math.ceil(0.3 / M.res);
    let best = Infinity;
    for (let dy = -r; dy <= r; dy++) for (let dx = -r; dx <= r; dx++) {
      const c = col + dx, rr = row + dy;
      if (c < 0 || rr < 0 || c >= M.w || rr >= M.h || M.gray[rr * M.w + c] >= 50) continue;
      best = Math.min(best, Math.hypot(dx, dy) * M.res);
    }
    if (best < 0.22) return { level: 'warn', text: `가장 가까운 장애물이 약 ${Math.round(best * 100)}cm — 로봇 반지름(약 15cm)에 여유가 적어 못 갈 수 있어요` };
    return { level: 'ok', text: '이동 가능한 빈 공간입니다' };
  }

  function mapWorld(ev) {
    const M = S.map, cv = $('mapCanvas'), r = cv.getBoundingClientRect();
    const px = (ev.clientX - r.left) * (cv.width / r.width), py = (ev.clientY - r.top) * (cv.height / r.height);
    return { x: M.ox + px / S.k * M.res, y: M.oy + (M.h - py / S.k) * M.res };
  }

  function initMap() {
    const cv = $('mapCanvas');
    let start = null;
    const target = () => (E.on && E.sel && E.d.states[E.sel] && E.d.states[E.sel].type === 'go_to' ? E.d.states[E.sel] : null);
    cv.addEventListener('pointerdown', (ev) => {
      const st = target();
      if (!st || !S.map || ev.button !== 0) return;
      snap();
      start = mapWorld(ev);
      st.pose.x = +start.x.toFixed(2); st.pose.y = +start.y.toFixed(2);
      cv.setPointerCapture(ev.pointerId);
      touch(); poseChanged();
    });
    cv.addEventListener('pointermove', (ev) => {
      const st = target();
      if (!st || !start || !S.map) return;
      const p = mapWorld(ev), dx = p.x - start.x, dy = p.y - start.y;
      if (Math.hypot(dx, dy) > 0.12) st.pose.yaw = +Math.atan2(dy, dx).toFixed(2);     // 끌면 그 방향을 바라보게
      poseChanged();
    });
    const up = () => { start = null; };
    cv.addEventListener('pointerup', up);
    cv.addEventListener('pointercancel', up);
  }

  function poseChanged() { render(); syncInspector(); drawMap(); }

  function renderMapHint() {
    const st = E.on && E.sel && E.d.states[E.sel];
    $('mapHint').textContent = !E.on ? '숫자 = 임무에서의 이동 순서'
      : st && st.type === 'go_to' ? `편집 중: 지도를 클릭하면 '${E.sel}'의 위치, 드래그하면 방향이 정해집니다`
        : '편집 중: 이동(go_to) 상태를 선택하면 지도에서 위치를 정할 수 있어요';
  }

  /* ---------- 속성 패널 ---------- */
  function field(label, get, set, opts = {}) {
    const inp = h('input', { type: opts.text ? 'text' : 'number', step: opts.step || 'any', min: opts.min, max: opts.max, placeholder: opts.placeholder || '', 'aria-label': label });
    const wrap = h('label', { class: opts.wide ? 'wide' : '' }, label, inp);
    const show = () => { const v = get(); inp.value = v === null || v === undefined || (typeof v === 'number' && !good(v)) ? '' : String(v); };
    show();
    inp.addEventListener('focus', () => { E.focusSnap = true; });
    inp.addEventListener('input', () => {
      if (E.focusSnap) { snap(); E.focusSnap = false; }
      const v = opts.text ? inp.value : num(inp.value);
      set(v);
      inp.classList.toggle('invalid', !opts.text && !opts.optional && !good(v));
      touch(); render(); drawMap();
    });
    E.fields.push({ inp, show });
    return wrap;
  }

  function syncInspector() { E.fields.forEach((f) => { if (document.activeElement !== f.inp) f.show(); }); updatePoseNote(); }

  function updatePoseNote() {
    const note = $('edPoseNote'), st = E.sel && E.d.states[E.sel];
    if (!note || !st || st.type !== 'go_to') return;
    const c = poseCheck(st.pose.x, st.pose.y);
    note.className = `note ${c.level}`;
    note.textContent = c.text;
  }

  function renderInspector() {
    const box = $('edInsp'), d = E.d;
    box.replaceChildren(); E.fields = [];
    const id = E.sel, st = id && d.states[id];
    if (!st) {
      box.append(h('div', { class: 'muted' }, id ? `종료 결과 '${id}': 임무가 이 결과로 끝납니다. 끌어서 위치를 옮길 수 있어요.`
        : '상태를 선택하면 여기서 값을 고칠 수 있습니다. 상태 오른쪽의 동그라미에서 다음 상태로 선을 끌어 이어 주세요. (Delete = 삭제, Ctrl+Z = 되돌리기)'));
      return;
    }
    const T = TYPES[st.type];
    const nameInp = h('input', { type: 'text', value: id, maxlength: 32, spellcheck: 'false', 'aria-label': '상태 이름' });
    nameInp.addEventListener('change', () => { if (rename(id, nameInp.value)) { render(); renderInspector(); drawMap(); } else nameInp.value = id; });
    const form = h('div', { class: 'form' }, h('label', {}, '이름', nameInp));
    if (st.type === 'go_to') {
      form.append(field('x (m)', () => st.pose.x, (v) => { st.pose.x = v; }, { step: 0.01 }),
        field('y (m)', () => st.pose.y, (v) => { st.pose.y = v; }, { step: 0.01 }),
        field('방향 (°, 왼쪽이 +)', () => (good(st.pose.yaw) ? +(st.pose.yaw * 180 / Math.PI).toFixed(1) : NaN), (v) => { st.pose.yaw = v * Math.PI / 180; }, { step: 1 }),
        field('도착으로 칠 거리 오차 (m)', () => (st.xy_tolerance === undefined ? 0.25 : st.xy_tolerance), (v) => { st.xy_tolerance = v; }, { step: 0.05, min: 0.05, max: 5 }),
        field('도착으로 칠 방향 오차 (°, 비우면 방향 무시)', () => (st.yaw_tolerance_deg === undefined ? 20 : st.yaw_tolerance_deg), (v) => { st.yaw_tolerance_deg = good(v) ? v : null; }, { step: 5, min: 1, max: 180, optional: true }));
    } else if (st.type === 'drive') {
      form.append(field('거리 (m, 음수 = 후진)', () => st.distance, (v) => { st.distance = v; }, { step: 0.1 }),
        field('속도 (m/s)', () => st.speed, (v) => { st.speed = v; }, { step: 0.05, min: 0.02, max: 1 }));
    } else if (st.type === 'rotate') {
      form.append(field('각도 (°, 왼쪽이 +, 오른쪽은 음수)', () => st.degrees, (v) => { st.degrees = v; }, { step: 5 }));
    } else if (st.type === 'wait') {
      form.append(field('대기 시간 (초)', () => st.seconds, (v) => { st.seconds = v; }, { step: 0.5, min: 0 }));
    } else {
      form.append(field('토픽 (/로 시작)', () => st.topic, (v) => { st.topic = v; }, { text: true }),
        field('보낼 문구', () => st.text, (v) => { st.text = v; }, { text: true }));
    }
    if (isAction(st.type)) {
      form.append(field('제한 시간 (초, 비우면 무제한)', () => st.timeout, (v) => { st.timeout = good(v) ? v : null; }, { step: 1, min: 1, optional: true }),
        field('실패 시 재시도 (회, -1 = 끝없이)', () => st.retry || 0, (v) => { st.retry = good(v) ? Math.max(-1, Math.round(v)) : 0; }, { step: 1, min: -1, optional: true }),
        field('재시도 전 대기 (초)', () => st.retry_wait || 0, (v) => { st.retry_wait = good(v) ? Math.max(0, v) : 0; }, { step: 0.5, min: 0, optional: true }),
        field('최대 기다림 (초, 비우면 무제한)', () => (st.give_up_after === undefined ? null : st.give_up_after), (v) => { st.give_up_after = good(v) && v > 0 ? v : null; }, { step: 10, min: 1, optional: true }));
    }
    box.append(h('h3', {}, `${T.label} · ${id}`), form);

    const row = h('div', { class: 'row' });
    if (st.type === 'go_to') {
      row.append(h('button', { class: 'small', onclick: () => {
        if (!(S.pose && S.pose.valid)) { toast('로봇 위치를 아직 모릅니다 (AMCL 초기 위치 필요)'); return; }
        snap(); st.pose.x = +S.pose.x.toFixed(2); st.pose.y = +S.pose.y.toFixed(2); st.pose.yaw = +S.pose.yaw.toFixed(2);
        touch(); poseChanged();
      } }, '현재 로봇 위치로 채우기'));
    }
    if (isAction(st.type)) {
      const split = E.split.has(id) || !(st.transitions.failed === st.transitions.canceled && st.transitions.canceled === st.transitions.timeout);
      const chk = h('input', { type: 'checkbox' });
      chk.checked = split;
      chk.addEventListener('change', () => {
        snap();
        if (chk.checked) E.split.add(id);
        else { E.split.delete(id); st.transitions.canceled = st.transitions.failed; st.transitions.timeout = st.transitions.failed; toast('실패·취소·시간 초과를 \'실패\'의 이동처로 합쳤습니다'); }
        touch(); render();
      });
      row.append(h('label', { class: 'chk' }, chk, '실패·취소·시간 초과를 따로 연결'));
      // 장애물로 막혀 실패해도 임무를 끝내지 않고 같은 작업을 이어서 시도하는 프리셋
      const keep = h('input', { type: 'checkbox' });
      keep.checked = st.retry < 0;
      keep.addEventListener('change', () => {
        snap();
        if (keep.checked) { st.retry = -1; st.retry_wait = Math.max(st.retry_wait || 0, 3); if (st.give_up_after == null) st.give_up_after = 600; }
        else st.retry = 1;
        touch(); renderInspector(); render();
      });
      row.append(h('label', { class: 'chk', title: '실패하면 대기 후 같은 목표를 다시 보냅니다. 최대 기다림이 지나면 시간 초과 전이로 갑니다.' }, keep, '막히면 풀릴 때까지 계속 시도'));
    }
    row.append(h('button', { class: 'small', disabled: d.initial === id, onclick: () => { snap(); d.initial = id; touch(); render(); renderInspector(); drawMap(); } }, d.initial === id ? '이미 시작 상태' : '여기서 시작하도록 지정'),
      h('button', { class: 'small danger', onclick: () => removeState(id) }, '이 상태 삭제'));
    box.append(row);
    if (st.type === 'go_to') box.append(h('div', { id: 'edPoseNote', class: 'note soft' }));
    if (st.type === 'drive' || st.type === 'rotate') {
      box.append(h('div', { class: 'note soft' }, '현재 위치에서 상대적으로 움직입니다. 장애물이 있으면 로봇이 스스로 멈추고 "실패"로 처리돼요.'));
    }
    updatePoseNote();
  }

  /* ---------- 상단 막대, 저장/적용, 불러오기 ---------- */
  function setMsg(kind, text, list) { E.msg = { kind, text, list }; renderHints(); }

  function renderHints() {
    const box = $('edMsg'), d = E.d;
    if (!d) return;
    box.replaceChildren();
    const live = S.status && (S.status.status === 'running' || S.status.status === 'paused');
    const lines = [];
    if (E.msg) lines.push(E.msg);
    else if (E.dirty) lines.push({ kind: 'warn', text: '아직 로봇에 적용하지 않은 변경이 있습니다.' });
    if (live) lines.push({ kind: 'warn', text: '임무가 실행 중이라 적용할 수 없습니다. 정지한 뒤 적용하세요.' });
    const orphans = Object.keys(d.states).filter((n) => !reachable(d).has(n));
    if (orphans.length) lines.push({ kind: 'warn', text: `시작 상태에서 이어지지 않아 실행되지 않는 상태: ${orphans.join(', ')} (점선으로 표시됨)` });
    if (!Object.keys(d.states).length) lines.push({ kind: 'soft', text: '상태가 하나도 없습니다.' });
    lines.forEach((l) => {
      const div = h('div', { class: `edmsg ${l.kind}`, style: 'margin-top:2px' }, l.text);
      if (l.list) div.append(h('ul', {}, l.list.map((t) => h('li', {}, t))));
      box.append(div);
    });
    ['edApply', 'edSave'].forEach((b) => { $(b).disabled = S.conn !== 'open' || !!live || !Object.keys(d.states).length; });
  }

  function ensureAdvertised() {
    if (!ws || E.advWs === ws) return;
    ws.send(JSON.stringify({ op: 'advertise', topic: '/mission/load', type: 'std_msgs/msg/String' }));
    E.advWs = ws;
  }

  function submit(save) {
    if (S.conn !== 'open') { toast('연결되어 있지 않습니다'); return; }
    const d = E.d, name = $('edName').value.trim();
    if (save && !NAME_OK.test(name)) { setMsg('bad', '임무 이름은 글자·숫자·밑줄·하이픈만 48자까지 쓸 수 있습니다 (저장 파일 이름이 됩니다).'); $('edName').focus(); return; }
    if (!save && !name) { $('edName').value = d.name || 'edited'; }
    d.name = name || d.name || 'edited';
    ensureAdvertised();
    E.pending = { id: `ed_${Date.now()}_${++E.seq}`, save };
    ws.send(JSON.stringify({ op: 'publish', topic: '/mission/load', msg: { data: JSON.stringify({ id: E.pending.id, mission: toMission(d, d.name), ...(save ? { save_as: d.name } : {}) }) } }));
    setMsg('soft', '로봇에 보내는 중…');
    waitReply();
  }

  // 응답이 없으면 대개 mission_node가 예전 코드로 떠 있는 경우입니다.
  function waitReply() {
    const id = E.pending && E.pending.id;
    setTimeout(() => {
      if (E.pending && E.pending.id === id) {
        E.pending = null;
        setMsg('bad', '로봇에서 응답이 없습니다. mission_node가 새 버전으로 실행 중인지 확인하세요 (ros2 launch testbot_core mission.launch.py를 다시 실행).');
      }
    }, 5000);
  }

  function requestList() {
    if (ws && S.conn === 'open') ws.send(JSON.stringify({ op: 'call_service', service: '/mission/list', type: 'std_srvs/srv/Trigger', id: 'ed_list' }));
  }

  function fillOpenList() {
    const sel = $('edOpen');
    sel.replaceChildren(h('option', { value: '' }, '선택…'));
    const grp = (label, names) => { if (names.length) sel.append(h('optgroup', { label }, names.map((n) => h('option', { value: n }, n)))); };
    grp('내 임무', E.lists.user); grp('예제', E.lists.samples);
  }

  function loadFromGraph() {
    if (!S.graph) return;
    E.d = fromGraph(S.graph); E.split = new Set(); E.undo = []; E.dirty = false; E.sel = null; E.reload = false;
    $('edName').value = E.d.name;
    refresh(true);
  }

  function newMission() {
    if (E.dirty && !confirm('저장하지 않은 변경이 사라집니다. 새 임무를 만들까요?')) return;
    E.d = { name: '', initial: null, outcomes: ['finished', 'aborted'], states: {}, layout: { finished: { x: 520, y: 40 }, aborted: { x: 520, y: 120 } } };
    E.split = new Set(); E.undo = []; E.dirty = false; E.sel = null; E.msg = null;
    $('edName').value = '';
    refresh(true);
  }

  function refresh(inspector) {
    render(); renderHints(); renderMapHint();
    if (inspector) renderInspector();
    drawMap();
  }

  /* ---------- 켜기/끄기 ---------- */
  function openEditor() {
    if (!S.graph) { toast('연결된 임무가 없습니다'); return; }
    if (S.graph.nodes.some((n) => n.kind === 'state' && !n.params)) {          // 편집 정보(params)가 없는 예전 mission_node
      toast('mission_node가 예전 버전이라 편집할 수 없습니다. ros2 launch testbot_core mission.launch.py를 다시 실행하세요');
      return;
    }
    E.on = true;
    document.querySelector('.grid').classList.add('editing');
    $('viewer').hidden = true; $('edTools').hidden = false; $('edFoot').hidden = false;
    $('edWrap').classList.remove('view'); $('edSvg').setAttribute('aria-label', '임무 편집 캔버스');
    $('bEdit').textContent = '편집 끝내기';
    loadFromGraph(); requestList();
    setTimeout(render, 0);
  }

  function closeEditor() {
    if (E.dirty && !confirm('저장하지 않은 변경이 사라집니다. 편집을 닫을까요?')) return;
    E.on = false; E.drag = null;
    document.querySelector('.grid').classList.remove('editing');
    $('viewer').hidden = false; $('edTools').hidden = true; $('edFoot').hidden = true;
    $('edWrap').classList.add('view'); $('edSvg').setAttribute('aria-label', '임무 그래프');
    $('bEdit').textContent = '임무 편집';
    renderMapHint(); drawMap();
    viewLoad();
  }

  function syncButtons() {
    const live = S.status && (S.status.status === 'running' || S.status.status === 'paused');
    const b = $('bEdit');
    b.disabled = S.conn !== 'open' || (!E.on && !!live);
    b.title = !E.on && live ? '실행 중에는 편집할 수 없습니다. 정지한 뒤 편집하세요' : '';
    if (E.on) renderHints();
  }

  /* ---------- app.js가 부르는 진입점 ---------- */
  window.mapGraph = () => (E.on && E.d ? draftGraph(E.d) : S.graph);
  window.editorSelected = () => (E.on ? E.sel : null);
  window.editorSync = syncButtons;
  window.flowGraph = () => { if (E.on) { if (E.reload || !E.dirty) loadFromGraph(); } else viewLoad(); };
  window.flowStatus = () => { if (!E.on) { renderSoon(); followActive(); } };
  window.editorOnService = (m) => {
    if (m.id !== 'ed_list') return;
    try { const v = JSON.parse((m.values || {}).message); E.lists = { user: v.user || [], samples: v.samples || [] }; fillOpenList(); } catch (e) { /* 목록 없이도 편집은 가능 */ }
  };
  window.editorOnLoadResult = (r) => {
    if (!E.pending || r.id !== E.pending.id) return;
    const wasOpen = E.pending.open;
    E.pending = null;
    if (!r.ok) { setMsg('bad', r.message || '적용하지 못했습니다', r.errors); return; }
    E.dirty = false; E.msg = null;
    if (wasOpen) { E.reload = true; if (S.graph && S.graph.name === r.name) loadFromGraph(); $('edName').value = r.name; }
    setMsg('ok', r.message, r.warnings && r.warnings.length ? r.warnings : undefined);
    toast(r.message);
    requestList();
  };

  /* ---------- 연결 ---------- */
  function init() {
    const pal = $('edPalette');
    Object.entries(TYPES).forEach(([type, t]) => {
      const chip = h('div', { class: 'chip', draggable: 'true', role: 'button', tabindex: '0', title: `${t.label}: ${t.sub}. 캔버스로 끌어다 놓거나 클릭`, style: `--c:${t.color}` }, t.label, h('small', {}, t.sub));
      chip.addEventListener('dragstart', (ev) => { ev.dataTransfer.setData('text/plain', `edtype:${type}`); ev.dataTransfer.effectAllowed = 'copy'; });
      chip.addEventListener('click', () => E.on && addNode(type, null));
      chip.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); if (E.on) addNode(type, null); } });
      pal.append(chip);
    });
    pal.append(h('span', { class: 'hint' }, '상태를 선택한 채 클릭하면 그 뒤에 이어 붙습니다'));
    $('bEdit').addEventListener('click', () => (E.on ? closeEditor() : openEditor()));
    $('edClose').addEventListener('click', closeEditor);
    $('edNew').addEventListener('click', newMission);
    $('edSave').addEventListener('click', () => submit(true));
    $('edApply').addEventListener('click', () => submit(false));
    $('edName').addEventListener('input', () => { E.d.name = $('edName').value.trim(); E.dirty = true; });
    $('edOpen').addEventListener('change', (ev) => {
      const name = ev.target.value; if (!name) return;
      ev.target.value = '';
      if (E.dirty && !confirm('저장하지 않은 변경이 사라집니다. 불러올까요? (불러오면 바로 로봇에 적용됩니다)')) return;
      ensureAdvertised();
      E.pending = { id: `ed_${Date.now()}_${++E.seq}`, open: true };
      ws.send(JSON.stringify({ op: 'publish', topic: '/mission/load', msg: { data: JSON.stringify({ id: E.pending.id, open: name }) } }));
      setMsg('soft', `'${name}' 불러오는 중…`);
      waitReply();
    });
    document.addEventListener('keydown', (ev) => {
      if (!E.on) return;
      const tag = (document.activeElement && document.activeElement.tagName) || '';
      if (['INPUT', 'SELECT', 'TEXTAREA'].includes(tag)) return;
      if ((ev.key === 'Delete' || ev.key === 'Backspace') && E.sel && E.d.states[E.sel]) { ev.preventDefault(); removeState(E.sel); }
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'z') { ev.preventDefault(); undo(); }
    });
    window.addEventListener('beforeunload', (ev) => { if (E.on && E.dirty) { ev.preventDefault(); ev.returnValue = ''; } });
    new ResizeObserver(() => E.d && render()).observe($('edWrap'));
    initCanvas(); initMap();
  }
  init();
  render();
})();
