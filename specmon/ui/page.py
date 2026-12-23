"""UI 단일 HTML 페이지(외부 CDN 없음, 인라인 JS/CSS) — 그라파나풍 레이아웃 뼈대.

담당: 최상단 요약 카드 자리(#summary), 상단 바(사이트·기기·시간 범위·새로고침·REC·수집 버튼·테마), 통계 타일, 시계열 패널 격자, 전체 기기 표, 기기 상세, 저장 세션 목록,
  소스 건강(접힘), 맨 아래 접힌 시험 체크리스트(report/hw_checklist.py), 오른쪽 필수 스펙 사이드바. 스크립트 조각(core/charts/panels/tiers/summary/app_js)을 순서대로 이어 붙인다.
담당하지 않음: 스크립트·스타일 본문(*_js.py, style_css.py), 데이터·JSON 엔드포인트(server.py).
"""
from __future__ import annotations

import html

from specmon import constants as C
from specmon.report import hw_checklist
from specmon.ui import app_js, charts_js, core_js, panels_js, summary_js, tiers_js
from specmon.ui.style_css import CSS

HTML = """<!doctype html>
<html lang="ko" data-theme="dark"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>specmon</title><style>__CSS__</style></head><body>
<header class="top">
<h1>specmon</h1>
<label>사이트</label><select id="site"></select>
<label>기기</label><select id="device"></select>
<label>구간</label><select id="range"><option value="300">최근 5분</option><option value="900">최근 15분</option><option value="3600">최근 1시간</option>
<option value="21600">최근 6시간</option><option value="86400">최근 24시간</option><option value="saved">저장 구간</option><option value="custom">직접 지정</option></select>
<select id="saved" style="display:none"></select>
<span id="custom" style="display:none"><input type="datetime-local" id="from"> ~ <input type="datetime-local" id="to"></span>
<button id="unzoom" style="display:none" title="드래그로 확대한 구간 해제(더블클릭도 가능)">줌 해제</button>
<label>새로고침</label><select id="refresh"><option value="0">끔</option><option value="5000">5초</option><option value="10000">10초</option><option value="30000">30초</option></select>
<span class="grow"></span>
<span id="rec">○ REC 대기</span>
<button id="start" class="primary">수집 시작</button><button id="stop">수집 중지</button><button id="save">저장</button>
<button id="dbg" style="display:none">원격 디버그 켜기(speaker 아님)</button>
<button id="theme">라이트</button><button id="side-toggle" title="필수 스펙 사이드바 접기/펴기">스펙 패널</button>
</header>
<div id="status"></div>
<div class="strip-title"><b>핵심 스펙 (권장 = 중간)</b><button class="help" id="help-sum" aria-label="설명" aria-haspopup="true" aria-expanded="false">?</button><span class="muted tiny" id="sum-at"></span></div>
<section id="summary" class="summary"></section>
<div class="layout" id="layout">
<main>
<div class="stats" id="stats"></div>
<div class="charts" id="charts"></div>
<div class="panel" style="margin-top:12px"><h2>전체 기기 개요 <span class="muted">(머리글 클릭으로 정렬, 기기 이름 클릭으로 그 기기만 보기)</span></h2>
<div class="body"><table><thead><tr id="ov-head"></tr></thead><tbody id="t-overview"></tbody></table></div></div>
<div id="perdev" style="display:none">
<div class="panel"><h2>상태별 부하 (초 단위, 기기 선택 기준)</h2><div class="body"><canvas id="bars" width="420" height="190"></canvas><div id="peak" style="margin:6px 0;font-weight:600"></div>
<table><thead><tr><th>상태</th><th>초</th><th>CPU p50</th><th>p95</th><th>max</th><th>앱 p50</th><th>스레드 audio/ws/media/other</th>
<th>PSS p50/max KB</th><th>net 송/수 kbps</th><th>fps</th><th>gap p99 ms</th><th>seq 손실</th><th>rms dBFS</th><th>CPU p50 - idle</th></tr></thead>
<tbody id="t-states"></tbody></table></div></div>
<div class="panel"><h2>실시간 스펙 근거 (산식 병기 - CPU/RAM 은 T527 실측)</h2><div class="body">
<table><thead><tr><th>항목</th><th>값</th><th>단위</th><th>산식</th><th>가정</th></tr></thead><tbody id="t-spec"></tbody></table></div></div>
<div class="charts">
<div class="panel"><h2>단말 최신 값</h2><div class="body"><table id="t-dev"></table></div></div>
<div class="panel"><h2>스레드 상위 10 (top %CPU, 코어 1개 = 100)</h2><div class="body"><table id="t-thr"></table></div></div>
<div class="panel"><h2>탭 업링크 (최근 구간)</h2><div class="body"><table id="t-tap"></table></div></div>
</div></div>
<div class="panel" id="savecard"><h2>저장된 세션</h2><div class="body"><ul class="saves" id="saves" style="margin:0;padding-left:18px"></ul></div></div>
<details class="panel"><summary>소스 상태 <span id="disk" class="muted"></span></summary><div class="body">
<table><thead><tr><th>소스</th><th>상태</th><th>마지막 성공</th><th>재시도</th><th>재시작</th><th>마지막 오류</th></tr></thead><tbody id="t-health"></tbody></table></div></details>
</main>
<aside><div class="panel"><h2>상세 스펙 <button class="help" id="help-spec" aria-label="설명" aria-haspopup="true" aria-expanded="false">?</button></h2></div>
<div id="tiers"></div></aside>
</div>
__CHECKLIST__
<div id="tip"></div>
<div id="pop" class="pop" role="dialog" hidden>최소 = p50 · 중간(권장) = p99 x __MID__ · 최대 = max x __MAX__ + 앞으로의 조건(wss, TTS 길이 상한). 현 T527 실측에서 역산한 MCU 요구입니다. 셀 위에 마우스를 올리면 산식과 입력이 보입니다.<br><span id="tiers-at"></span></div>
<script>__JS__</script></body></html>
"""
CHECKLIST = ('<details class="panel checklist" id="hw-checklist"><summary>%s</summary><div class="body">'
             '<table><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div></details>'
             % (html.escape(hw_checklist.TITLE), "".join("<th>%s</th>" % html.escape(h) for h in hw_checklist.HEADERS),
                "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % html.escape(c) for c in row) for row in hw_checklist.ROWS)))
SCRIPT = "\n".join(m.JS for m in (core_js, charts_js, panels_js, tiers_js, summary_js, app_js))
PAGE = (HTML.replace("__CHECKLIST__", CHECKLIST).replace("__CSS__", CSS).replace("__MID__", str(C.TIER_MID_MARGIN)).replace("__MAX__", str(C.TIER_MAX_MARGIN))
        .replace("__JS__", SCRIPT).replace("__AUTH_FAILED__", C.AUTH_FAILED_MESSAGE)
        .replace("__POLL_MS__", str(C.UI_POLL_MS)).replace("__GAP_WARN__", str(C.GAP_THRESHOLDS_MS[0]))
        .replace("__GAP_BAD__", str(C.GAP_THRESHOLDS_MS[1])).replace("__SIDE_AUTO_PX__", str(C.SIDE_AUTO_PX)))
