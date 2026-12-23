# specmon 구조

사용법은 [README.md](../README.md).

## 1. 데이터 흐름

```
 단말 ──ws:8765──▶ [박스 / aibox-orchestrator]
                       │ 같은 네트워크 네임스페이스에서 AF_PACKET 수신(수동)
                       ▼
  ① tap (박스, docker run -i, stdin 스크립트) ──ssh 스트림──┐
  ② ORC 로그  ssh docker logs -f (IPv4 마스킹)  ───────────┤
  ③ ops 폴  GET /v1/ops/devices 1 s  ──────────────────────┼─▶ device/pipeline ─▶ store: series.sqlite + <소스>-<HH>.jsonl
  ④ ORC 기기 DB  read-only(mode=ro) 60 s  ─────────────────┤        │ (정체성 병합·상태 판정·시계열)
  ⑤ adb  ssh -L 터널 → 원격 디버그(speaker 만) 5 s ────────┘        ▼
                                                    serve/queries ─▶ ui/server(JSON) ─▶ 브라우저 UI
                                                    serve/recording·save·checkpoint ─▶ saves/
```

수집은 `SiteCollector`(device/collector.py)가 사이트 하나의 소스 러너(자동 재연결, 지수 백오프 2 s → 120 s)를 돌린다. 소스별 건강은 UI "소스 상태"에 나온다.
오프라인 경로도 같은 분석을 쓴다: `parse-logs`(ORC 로그 → JSONL) → `analyze`(탭+ORC+기기 JSONL → analysis.json) → `report`(report.json/md, 산식·가정 병기).

## 2. 패키지 지도

| 패키지 | 역할 | 규칙 |
|---|---|---|
| `tap/` | 박스 쪽 수동 탭(`ws_tap`·`wsframes`·`wsdeflate`), 박스 호스트용 `devices_poll` | **표준 라이브러리만**(`tests/test_tap_imports.py`), 같은 폴더에서 실행 |
| `collect/` | ORC 로그 줄 → 이벤트 파서 | 순수 함수 |
| `device/` | ssh/터널/adb·원격 디버그, 소스 러너·워치독, 기기 정체성, 사이트 수집기(`collector`) | 계산은 `analyze/` 에 위임 |
| `store/` | 원본 JSONL 회전, SQLite 시계열, 디스크 상한 | 스키마 불변 |
| `analyze/` | 이벤트 → 상태·시계열·업링크·TTS·압축 통계 | 순수 계산 |
| `report/` | 리포트, 필수 스펙 3단(`spec_tiers`), 요약 카드, 시험 체크리스트 | 새 측정 없음 |
| `serve/` | `serve` 구동·state.json·질의·녹화 세션·저장·체크포인트, `ctl`(scripts/specmon.sh 보조) | 수집·화면 구현 없음 |
| `ui/` | HTTP 서버(127.0.0.1, Host 검사, POST 는 `X-Specmon`)와 인라인 HTML/CSS/JS 조각 | CDN 없음 |
| `config/` | `sites.toml` 로드 | 비밀값 없음 |
| `constants.py` | 모든 튜닝값·가정값·한글 라벨의 단일 출처 | 문구는 한 곳에만(JS 는 `__PLACEHOLDER__` 치환) |

모든 모듈 첫머리에 한국어 docstring "담당 / 담당하지 않음". 파일 800 줄 미만.

## 3. 기기 정체성 (한 물리 기기 = 한 행)

IP 는 박스 ORC 컨테이너 `/proc/net/tcp`(8765 연결 피어)에서 찾고, 기기 id 는 우선순위로 합친다:
① 수동 지정(`identity.json`, 또는 `sites.toml` 의 `[sites.<이름>.devices]`) → ② 탭 `register`(flow peer IP ↔ device_id) → ②-b ORC 기기 DB(register 때 적힌 접속 IP) →
③ ORC 로그 `[hub] registered`/`[ws] closed` 시각과 탭 `flow_open`/`flow_close` 시각(둘 다 박스 시계)이 ±2 s 안에서 **유일하게** 짝지어질 때 →
④ 남은 피어 1 + 남은 ops 기기 1. 학습된 매핑(register·orc_db·tts_burst·상관)은 `identity-learned.json` 에 출처·증거 시각과 저장돼 재시작 후 유지된다
(ip 매핑은 스트리밍 중이거나 마지막 관측 후 24 h `LEARNED_TTL_S` 안일 때만, 순위 register > orc_db > tts_burst > 상관). 이미 열려 있던 연결은 `register` 가 안 보여
재접속 전엔 ③ 이나 수동 지정이 필요하다. 라벨은 `ip  [방 유형]`, 출처는 `[수동|register|ORC DB|로그 상관|ops 추정|미식별]`.

