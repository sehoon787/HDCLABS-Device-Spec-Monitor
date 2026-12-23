"""UI 진입 스크립트 — 사이트/기기 목록, 폴링(새로고침 간격), 버튼·선택 이벤트, 드래그 줌 연결.

담당: 한 번의 새로고침에서 부르는 API 순서(state → overview/overlay → 기기 상세 → 스펙 사이드바 → 저장 목록)와 이벤트 배선.
담당하지 않음: 그리기(charts_js/panels_js/tiers_js). 브라우저를 닫아도 서버의 수집은 계속된다.
"""
from __future__ import annotations

JS = r"""
let TIMER = null, BUSY = false, SINCE = null;
const qs = () => site() + "&device=" + encodeURIComponent(isAll() ? "" : $("device").value);

async function loadSites() {
  const sites = await j("/api/sites"); $("site").textContent = "";
  sites.forEach(s => $("site").appendChild(el("option", {value: s.site, text: s.site + " (" + s.box + ")"})));
  await loadDevices();
}
async function loadDevices() {
  const d = await j("/api/discover?" + site()), keep = $("device").value || ALL;
  $("device").textContent = ""; DEVMAP = {};
  $("device").appendChild(el("option", {value: ALL, text: "전체"}));
  (d.devices || []).forEach(x => { DEVMAP[x.key] = x; $("device").appendChild(el("option", {value: x.key, text: x.label, title: x.tip || ""})); });
  $("device").value = DEVMAP[keep] || keep === ALL ? keep : ALL;
  if (d.error) setStatus(d.error, true);
}
function pickDevice(key) { if (key !== ALL && !DEVMAP[key]) return; $("device").value = key; poll(); }

async function refreshData() {
  const [a, b] = range(), q = site() + "&from=" + a + "&to=" + b, all = isAll(), dev = $("device").value;
  $("perdev").style.display = all ? "none" : "block";
  const d = DEVMAP[dev]; $("dbg").style.display = (!all && d && !d.debug) ? "inline" : "none";
  const [ov, lay] = await Promise.all([j("/api/overview?" + q), j("/api/overlay?" + q)]);
  const everyLayer = lay.devices.map((x, i) => ({key: x.key, label: x.label, color: PALETTE[i % PALETTE.length], t: x.t, cols: x.cols}));
  const layers = all ? everyLayer : everyLayer.filter(l => l.key === dev), rows = all ? ov.rows : ov.rows.filter(r => r.key === dev);
  renderStats(rows, layers.filter(l => l.t.length), all ? ov.summary.online : null); renderOverview(ov.rows);
  renderCharts(layers, all, lay.devices.length ? lay.devices[0].res : 1);
  const jobs = [loadTiers(a, b), loadSummary(a, b)];
  if (!all) jobs.push(Promise.all([j("/api/states?" + qs() + "&from=" + a + "&to=" + b), j("/api/spec?" + qs() + "&from=" + a + "&to=" + b)]).then(([st, sp]) => renderDetail(st, sp)));
  await Promise.all(jobs);
}
async function poll() {
  if (!$("site").value || BUSY) return; BUSY = true;
  try {
    const st = await j("/api/state?" + qs()), s = st.status || {};
    COLLECTING = !!s.running; SINCE = s.since; setRecording(s.recording);
    setStatus((s.message || "") + (s.error ? "\n" + s.error : "") + (s.auth_failed && !(s.error || "").includes("__AUTH_FAILED__") ? "\n__AUTH_FAILED__" : ""), !!s.error || !!s.auth_failed);
    renderHealth(s); if (!isAll()) renderSnapshot(st);
    await refreshData(); await loadSaves();
  } finally { BUSY = false; }
}
function restartTimer() {
  if (TIMER) clearInterval(TIMER); const ms = Number($("refresh").value); store.set("specmon-refresh", String(ms));
  if (ms > 0) TIMER = setInterval(() => { if (isLive()) poll().catch(e => setStatus(String(e), true)); }, ms);
}
window.onZoom = r => { ZOOM = r; syncRangeUi(); poll(); };

$("range").onchange = () => { ZOOM = null; syncRangeUi(); poll(); };
$("from").onchange = $("to").onchange = $("saved").onchange = () => { ZOOM = null; poll(); };
$("unzoom").onclick = () => window.onZoom(null);
$("refresh").onchange = restartTimer;
$("device").onchange = () => poll();
$("site").onchange = async () => { ZOOM = null; await loadDevices(); await poll(); };
$("start").onclick = async () => { await j("/api/start?" + site(), {method: "POST", headers: H}); await loadDevices(); await poll(); };
$("stop").onclick = async () => { await j("/api/stop?" + site(), {method: "POST", headers: H}); await poll(); openStopModal(); };
$("save").onclick = openSaveModal;
$("theme").onclick = () => applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
$("side-toggle").onclick = () => { const l = $("layout"); l.classList.toggle("noside"); store.set("specmon-side", l.classList.contains("noside") ? "0" : "1"); redrawAll(); };
$("dbg").onclick = () => modal("원격 디버그", el("div", {text: "이 기기는 speaker 가 아닙니다. 원격 디버그를 켤까요?"}), [{text: "취소"},
  {text: "켜기", cls: "primary", run: async () => { const r = await j("/api/debug?" + qs(), {method: "POST", headers: H}); setStatus(r.error || r.message, !!r.error); await loadDevices(); await poll(); }}]);

initTheme(); syncRangeUi();
$("refresh").value = store.get("specmon-refresh") !== null ? store.get("specmon-refresh") : String(POLL_MS);
if (store.get("specmon-side") === "0" || (store.get("specmon-side") === null && window.innerWidth < SIDE_AUTO_PX)) $("layout").classList.add("noside");
restartTimer(); setInterval(renderRec, 1000);
loadSites().then(poll).catch(e => setStatus(String(e), true));
"""
