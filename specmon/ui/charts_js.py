"""UI 시계열 그래프 엔진 — 손으로 쓴 캔버스(외부 라이브러리·CDN 없음).

담당: 패널 정의(전체=기기별 겹쳐 그리기 / 기기=지표별 묶음), 공통 x축, 호버 십자선·툴팁(패널 간 동기), TTS 재생 음영(기기 색),
  끊김 표시, 드래그 줌(x), 범례(최소/최대/평균/마지막), 통계 타일용 스파크라인, 테마 색 반영.
담당하지 않음: 데이터 조회·범위 선택(app_js/core_js). 값은 textContent 로만 넣는다.
선택 이유: 이 화면이 필요한 기능(상태 음영·끊김 띠·동기 십자선)은 uPlot 훅으로도 직접 그려야 하고, 오프라인 현장에서 단일 파일로
  배포되며 검증 가능한 소스를 줄이려고 의존성 없이 유지했다(README 참고).
"""
from __future__ import annotations

JS = r"""
const PANEL_H = 150, PAD = {l: 46, r: 10, t: 8, b: 16};
let PANELS = [], VIEW = [0, 1], RES = 1, HOVER = null, HOVER_PANEL = null, DRAG = null, RAF = 0;

function panelDefs(layers, all) {
  if (all) return [["cpu_total", "CPU 합계", "%"], ["cpu_app", "앱 CPU(top 합)", "%"], ["pss_kb", "PSS", "MB", 1024], ["net_tx_kbps", "송신", "kbps"],
    ["net_rx_kbps", "수신", "kbps"], ["fps", "업링크 fps", "fps"], ["wire_kbps", "업링크 wire", "kbps"], ["gap_max_ms", "업링크 gap max", "ms"],
    ["rms_dbfs", "마이크 rms", "dBFS", 1, -100, 0]]
    .map(([k, title, unit, div, lo, hi]) => ({title, unit, div, lo, hi, s: [[k, title]]}));
  const avg = a => { const v = a.filter(x => x !== null); return v.length ? v.reduce((p, c) => p + c, 0) / v.length : 0; };
  const top3 = Object.keys(THR).map(k => [k, avg(layers[0].cols[k] || [])]).sort((a, b) => b[1] - a[1]).slice(0, 3).map(x => [x[0], THR[x[0]]]);
  return [{title: "CPU", unit: "%", s: [["cpu_total", "합계"], ["cpu_app", "앱(top 합)"]]}, {title: "스레드군 CPU(상위 3)", unit: "%", s: top3},
    {title: "PSS", unit: "MB", div: 1024, s: [["pss_kb", "PSS"]]}, {title: "네트워크", unit: "kbps", s: [["net_rx_kbps", "수신"], ["net_tx_kbps", "송신"]]},
    {title: "업링크 fps", unit: "fps", s: [["fps", "fps"]]}, {title: "업링크 wire", unit: "kbps", s: [["wire_kbps", "wire kbps"]]},
    {title: "업링크 gap max", unit: "ms", s: [["gap_max_ms", "gap"]]}, {title: "마이크 rms", unit: "dBFS", lo: -100, hi: 0, s: [["rms_dbfs", "rms"]]}];
}
function seriesOf(def, layers, all) {
  const val = (l, k) => (l.cols[k] || []).map(v => v === null || v === undefined ? null : v / (def.div || 1));
  if (all) return layers.map(l => ({name: l.label, color: l.color, layer: l, t: l.t, v: val(l, def.s[0][0])}));
  return def.s.map(([k, name], i) => ({name, color: PALETTE[i % PALETTE.length], layer: layers[0], t: layers[0].t, v: val(layers[0], k)}));
}
function niceCeil(x) { const p = Math.pow(10, Math.floor(Math.log10(Math.max(x, 1e-9)))), m = x / p;
  return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * p; }
function stats(v) {
  const a = v.filter(x => x !== null); if (!a.length) return null;
  return {min: Math.min(...a), max: Math.max(...a), mean: a.reduce((p, c) => p + c, 0) / a.length, last: a[a.length - 1]};
}
const fx = v => v === null || v === undefined ? "-" : Math.abs(v) >= 100 ? v.toFixed(0) : Math.abs(v) >= 10 ? v.toFixed(1) : v.toFixed(2);
function nearest(t, ts) { let lo = 0, hi = ts.length - 1;
  while (lo < hi) { const m = (lo + hi) >> 1; if (ts[m] < t) lo = m + 1; else hi = m; } return lo; }

function renderCharts(layers, all, res) {
  const box = $("charts"); box.textContent = ""; PANELS = []; RES = res;
  layers = layers.filter(l => l.t && l.t.length);
  if (!layers.length) { box.appendChild(el("div", {class: "muted", text: "데이터 없음 - 수집을 시작했는지, 구간을 확인하세요."})); return; }
  VIEW = [Math.min(...layers.map(l => l.t[0])), Math.max(...layers.map(l => l.t[l.t.length - 1])) + res];
  panelDefs(layers, all).forEach(def => {
    const p = {def, series: seriesOf(def, layers, all), canvas: el("canvas", {}), all};
    const lg = el("div", {class: "legend"}, ["", "최소", "최대", "평균", "마지막"].map(h => el("span", {class: "h", text: h})));
    p.series.forEach(s => { const st = stats(s.v) || {};
      lg.appendChild(el("span", {class: "n", title: s.name}, el("span", {class: "sw", style: "background:" + s.color}), s.name));
      ["min", "max", "mean", "last"].forEach(k => lg.appendChild(el("span", {text: fx(st[k])}))); });
    box.appendChild(el("div", {class: "panel"}, el("h2", {text: def.title + (def.unit ? " (" + def.unit + ")" : "")}), p.canvas, lg));
    bindPanel(p); PANELS.push(p);
  });
  redrawAll();
}
function plotW(c) { return c.clientWidth - PAD.l - PAD.r; }
function tAt(c, x) { return VIEW[0] + (x - PAD.l) / plotW(c) * (VIEW[1] - VIEW[0]); }
function bindPanel(p) {
  const c = p.canvas, local = e => e.clientX - c.getBoundingClientRect().left;
  c.onmousemove = e => { const x = local(e), t = tAt(c, x);
    HOVER = t >= VIEW[0] && t <= VIEW[1] ? t : null; HOVER_PANEL = p; if (DRAG) DRAG.t1 = t; showTip(p, e); schedule(); };
  c.onmouseleave = () => { HOVER = null; $("tip").style.display = "none"; schedule(); };
  c.onmousedown = e => { const t = tAt(c, local(e)); DRAG = {t0: t, t1: t, w: c.clientWidth}; e.preventDefault(); };
  c.ondblclick = () => { if (window.onZoom) window.onZoom(null); };
}
window.addEventListener("mouseup", () => {
  if (!DRAG) return; const d = DRAG; DRAG = null; schedule();
  const a = Math.min(d.t0, d.t1), b = Math.max(d.t0, d.t1);
  if ((b - a) / (VIEW[1] - VIEW[0]) * d.w > 8 && window.onZoom) window.onZoom([a, b]);
});
function schedule() { if (!RAF) RAF = requestAnimationFrame(() => { RAF = 0; redrawAll(); }); }
function redrawAll() { PANELS.forEach(drawPanel); }

function showTip(p, e) {
  const tip = $("tip"); if (HOVER === null) { tip.style.display = "none"; return; }
  const lines = [new Date(HOVER * 1000).toLocaleTimeString()];
  p.series.forEach(s => { const k = nearest(HOVER, s.t), v = s.v[k];
    lines.push("■ " + s.name + ": " + fx(v) + (p.def.unit ? " " + p.def.unit : "") + (p.all ? "  " + s.layer.cols.state[k] : "")); });
  if (!p.all) lines.push("상태: " + p.series[0].layer.cols.state[nearest(HOVER, p.series[0].t)]);
  tip.textContent = lines.join("\n"); tip.style.display = "block";
  tip.style.left = Math.min(e.clientX + 14, window.innerWidth - 220) + "px"; tip.style.top = (e.clientY + 10) + "px";
}
function shade(g, p, X, h) {
  const layers = [...new Set(p.series.map(s => s.layer))];
  layers.forEach((L, li) => { L.t.forEach((tt, k) => {
    const st = L.cols.state[k], w = Math.max(1, X(tt + RES) - X(tt));
    if (TTS_STATES[st]) { g.fillStyle = p.all ? L.color + "30" : css("--tts"); g.fillRect(X(tt), PAD.t, w, h - PAD.t - PAD.b); }
    if (st === "disconnected") {
      if (p.all) { g.fillStyle = L.color; g.fillRect(X(tt), PAD.t + li * 3, w, 2); }
      else { g.fillStyle = "rgba(128,128,128,.25)"; g.fillRect(X(tt), PAD.t, w, h - PAD.t - PAD.b); g.fillStyle = css("--bad"); g.fillRect(X(tt), PAD.t, w, 3); } }
    if (!p.all && L.cols.wake && L.cols.wake[k]) { g.fillStyle = "#b877d9"; g.fillRect(X(tt), h - PAD.b - 6, 2, 6); } }); });
}
function drawPanel(p) {
  const c = p.canvas, dpr = window.devicePixelRatio || 1, w = c.clientWidth, h = PANEL_H;
  if (!w) return;
  if (c.width !== Math.round(w * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
  const g = c.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
  const X = t => PAD.l + (t - VIEW[0]) / (VIEW[1] - VIEW[0]) * (w - PAD.l - PAD.r);
  const flat = [].concat(...p.series.map(s => s.v)).filter(v => v !== null);
  const lo = p.def.lo !== undefined ? p.def.lo : 0, hi = p.def.hi !== undefined ? p.def.hi : niceCeil(Math.max(1, ...flat) * 1.1);
  const Y = v => h - PAD.b - (v - lo) / (hi - lo) * (h - PAD.t - PAD.b);
  g.font = "11px -apple-system, system-ui, sans-serif"; g.lineWidth = 1;
  [0, .25, .5, .75, 1].forEach(q => { const v = lo + q * (hi - lo); g.strokeStyle = css("--grid"); g.beginPath();
    g.moveTo(PAD.l, Y(v) + .5); g.lineTo(w - PAD.r, Y(v) + .5); g.stroke(); g.fillStyle = css("--muted"); g.textAlign = "right"; g.fillText(fx(v), PAD.l - 5, Y(v) + 4); });
  g.textAlign = "center"; [0, .5, 1].forEach(q => { const t = VIEW[0] + q * (VIEW[1] - VIEW[0]);
    g.textAlign = q === 0 ? "left" : q === 1 ? "right" : "center"; g.fillText(clock(t), X(t), h - 3); });
  shade(g, p, X, h);
  p.series.forEach(s => { g.strokeStyle = s.color; g.lineWidth = 1.5; g.beginPath(); let pen = false, first = null, last = null;
    s.v.forEach((v, n) => { if (v === null) { pen = false; return; } const x = X(s.t[n] + RES / 2);
      if (pen) g.lineTo(x, Y(v)); else { g.moveTo(x, Y(v)); pen = true; } if (first === null) first = x; last = x; });
    g.stroke();
    if (p.series.length === 1 && first !== null) { g.lineTo(last, Y(lo)); g.lineTo(first, Y(lo)); g.closePath(); g.globalAlpha = .08; g.fillStyle = s.color; g.fill(); g.globalAlpha = 1; } });
  if (DRAG) { g.fillStyle = "rgba(87,148,242,.2)"; const a = X(Math.min(DRAG.t0, DRAG.t1)), b = X(Math.max(DRAG.t0, DRAG.t1)); g.fillRect(a, PAD.t, b - a, h - PAD.t - PAD.b); }
  if (HOVER !== null) { g.strokeStyle = css("--text"); g.globalAlpha = .6; g.beginPath(); g.moveTo(X(HOVER) + .5, PAD.t); g.lineTo(X(HOVER) + .5, h - PAD.b); g.stroke(); g.globalAlpha = 1;
    p.series.forEach(s => { const k = nearest(HOVER, s.t), v = s.v[k]; if (v === null || v === undefined) return;
      g.fillStyle = s.color; g.beginPath(); g.arc(X(s.t[k] + RES / 2), Y(v), 3, 0, 6.3); g.fill(); }); }
}
function spark(canvas, values, color) {
  const dpr = window.devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight; if (!w) return;
  canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
  const g = canvas.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
  const a = values.filter(v => v !== null); if (a.length < 2) return;
  const lo = Math.min(0, ...a), hi = Math.max(1e-9, ...a), X = i => i / (values.length - 1) * (w - 2) + 1, Y = v => h - 2 - (v - lo) / (hi - lo || 1) * (h - 4);
  g.strokeStyle = color; g.lineWidth = 1.3; g.beginPath(); let pen = false;
  values.forEach((v, i) => { if (v === null) { pen = false; return; } if (pen) g.lineTo(X(i), Y(v)); else { g.moveTo(X(i), Y(v)); pen = true; } });
  g.stroke(); g.lineTo(w - 1, h); g.lineTo(1, h); g.globalAlpha = .12; g.fillStyle = color; g.fill(); g.globalAlpha = 1;
}
window.addEventListener("resize", () => redrawAll());
"""