## 4. 상태 판정과 필수 스펙 단계

- 기기별 1 초 상태: `disconnected > tts_rx > tts_playing > muted > stream_idle`(wake/capture 는 표식). 가정 — `tts_rx` 는 play_tts 수신 후 `TTS_RX_WINDOW_S`(2 s) 고정,
  재생은 [전송 시각, + WAV 길이] 를 단말 `playback_done` 으로 앞당겨 닫는다. 상태 머신은 최신 이벤트보다 `STATE_LAG_S` 뒤에서 돈다(소스 간 순서 보정).
- 필수 스펙 3단(`GET /api/spec_tiers`): **최소 = 관측 p50, 중간(권장) = p99 x 1.5, 최대 = max x 2 + 앞으로의 조건**(wss TLS 버퍼, TTS 길이 상한 `max(관측 최대, 15 s)`).
  모든 셀에 `basis`(실측 | 추정 | 데이터 대기)·`formula`·`inputs`. 전체 기기는 지표별 최악 기기 값. 마이크 클리핑·peak 는 수집하지 않아 데이터 대기(동적범위는 rms 대용 추정),
  CPU MHz 환산은 기기 CPU 합계 x Σ코어 cur_freq 라 추정, MCU 등급·Flash·TLS/스택 RAM 은 `constants.py` 가정값(추정). 근거 없는 숫자는 만들지 않는다.
- `/api/spec_summary` 는 위 결과에서 행을 고르거나 합산만 한다(새 계산 없음). CPU 는 **T527 실측**이며 MCU 환산은 개발보드 벤치가 필요하다.

## 5. 녹화 세션·저장·체크포인트

`수집 시작` 이 세션을 열고(`out/<site>/recording.json`), `저장` 이 [세션 시작, 지금] 번들을 백그라운드로 만든 뒤 다음 세션을 곧바로 연다(수집 계속).
`수집 중지`/서버 종료 후에도 세션이 남아 다음 시작에 이어진다(`resumed`). 10 분마다 `saves/<site>-<세션id>-autosave/` 에 **가벼운 체크포인트**(원본 복사 없이 `manifest.json`이
`out/` 를 가리키고 리포트·60 s CSV 만)를 임시 폴더에서 완성한 뒤 교체한다(죽어도 이전 것 유지, 시작 때 잔해 정리). 종료는 시간 예산 `CHECKPOINT_SHUTDOWN_BUDGET_S`(5 s)의 가벼운 체크포인트만.
원본이 `ZIP_MAX_BYTES`(200 MB)를 넘으면 zip 은 목록의 "zip 만들기"로 따로 만든다. 직접 저장: `specmon save --site S --from … --to … --label …`(시각은 사이트 현지 시간 또는 epoch).

## 6. 안전 규칙

- adb 는 병합된 유형이 `speaker` 인 IP 에만 붙는다. 월패드는 절대 안 붙는다. 원격 디버그 이 `result="fail"` 이면 그 기기는 `auth_failed` 로 멈추고 "키체인 값 확인 필요" 를 띄운다.
- 탭은 수동 수신(AF_PACKET)이다. 같은 네트워크 네임스페이스에서 보기만 하며 ORC·박스 설정을 바꾸지 않는다(탭 컨테이너만 `--rm`, NET_RAW, CPU 0.5/메모리 256 MB). 박스 DB 는 읽기 전용(`mode=ro`).
- **ORC 변경 없음**: ORC 코드·컨테이너를 재시작하거나 수정하지 않는다. 탭 컨테이너만 `docker rm -f specmon-tap-live` 로 정리한다.
- 비밀값은 키체인에서만 런타임에 읽는다(`security … -w`). 요청 본문은 ssh stdin 으로만 보내며 파일·argv·로그에 남기지 않고, 응답은 길이와 `result` 만 기록한다.
- 탭은 HTTP 요청줄·쿼리·헤더·`secret` 을 기록하지 않는다. 원시 PCM 은 `--pcm-dir` 를 줄 때만 저장(경고 출력). 로그는 IPv4 마스킹 뒤 저장.
- `out/`·`saves/` 는 gitignore. 탭 이벤트에 사내 피어 IP·TTS 문구·device_id 가 있으니 공유 전에 확인한다.

