"""UI 패널 스크립트 — 통계 타일(스파크라인·색 기준), 전체 기기 표(정렬), 기기 상세 표, 소스 건강, 저장 세션 목록.

담당: 서버 응답을 DOM 으로 바꾸는 일. 값은 textContent 로만 넣는다(XSS 방지).
담당하지 않음: 그래프 엔진(charts_js), 폴링 순서(app_js), 스펙 사이드바·녹화 막대(tiers_js).
"""
from __future__ import annotations

JS = r"""
let DEVMAP = {}, OV_SORT = {i: -1, dir: 1}, LAST_OV = [];
function agg(layers, fn, mode) {
  const m = new Map();
  layers.forEach(l => l.t.forEach((t, k) => { const v = fn(l, k); if (v === null || v === undefined) return;
    m.set(t, mode === "max" ? Math.max(m.has(t) ? m.get(t) : -Infinity, v) : (m.get(t) || 0) + v); }));
  return [...m.entries()].sort((a, b) => a[0] - b[0]).map(e => e[1]);
}
const onlineState = (l, k) => l.cols.state[k] !== "disconnected" ? 1 : 0;
function level(v, thr) { if (!thr) return ""; return v >= thr[1] ? "bad" : v >= thr[0] ? "warn" : "ok"; }
function statDefs(rows, layers, onlineCount) {
  const max = fn => rows.length ? Math.max(...rows.map(r => fn(r) || 0)) : 0, sum = fn => rows.reduce((p, r) => p + (fn(r) || 0), 0);
  const live = rows.filter(r => r.state !== null && (r.age_s || 0) < STALE_S);
  const col = k => (l, i) => l.cols[k][i];
  return [
    {t: "온라인 기기", v: onlineCount === null ? rows.filter(r => r.online).length : onlineCount, u: "/ " + rows.length + "대", lv: v => v >= rows.length ? "ok" : v === 0 ? "bad" : "warn", s: agg(layers, onlineState, "sum")},
    {t: "업링크 합계", v: sum(r => r.wire_kbps), d: 0, u: "kbps", lv: v => level(v, STAT_THRESHOLDS.uplink), s: agg(layers, col("wire_kbps"), "sum")},
    {t: "gap p99", v: max(r => r.gap_p99_ms), d: 0, u: "ms", lv: v => level(v, [GAP_WARN, GAP_BAD]), s: agg(layers, col("gap_max_ms"), "max")},
    {t: "seq 손실(1분)", v: sum(r => r.seq_lost), d: 0, u: "", lv: v => v > 0 ? "bad" : "ok", s: agg(layers, col("seq_lost"), "sum")},
    {t: "재생 중", v: rows.filter(r => TTS_STATES[r.state]).length, d: 0, u: "대", lv: () => "", s: agg(layers, (l, k) => TTS_STATES[l.cols.state[k]] ? 1 : 0, "sum")},
    {t: "CPU 최대", v: max(r => r.cpu_total), d: 1, u: "%", lv: v => level(v, STAT_THRESHOLDS.cpu), s: agg(layers, col("cpu_total"), "max")},
    {t: "PSS 최대", v: max(r => r.pss_kb) / 1024, d: 0, u: "MB", lv: v => level(v, STAT_THRESHOLDS.pss), s: agg(layers, (l, k) => l.cols.pss_kb[k] === null ? null : l.cols.pss_kb[k] / 1024, "max")},
  ];
}
function renderStats(rows, layers, onlineCount) {
  const box = $("stats"); box.textContent = ""; const pending = [];
  statDefs(rows, layers, onlineCount).forEach((d, i) => {
    const cv = el("canvas", {}), cls = d.lv(d.v);
    box.appendChild(el("div", {class: "stat " + cls}, el("div", {class: "t", text: d.t}),
      el("div", {}, el("span", {class: "v", text: d.d === undefined ? String(d.v) : f(d.v, d.d)}), el("span", {class: "u", text: d.u})), cv));
    pending.push([cv, d.s, PALETTE[i % PALETTE.length]]); });
  pending.forEach(([cv, s, c]) => spark(cv, s, c));
}

const SOURCE_NAMES = {manual: "수동", tap: "register", orc_db: "ORC DB", tts_burst: "TTS 버스트", correlation: "로그 상관", ops: "ops 추정", none: "미식별"};
function roleControl(r) {
  const sel = el("select", {}, [["", "선택"], ["speaker", "speaker"], ["wallpad", "wallpad"], ["other", "기타"], ["__clear__", "지정 해제"]].map(([v, t]) => el("option", {value: v, text: t})));
  const dev = el("input", {placeholder: "device_id(선택)", size: 14}), btn = el("button", {text: "역할 지정"});
  const apply = async () => {
    const role = sel.value === "__clear__" ? "" : sel.value;
    const q = site() + "&ip=" + encodeURIComponent(r.ip) + "&role=" + encodeURIComponent(role) + "&device_id=" + encodeURIComponent(dev.value);
    const s = await j("/api/identity?" + q, {method: "POST", headers: H}); setStatus(s.error || s.message || "", !!s.error);
    await loadDevices(); await poll();
  };
  btn.onclick = () => {
    if (sel.value === "") { setStatus("역할을 선택하세요(기본값은 없음).", true); return; }
    if (sel.value !== "speaker") return apply();
    modal("speaker 로 지정", el("div", {text: r.ip + " 를 speaker 로 지정하면 이 기기에 원격 디버그(adb)가 켜집니다. 월패드일 수 있는 기기라면 취소하세요."}),
      [{text: "취소"}, {text: "speaker 로 지정하고 adb 켜기", cls: "danger", run: apply}]);
  };
  return el("span", {}, sel, dev, btn);
}
function labelCell(r) {
  const box = el("div", {}, el("a", {href: "#", text: r.label, title: (r.tip ? r.tip + " — " : "") + "이 기기만 보기", onclick: e => { e.preventDefault(); pickDevice(r.key); }}));
  if (r.source) box.appendChild(el("small", {class: "muted", text: "  [" + (SOURCE_NAMES[r.source] || r.source) + "]"}));
  if (r.ip && (r.source === "none" || r.source === "manual")) box.appendChild(roleControl(r));
  return box;
}
const num = v => v === null || v === undefined ? null : Number(v);
const OV_COLS = [
  ["기기", r => r.label, r => labelCell(r)], ["상태", r => r.state || "", r => r.state || "-"],
  ["CPU %", r => num(r.cpu_total), r => f(r.cpu_total), 1], ["앱 CPU", r => num(r.cpu_app), r => f(r.cpu_app), 1],
  ["PSS MB", r => num(r.pss_kb), r => r.pss_kb ? f(r.pss_kb / 1024, 0) : "-", 1],
  ["net 송/수 kbps", r => num(r.net_tx_kbps), r => f(r.net_tx_kbps, 0) + "/" + f(r.net_rx_kbps, 0), 1],
  ["fps", r => num(r.fps), r => f(r.fps), 1], ["업링크 kbps", r => num(r.wire_kbps), r => f(r.wire_kbps), 1],
  ["gap p99 ms", r => num(r.gap_p99_ms), r => f(r.gap_p99_ms, 0), 1], ["seq 손실", r => num(r.seq_lost), r => r.seq_lost === undefined ? "-" : r.seq_lost, 1],
  ["rms dBFS", r => num(r.rms_dbfs), r => f(r.rms_dbfs), 1],
  ["마지막 TTS", r => r.tts ? r.tts.t : null, r => r.tts ? f(r.tts.wire_bytes / 1024, 0) + " KB / " + f(r.tts.duration_ms, 0) + " ms" : "-"],
  ["디버그 소스", r => r.health ? r.health.state : "", r => r.health ? (r.health.auth_failed ? "__AUTH_FAILED__" : r.health.state + (r.health.retries ? " (재시도 " + r.health.retries + ")" : "")) : (r.debug ? "-" : "디버그 꺼짐")],
];
function renderOverview(rows) {
  LAST_OV = rows; const sel = $("device").value;
  const sorted = [...rows]; if (OV_SORT.i >= 0) { const get = OV_COLS[OV_SORT.i][1];
    sorted.sort((a, b) => { const x = get(a), y = get(b); if (x === null || x === "") return 1; if (y === null || y === "") return -1;
      return (x < y ? -1 : x > y ? 1 : 0) * OV_SORT.dir; }); }
  const head = $("ov-head"); head.textContent = "";
  OV_COLS.forEach((c, i) => head.appendChild(el("th", {class: "sort" + (c[3] ? " num" : ""), title: "정렬", text: c[0] + (OV_SORT.i === i ? (OV_SORT.dir > 0 ? " ▲" : " ▼") : ""),
    onclick: () => { OV_SORT = {i, dir: OV_SORT.i === i ? -OV_SORT.dir : 1}; renderOverview(LAST_OV); }})));
  const body = $("t-overview"); body.textContent = "";
  sorted.forEach(r => { const tr = body.insertRow(); if (r.key === sel) tr.className = "sel";
    OV_COLS.forEach(c => { const td = tr.insertCell(); if (c[3]) td.className = "num"; const v = c[2](r); if (v instanceof Node) td.appendChild(v); else td.textContent = v; }); });
}

function bars(st) {
  const cv = $("bars"), g = cv.getContext("2d"); g.clearRect(0, 0, cv.width, cv.height);
  const names = Object.keys(st.states || {}); if (!names.length) return;
  const mx = Math.max(1, ...names.map(n => st.states[n].cpu_total.p95 || 0)), bw = 26, gap = (cv.width - 40) / names.length;
  g.font = "11px system-ui"; const txt = css("--text");
  names.forEach((n, i) => { const c = st.states[n].cpu_total, x = 40 + i * gap;
    [[c.p50, PALETTE[2]], [c.p95, PALETTE[1]]].forEach(([v, col], b) => { if (v === null || v === undefined) return;
      const h = v / mx * (cv.height - 36); g.fillStyle = col; g.fillRect(x + b * (bw + 2), cv.height - 18 - h, bw, h);
      g.fillStyle = txt; g.fillText(f(v, 0), x + b * (bw + 2), cv.height - 20 - h); });
    g.fillStyle = txt; g.fillText(n, x, cv.height - 4); });
  g.fillText("CPU% p50(파랑)/p95(노랑)", 4, 12);
}
function stateRows(st) {
  return Object.entries(st.states || {}).map(([n, s]) => { const d = (st.delta_vs_idle || {})[n] || {};
    return [n, s.seconds, f(s.cpu_total.p50), f(s.cpu_total.p95), f(s.cpu_total.max), f(s.cpu_app.p50),
      ["audio", "ws", "media", "other"].map(k => f(s.threads_p50["thr_" + k], 0)).join("/"), f(s.pss_kb.p50, 0) + "/" + f(s.pss_kb.max, 0),
      f(s.net_tx_kbps_p50, 0) + "/" + f(s.net_rx_kbps_p50, 0), f(s.uplink_fps_p50), f(s.gap_max_ms_p99, 0), s.seq_lost, f(s.rms_dbfs_mean),
      d.cpu_total_p50 === undefined ? "-" : f(d.cpu_total_p50)]; });
}
function renderDetail(st, spec) {
  bars(st); fill($("t-states"), stateRows(st)); const cp = st.concurrent_peak;
  $("peak").textContent = cp ? "동시(TTS+송신) " + cp.seconds + "초, 최대 CPU " + f(cp.cpu_total) + "% 앱 " + f(cp.cpu_app) + "% PSS max " + f(cp.pss_kb_max, 0) + "KB 시각 " + new Date(cp.t * 1000).toLocaleString() : "동시 구간 없음";
  fill($("t-spec"), (spec.rows || []).map(r => [r.name, Array.isArray(r.value) ? r.value.join(" / ") : r.value, r.unit, r.formula, r.assumption]));
}
function renderSnapshot(st) {
  const d = (st.snapshot || {}).device || {}, tap = (st.snapshot || {}).tap || {}, up = tap.uplink || {}, mic = tap.mic || {}, ia = up.interarrival_ms || {}, rms = mic.rms_dbfs || {};
  const net = Object.entries(d.net_kbps || {}).map(([k, v]) => k + " rx " + f(v.rx_kbps) + " / tx " + f(v.tx_kbps) + " kbps");
  fill($("t-dev"), [["CPU 합계 %", f(d.cpu_total_pct)], ["앱 CPU (top 합)", f(d.app_cpu_top_pct)], ["메모리 사용 %", f(d.mem_used_pct)],
    ["앱 PSS KB", (d.app || {}).pss_kb], ["freq kHz", (d.freq_khz || []).join(" ")], ["온도 최대 C", f(d.temp_c_max)], ["네트워크", net.join(" | ")]]);
  fill($("t-thr"), (d.top_threads || []).map(t => [t.tid, t.name, f(t.cpu), t.res_kb]));
  fill($("t-tap"), [["fps", f(up.frames_per_s)], ["kbps(wire)", f(up.wire_kbps)], ["gap p99 ms", f(ia.p99)], ["seq 손실", up.lost_frames], ["rms p50", f(rms.p50)]]);
}
function renderHealth(s) {
  fill($("t-health"), (s.sources || []).map(h => [h.name, h.state === "지연" ? "지연 " + f(h.stale_s, 0) + "초" : h.state, h.last_ok ? clock(h.last_ok) : "-", h.retries, h.restarts ? h.restarts + "회 " + h.note : "-", h.last_error || "-"]));
  const d = s.disk || {}; $("disk").textContent = "원본 " + f(d.used_mb, 0) + " / " + f(d.cap_mb, 0) + " MB" + (d.warning ? "  경고: " + d.warning : "");
  $("disk").style.color = d.warning ? css("--bad") : "";
}
async function loadSaves() {
  const list = await j("/api/saves?" + site()), box = $("saves"), sel = $("saved"), keep = sel.value; box.textContent = ""; sel.textContent = "";
  list.forEach(x => {
    const span = x.from ? new Date(x.from * 1000).toLocaleString() + " ~ " + new Date(x.to * 1000).toLocaleTimeString() : "";
    const link = x.file ? el("a", {href: "/saves/" + encodeURIComponent(x.file), download: x.file, text: x.name}) : el("span", {text: x.name});
    const info = x.autosave ? "  자동 체크포인트 (원본은 out/ 에 있음)" + (x.raw_bytes != null ? " · 원본 " + humanBytes(x.raw_bytes) : "") : "  " + x.size_kb + " KB" + (x.file ? "" : " (zip 없음)");
    const li = el("li", {}, link, el("span", {class: "muted", text: "  " + span + info}));
    if (!x.file && !x.autosave) { const b = el("button", {text: "zip 만들기"}); b.onclick = async () => { const r = await j("/api/saves/zip?" + site() + "&name=" + encodeURIComponent(x.name), {method: "POST", headers: H}); if (r.error) setStatus(r.error, true); else loadRecording(); }; li.appendChild(b); }
    box.appendChild(li);
    if (x.from && !x.autosave) { const o = el("option", {value: x.file || x.name, text: (x.label || x.name) + "  " + span}); o.dataset.from = x.from; o.dataset.to = x.to; sel.appendChild(o); } });
  if (!list.length) box.appendChild(el("li", {class: "muted", text: "저장된 세션 없음"}));
  if (keep) sel.value = keep;
}
"""
