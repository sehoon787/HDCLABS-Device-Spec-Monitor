"""UI 스크립트 — 최상단 필수 스펙 요약 카드 6장.

담당: /api/spec_summary 카드(권장 큰 값, 최소~최대, 핵심 한 줄, 근거 배지), 마우스 올리면 산식·입력(tiers_js 의 tipOf 재사용),
  클릭하면 오른쪽 스펙 패널의 해당 그룹을 펴고 스크롤. 값이 없으면 "데이터 대기"(회색).
도움말 ? 팝오버(Esc·바깥 클릭으로 닫힘).
담당하지 않음: 값 계산(서버 report/spec_summary.py), 상세 표(tiers_js), 폴링 순서(app_js).
"""
from __future__ import annotations

JS = r"""
function gotoGroup(name) {
  $("layout").classList.remove("noside");
  const d = document.querySelector('#tiers details[data-group="' + name + '"]');
  if (d) { d.open = true; d.scrollIntoView({behavior: "smooth", block: "nearest"}); }
}
function sumCard(c) {
  const wait = c.headline === null || c.headline === undefined, long = !wait && c.headline.length > 12;
  const big = el("div", {class: "v" + (wait ? " wait" : long ? " long" : "")}, wait ? "데이터 대기" : c.headline,
    !wait && c.unit ? el("span", {class: "u", text: c.unit}) : null);
  return el("div", {class: "sum", title: tipOf(c), onclick: () => gotoGroup(c.target)},
    el("div", {class: "n"}, el("span", {text: c.name}), el("span", {class: "badge " + (BASIS_CLASS[c.basis] || ""), text: c.basis})),
    big, el("div", {class: "r", text: c.sub}), el("div", {class: "l", text: c.line}));
}
async function loadSummary(a, b) {
  const s = await j("/api/spec_summary?" + site() + "&device=" + encodeURIComponent(devKey()) + "&from=" + a + "&to=" + b);
  const box = $("summary"); box.textContent = "";
  (s.cards || []).forEach(c => box.appendChild(sumCard(c)));
  $("sum-at").textContent = "갱신 " + new Date().toLocaleTimeString();
}
let POP_BTN = null;
function closePop() { $("pop").hidden = true; if (POP_BTN) { POP_BTN.setAttribute("aria-expanded", "false"); POP_BTN.focus(); POP_BTN = null; } }
function togglePop(btn) {
  const pop = $("pop");
  if (POP_BTN === btn) return closePop();
  if (POP_BTN) POP_BTN.setAttribute("aria-expanded", "false");
  POP_BTN = btn; btn.setAttribute("aria-expanded", "true"); pop.hidden = false;
  const r = btn.getBoundingClientRect();
  pop.style.top = (r.bottom + 6) + "px"; pop.style.left = Math.max(8, Math.min(r.left, window.innerWidth - pop.offsetWidth - 8)) + "px";
}
["help-sum", "help-spec"].forEach(id => $(id).addEventListener("click", e => { e.stopPropagation(); togglePop(e.currentTarget); }));
document.addEventListener("click", e => { if (!$("pop").hidden && !$("pop").contains(e.target)) closePop(); });
document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("pop").hidden) closePop(); });
"""