## 7. WS 압축(permessage-deflate)

실측 트래픽은 RSV1 압축 프레임이다. 탭은 101 응답의 `Sec-WebSocket-Extensions` 한 줄만 읽어(`flow_open.ext`) 방향별 zlib 해제기를 연결 내내 유지해(컨텍스트 유지/비유지 모두) 메시지를 푼다.
`wire_bytes` = 압축된 프레임, `payload_bytes` = 해제 후, `deflate: true`. 연결 중간에 시작한 압축 연결은 사전이 없어 못 풀므로 `kind: "frame", decoded: false` 로 크기·시각만 남기고
(`undecodable_msgs`), 재접속하면 전체 해제로 바뀐다. 이 흐름도 `analyze` 의 `flows[]` 와 시계열의 fps·gap·수신 kbps 에 반영된다.

## 8. 알려진 한계·주의

- **시계**: 탭·ORC 로그는 박스 시계, 기기 샘플·ops 폴은 맥 시계. 어긋나면 상태와 부하의 대응이 그만큼 밀린다(NTP 권장). ORC 로그 시각대는 `log_utc_offset_hours`(기본 9).
- CPU 클럭·RAM 총량은 박스 데이터로 구할 수 없다(단말 측 측정이 따로 필요). 관측은 박스 도착 시각 기준이며 단말 내부 버퍼링은 안 보인다. 스트리밍 지터 버퍼는 후보 설계값이다.
- 마이크 레벨은 FM1388 DSP·다운샘플 이후의 16 kHz 신호다. top %CPU 는 코어 1개 = 100, 스레드군 분류는 이름 정규식(`THREAD_CLASSES`)이라 다르면 `other`.
- mid-stream(압축 해제 불가) 흐름은 seq/rms 가 없어 fps·wire kbps·gap 만 보인다. 처음 본 기기가 register/ORC/ops 신원이 없으면 IP 키로 시작하고, 이후 행만 기기 id 로 옮겨 간다.
- 디스크 상한은 원본 시간별 JSONL 만 지운다(`series.sqlite`·`saves/` 는 그대로, SQLite 보존 정책은 아직 없음). 탭은 IPv4·이더넷/VLAN 만 본다. AF_PACKET 은 Linux 전용이라 맥에서는 테스트만 돈다.
- ORC 의 `[hub] muted` 는 `dev=… dur_ms=…`(패배 기기별)만 쓴다. `/v1/ops/devices` 필드명(`device_id`·`is_muted`·`is_playing_tts`·`last_seen_ago_s`)은 가정이다.
- 박스에서의 장시간 실사용·브라우저 UI·ORC 로그 팔로워는 리드가 실제 박스에서 확인해야 하는 부분이다.
- 차트는 외부 CDN 없이 손으로 쓴 캔버스(`ui/charts_js.py`)를 유지한다. 핵심(상태 음영·끊김 띠·동기 십자선)이 uPlot 이어도 직접 그려야 해 얻는 게 적다.

## 9. 오프라인 분석 절차

```sh
scripts/run_tap_office.sh box-a 600 out/tap.jsonl          # 단발 탭(기본 10분)
scripts/pull_logs.sh box-a 1h out/orc.log                  # ORC 로그(IPv4 마스킹)
.venv/bin/python -m specmon parse-logs --in out/orc.log --out out/orc.jsonl --utc-offset-hours 9
.venv/bin/python -m specmon analyze --tap out/tap.jsonl --orc out/orc.jsonl --out out/analysis.json
.venv/bin/python -m specmon report --analysis out/analysis.json --out-dir out/
```

`--utc-offset-hours` 가 틀리면 로그 조인(TTS 문구 매칭 ±30 s)이 실패한다. 박스 `TZ` 가 UTC 면 0.
