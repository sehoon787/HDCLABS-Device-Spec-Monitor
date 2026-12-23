"""UI 스타일시트(그라파나풍 다크/라이트 테마, 외부 폰트·CDN 없음).

담당: 색 변수(다크 기본, 라이트 토글), 상단 바, 패널 격자, 통계 타일, 범례, 오른쪽 사이드바, 모달, 표.
담당하지 않음: 레이아웃 뼈대(page.py), 동작(*_js.py). 캔버스 색은 스크립트가 이 변수를 읽어 쓴다.
"""
from __future__ import annotations

CSS = r"""
:root{--bg:#111217;--panel:#181b1f;--panel2:#1f2329;--border:#2c3235;--text:#ccccdc;--muted:#8e8e9c;--accent:#5794f2;
--grid:#2c3235;--ok:#73bf69;--warn:#ff9830;--bad:#f2495c;--tts:rgba(255,152,48,.18);--input:#0b0c0f;--shadow:rgba(0,0,0,.5)}
:root[data-theme=light]{--bg:#f4f5f5;--panel:#ffffff;--panel2:#f0f1f2;--border:#d8d9da;--text:#24292e;--muted:#6c7280;--accent:#3871dc;
--grid:#e4e6e8;--ok:#1a7f37;--warn:#b86e00;--bad:#d1242f;--tts:rgba(255,152,48,.25);--input:#ffffff;--shadow:rgba(0,0,0,.2)}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:13px/1.4 -apple-system,"Segoe UI",system-ui,sans-serif}
button,select,input{font:inherit;color:var(--text);background:var(--input);border:1px solid var(--border);border-radius:3px;padding:4px 8px}
button{cursor:pointer;background:var(--panel2)} button:hover{border-color:var(--accent)}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff} button.danger{border-color:var(--bad);color:var(--bad)}
button:disabled{opacity:.5;cursor:default}
.top{position:sticky;top:0;z-index:20;display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:8px 12px;background:var(--panel);border-bottom:1px solid var(--border)}
.top h1{font-size:14px;margin:0 8px 0 0;font-weight:600} .top label{color:var(--muted);font-size:12px} .grow{flex:1}
#rec{font-variant-numeric:tabular-nums;font-weight:600;padding:3px 10px;border:1px solid var(--border);border-radius:12px;color:var(--muted)}
#rec.on{color:var(--bad);border-color:var(--bad)} #rec.on .dot{animation:blink 1.2s infinite} #rec .dot{display:inline-block;margin-right:4px}
@keyframes blink{50%{opacity:.25}}
.badge{font-size:11px;padding:0 6px;border-radius:8px;border:1px solid var(--border);color:var(--muted);margin-left:4px;white-space:nowrap}
.badge.b-ok{color:var(--ok);border-color:var(--ok)} .badge.b-est{color:var(--warn);border-color:var(--warn)}
.badge.b-wait{color:var(--muted);border-style:dashed}
#status{margin:8px 12px 0;padding:6px 10px;border-radius:3px;background:var(--panel2);border-left:3px solid var(--accent);white-space:pre-wrap}
#status.err{border-left-color:var(--bad)} #status:empty{display:none}
.layout{display:flex;gap:12px;align-items:flex-start;padding:12px} main{flex:1;min-width:0}
aside{width:380px;flex:none;position:sticky;top:56px;max-height:calc(100vh - 68px);overflow:auto}
.layout.noside aside{display:none}
.panel{background:var(--panel);border:1px solid var(--border);border-radius:4px;margin-bottom:12px;min-width:0}
.panel>h2,.panel>summary{margin:0;padding:6px 10px;font-size:13px;font-weight:600;border-bottom:1px solid var(--border);cursor:default}
.panel>summary{cursor:pointer} .panel .body{padding:8px 10px;overflow-x:auto}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:12px}
.stat{background:var(--panel);border:1px solid var(--border);border-radius:4px;padding:8px 10px;position:relative;overflow:hidden}
.stat .t{color:var(--muted);font-size:12px} .stat .v{font-size:26px;font-weight:600;font-variant-numeric:tabular-nums}
.stat .u{font-size:12px;color:var(--muted);margin-left:3px} .stat canvas{display:block;width:100%;height:34px;margin-top:2px}
.stat.ok .v{color:var(--ok)} .stat.warn .v{color:var(--warn)} .stat.bad .v{color:var(--bad)}
.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(440px,1fr));gap:12px}
.charts .panel{margin:0} .charts canvas{display:block;width:100%;height:150px;cursor:crosshair}
.legend{display:grid;grid-template-columns:1fr repeat(4,56px);gap:1px 6px;padding:2px 10px 8px;font-size:11px;font-variant-numeric:tabular-nums}
.legend .h{color:var(--muted)} .legend .n{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sw{display:inline-block;width:10px;height:3px;margin-right:5px;vertical-align:middle}
.summary{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:12px;margin:12px 12px 4px}
.sum{background:var(--panel);border:1px solid var(--border);border-radius:4px;padding:10px 12px;cursor:pointer;min-width:0}
.sum:hover{border-color:var(--accent)} .sum .n{color:var(--muted);font-size:12px;display:flex;justify-content:space-between;align-items:center}
.sum .v{font-size:30px;font-weight:600;line-height:1.2;font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sum .v.long{font-size:18px;white-space:normal} .sum .v.wait{color:var(--muted);font-size:18px;font-weight:400}
.sum .u{font-size:12px;color:var(--muted);margin-left:4px;font-weight:400} .sum .r{font-size:12px;color:var(--muted)}
.sum .l{font-size:12px;margin-top:2px}
.strip-title{margin:0 12px;display:flex;align-items:center;gap:6px;font-size:13px}
.strip-title .tiny{margin-left:auto;font-size:11px}
.help{width:18px;height:18px;padding:0;border-radius:50%;font-size:11px;line-height:16px;cursor:pointer;color:var(--muted)}
.pop{position:fixed;z-index:55;max-width:320px;background:var(--panel2);color:var(--text);border:1px solid var(--border);box-shadow:0 2px 8px var(--shadow);padding:8px 10px;border-radius:4px;font-size:12px;line-height:1.5}
.pop[hidden]{display:none}
.checklist{margin:12px}
.tools{display:flex;gap:8px;align-items:center;margin-bottom:8px;color:var(--muted)}
table{border-collapse:collapse;width:100%} td,th{padding:3px 8px;text-align:left;border-bottom:1px solid var(--border);font-variant-numeric:tabular-nums;vertical-align:top}
th{color:var(--muted);font-weight:600;white-space:nowrap} th.sort{cursor:pointer} th.sort:hover{color:var(--text)}
td.num,th.num{text-align:right} tr.sel td{background:var(--panel2)} a{color:var(--accent)}
.tier td:not(:first-child){min-width:70px} .tier .g{background:var(--panel2);color:var(--muted);font-weight:600}
.tier td[title]{cursor:help} .tier .u{color:var(--muted);font-size:11px} .na{color:var(--muted)}
#tip{position:fixed;display:none;z-index:50;background:var(--panel2);color:var(--text);border:1px solid var(--border);box-shadow:0 2px 8px var(--shadow);padding:6px 8px;border-radius:3px;font-size:12px;white-space:pre;pointer-events:none}
.modal-bg{position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:60;display:flex;align-items:center;justify-content:center}
.modal{background:var(--panel);border:1px solid var(--border);border-radius:4px;min-width:340px;max-width:520px;padding:14px}
.modal h3{margin:0 0 8px;font-size:15px} .modal .row{margin:8px 0} .modal .btns{display:flex;gap:8px;justify-content:flex-end;margin-top:12px}
.modal input[type=text]{width:100%}
.saves li{margin:3px 0} .muted{color:var(--muted)}
@media (max-width:1500px){.summary{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media (max-width:700px){.summary{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:480px){.summary{grid-template-columns:1fr}}
@media (max-width:1100px){.layout{flex-direction:column}aside{width:100%;position:static;max-height:none}main{width:100%}}
"""
