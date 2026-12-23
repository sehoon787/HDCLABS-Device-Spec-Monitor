"""UI 공통 스크립트 — 헬퍼, 테마, 범위 선택, 알림 줄, 모달.

담당: DOM 생성 헬퍼(textContent 만 사용 — XSS 방지), 다크/라이트 테마 저장, 시간 범위(5분~24시간·저장 구간·직접·드래그 줌) 해석, 모달.
담당하지 않음: 그래프(charts_js), 패널(panels_js), 스펙 사이드바·녹화(tiers_js), 폴링(app_js). page.py 가 순서대로 이어 붙인다.
"""
from __future__ import annotations

JS = r"""
const POLL_MS = __POLL_MS__, GAP_WARN = __GAP_WARN__, GAP_BAD = __GAP_BAD__, SIDE_AUTO_PX = __SIDE_AUTO_PX__;
const $ = id => document.getElementById(id);
const H = {"X-Specmon": "1", "Content-Type": "application/json"};
const ALL = "__all__", STALE_S = 120;
const PALETTE = ["#73bf69", "#f2cc0c", "#8ab8ff", "#ff9830", "#f2495c", "#b877d9", "#5794f2", "#96d98d"];
const TTS_STATES = {tts_rx: 1, tts_playing: 1};
const THR = {thr_audio: "오디오", thr_ws: "WS", thr_media: "MediaPlayer", thr_other: "기타"};
const BASIS_CLASS = {"실측": "b-ok", "추정": "b-est", "데이터 대기": "b-wait"};
// 통계 타일 색 기준은 화면 표시용이다(판정·게이트가 아님).
const STAT_THRESHOLDS = {uplink: [600, 1200], cpu: [60, 85], pss: [512, 1024]};
const store = {get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } }};
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  Object.entries(attrs || {}).forEach(([k, v]) => {
    if (k === "class") e.className = v; else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e[k] = v; else e.setAttribute(k, v); });
  kids.flat().forEach(c => { if (c !== null && c !== undefined) e.appendChild(c instanceof Node ? c : document.createTextNode(String(c))); });
  return e;
}
function fill(tbl, rows) {
  tbl.textContent = "";
  rows.forEach(r => { const tr = tbl.insertRow();
    r.forEach(c => { const td = tr.insertCell();
      if (c instanceof Node) td.appendChild(c); else td.textContent = (c === null || c === undefined) ? "-" : c; }); });
}
async function j(url, opt) { const r = await fetch(url, opt); return r.json(); }
function setStatus(msg, err) { $("status").textContent = msg || ""; $("status").className = err ? "err" : ""; }
const f = (v, n) => (v === null || v === undefined || Number.isNaN(Number(v))) ? "-" : Number(v).toFixed(n === undefined ? 1 : n);
const clock = t => new Date(t * 1000).toLocaleTimeString();
const hms = s => { s = Math.max(0, Math.floor(s)); const p = n => String(n).padStart(2, "0");
  return p(Math.floor(s / 3600)) + ":" + p(Math.floor(s / 60) % 60) + ":" + p(s % 60); };
const humanBytes = b => b < 1024 ? b + " B" : b < 1048576 ? (b / 1024).toFixed(1) + " KB" : (b / 1048576).toFixed(1) + " MB";
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const isAll = () => $("device").value === ALL || !$("device").value;
const site = () => "site=" + encodeURIComponent($("site").value);
const devKey = () => isAll() ? "all" : $("device").value;

function applyTheme(t) {
  document.documentElement.dataset.theme = t; store.set("specmon-theme", t);
  $("theme").textContent = t === "dark" ? "라이트" : "다크"; if (window.redrawAll) redrawAll();
}
function initTheme() { applyTheme(store.get("specmon-theme") === "light" ? "light" : "dark"); }

let ZOOM = null;  // [t0, t1] set by drag-to-zoom
function range() {
  if (ZOOM) return ZOOM;
  const now = Date.now() / 1000, v = $("range").value;
  if (v === "custom") return [new Date($("from").value).getTime() / 1000, new Date($("to").value).getTime() / 1000];
  if (v === "saved") { const o = $("saved").selectedOptions[0]; return o && o.dataset.from ? [Number(o.dataset.from), Number(o.dataset.to)] : [now - 300, now]; }
  return [now - Number(v), now];
}
const isLive = () => !ZOOM && /^\d+$/.test($("range").value);
function syncRangeUi() {
  $("custom").style.display = $("range").value === "custom" ? "inline" : "none";
  $("saved").style.display = $("range").value === "saved" ? "inline" : "none";
  $("unzoom").style.display = ZOOM ? "inline" : "none";
}

function modal(title, body, buttons) {
  const close = () => bg.remove();
  const bg = el("div", {class: "modal-bg"}, el("div", {class: "modal"}, el("h3", {text: title}), body,
    el("div", {class: "btns"}, buttons.map(b => el("button", {class: b.cls || "", text: b.text,
      onclick: async () => { if (b.run && (await b.run()) === false) return; close(); }})))));
  bg.onclick = e => { if (e.target === bg) close(); };
  document.body.appendChild(bg); const inp = bg.querySelector("input"); if (inp) inp.focus();
  return close;
}
"""
