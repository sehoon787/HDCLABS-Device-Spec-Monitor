"""UI 스크립트 — 오른쪽 "필수 스펙(실시간)" 사이드바와 녹화 막대·저장 모달.

담당: /api/spec_tiers 표(최소/중간/최대, 근거 배지, 산식·입력 툴팁, 갱신 시각), `● REC hh:mm:ss · 크기` 표시,
  수집 시작/중지/저장 버튼과 모달(window.confirm 미사용). 중지하면 열린 세션을 저장할지 묻는다.
담당하지 않음: 값 계산(서버 report/spec_tiers.py), 그래프(charts_js), 폴링 순서(app_js).
"""
from __future__ import annotations

JS = r"""
let REC = {active: false}, REC_AT = 0, COLLECTING = false;
function fmtVal(v) {
  if (v === null || v === undefined) return "-";
  if (Array.isArray(v)) return v.join(", ");
  return typeof v === "number" ? v.toLocaleString(undefined, {maximumFractionDigits: 2}) : String(v);
}
function tipOf(c) {
  const inp = Object.entries(c.inputs || {}).map(([k, v]) => "  " + k + " = " + JSON.stringify(v)).join("\n");
  return "근거: " + c.basis + "\n산식: " + c.formula + (inp ? "\n입력:\n" + inp : "");
}
function tierCell(c) {
  if (c.basis === "해당 없음") return el("td", {class: "na", text: "-"});
  return el("td", {title: tipOf(c)}, el("span", {text: fmtVal(c.value)}), el("span", {class: "badge " + (BASIS_CLASS[c.basis] || ""), text: c.basis}));
}
function renderTiers(t) {
  const box = $("tiers"); box.textContent = "";
  (t.groups || []).forEach((g, gi) => {
    const rows = g.rows.map(r => el("tr", {title: r.note || ""}, el("td", {}, r.name, r.unit ? el("span", {class: "u", text: " " + r.unit}) : null),
      ["min", "mid", "max"].map(k => tierCell(r.cells[k]))));
    box.appendChild(el("details", {class: "panel", "data-group": g.name, ...(gi < 4 ? {open: ""} : {})}, el("summary", {text: g.name}),
      el("div", {class: "body"}, el("table", {class: "tier"}, el("thead", {}, el("tr", {}, ["항목", "최소", "중간", "최대"].map(h => el("th", {text: h})))), el("tbody", {}, rows)))));
  });
  $("tiers-at").textContent = "갱신 " + new Date().toLocaleTimeString() + " · " + (t.devices || []).length + "대" + (t.device === "all" ? "(지표별 최악 기기)" : "");
}
async function loadTiers(a, b) {
  renderTiers(await j("/api/spec_tiers?" + site() + "&device=" + encodeURIComponent(devKey()) + "&from=" + a + "&to=" + b));
}

function setRecording(r) {
  const was = REC && REC.save && REC.save.state === "running", now = r && r.save;
  REC = r || {active: false}; REC_AT = Date.now(); renderRec();
  if (was && now && now.state !== "running") { if (now.error) setStatus("저장 실패: " + now.error, true); loadSaves(); }
}
function renderRec() {
  const e = $("rec"), sv = REC.save && REC.save.state === "running" ? REC.save : null;
  const saving = sv ? " · " + (sv.kind === "zip" ? "zip 만드는 중 " : "저장 중 ") + sv.pct + " %" : "";
  if (!REC.active) { e.className = ""; e.textContent = "○ REC 대기" + saving; e.title = ""; return; }
  const elapsed = REC.elapsed_s + (Date.now() - REC_AT) / 1000;
  e.className = COLLECTING ? "on" : "";
  e.textContent = ""; e.appendChild(el("span", {class: "dot", text: COLLECTING ? "●" : "■"}));
  e.appendChild(document.createTextNode((COLLECTING ? "REC " : "세션 대기(수집 중지) ") + hms(elapsed) + " · " + humanBytes(REC.size_bytes || 0) + saving));
  if (REC.resumed) e.appendChild(el("span", {class: "badge", text: "이어받음"}));
  e.title = "세션 " + REC.id + " 시작 " + new Date(REC.started_at * 1000).toLocaleString();
}
async function loadRecording() { setRecording(await j("/api/recording?" + site())); }

async function saveSession(label) {
  const r = await j("/api/recording/save?" + site(), {method: "POST", headers: H, body: JSON.stringify({label})});
  if (r.error) { setStatus(r.error, true); return false; }
  setStatus("저장 시작: " + r.name + " - 새 세션을 시작했습니다(백그라운드 저장).", false); setRecording(r.recording); await loadSaves(); return true;
}
async function saveGraphRange(label) {
  const [a, b] = range(), r = await j("/api/save?" + site(), {method: "POST", headers: H, body: JSON.stringify({from: String(a), to: String(b), label})});
  setStatus(r.error ? r.error : "저장 시작(백그라운드): " + r.name, !!r.error); await loadRecording(); return !r.error;
}
function openSaveModal() {
  const inp = el("input", {type: "text", placeholder: REC.active ? new Date(REC.started_at * 1000).toLocaleString() : "라벨"});
  const mode = el("select", {}, el("option", {value: "session", text: "현재 녹화 세션(시작 ~ 지금)"}), el("option", {value: "graph", text: "현재 그래프 구간"}));
  modal("저장", el("div", {}, el("div", {class: "muted", text: "저장하면 번들을 만들고, 세션 저장이면 곧바로 다음 세션을 시작합니다(수집은 계속)."}),
    el("div", {class: "row"}, mode), el("div", {class: "row"}, el("label", {text: "라벨(비우면 시작 시각) "}), inp)),
    [{text: "취소"}, {text: "저장", cls: "primary", run: () => mode.value === "graph" ? saveGraphRange(inp.value) : saveSession(inp.value)}]);
}
function openStopModal() {
  if (!REC.active) return;
  const inp = el("input", {type: "text", placeholder: new Date(REC.started_at * 1000).toLocaleString()});
  modal("수집을 중지했습니다", el("div", {}, el("div", {text: "열린 세션 " + hms(REC.elapsed_s) + " · " + humanBytes(REC.size_bytes || 0) + " 을 저장할까요?"}),
    el("div", {class: "muted", text: "저장하지 않아도 세션은 남아 다음 수집 시작 때 이어집니다(체크포인트는 자동 저장됨)."}), el("div", {class: "row"}, inp)),
    [{text: "나중에"}, {text: "세션 저장", cls: "primary", run: () => saveSession(inp.value)}]);
}
"""
