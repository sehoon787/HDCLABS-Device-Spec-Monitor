# 단말 스펙 모니터 (Device Spec Monitor, specmon)

지능형 홈 세대 내 음성 단말(마이크+스피커)이 네트워크·오디오·재생 자원을 **실제로 얼마나 쓰는지** AI 박스 쪽에서 수동으로 관측하고,
그 측정값으로 더 저렴한 MCU 단말에 필요한 스펙(대역폭·버퍼·재생 포맷·CPU/RAM 요구치)을 **역산**하는 도구입니다.

- 개발: 에이치디씨랩스 주식회사 (HDC Labs)
- 과제: 정보통신기획평가원(IITP) 「개인정보보호기반 지능형홈 핵심기술 개발」 (RS-2025-02215122)

## 주요 기능

| 기능 | 내용 |
|---|---|
| 수동 트래픽 탭 | 단말 ↔ 박스 WebSocket(16 kHz int16 업링크, TTS 다운링크)을 같은 네트워크 네임스페이스에서 AF_PACKET 으로 보기만 하며 수집. permessage-deflate 해제 지원 |
| 다중 소스 수집 | 탭, 오케스트레이터 로그, 기기 상태 폴, 기기 DB(읽기 전용), 단말 원격 디버그(adb)를 사이트별로 모아 1 s / 10 s / 60 s 시계열로 저장 |
| 기기 정체성 병합 | 수동 지정 → register → 기기 DB → 로그 시각 상관 순으로 한 물리 기기를 한 행으로 합침 |
| 필수 스펙 산출 | 최소(p50)·권장(p99×1.5)·최대(max×2) 3단 스펙 표. 모든 값에 근거(실측·추정)와 산식을 함께 표기 |
| 로컬 웹 UI | 127.0.0.1 전용 대시보드(외부 CDN 없음). 그래프, 스펙 표, 구간 저장(zip·CSV·리포트) |

구조와 데이터 흐름은 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)를 참고하세요.

## 빠른 시작

```sh
python3.11 -m venv .venv && .venv/bin/pip install numpy pytest ruff   # Python 3.11+
# specmon/config/sites.toml 의 사이트 정의(박스 ssh 별칭·포트)를 환경에 맞게 수정
scripts/specmon.sh start        # 서버 기동
scripts/specmon.sh open         # 브라우저에서 http://127.0.0.1:8780
```

| 명령 | 동작 |
|---|---|
| `specmon.sh start [site…]` / `stop` / `restart` | 백그라운드 기동·종료·재시작 |
| `specmon.sh status` | 실행 여부, 사이트, 녹화 세션, 소스 상태 |
| `python -m specmon -h` | CLI(`parse-logs`·`analyze`·`report`·`save`·`discover`·`probe-check`·`ui`·`serve`) |

박스 접속은 `~/.ssh/config` 별칭과 키 인증을 씁니다. 원격 디버그 비밀번호는 macOS 키체인에서만 런타임에 읽으며 파일·인자·로그에 남기지 않습니다.

## 안전 원칙

- 관측 전용: 오케스트레이터 코드·컨테이너·박스 설정을 바꾸지 않습니다.
- 원격 디버그(adb)는 스피커로 식별된 기기에만 붙고, 월패드에는 붙지 않습니다.
- 탭은 HTTP 요청줄·헤더·비밀값을 기록하지 않고, 로그는 IPv4 를 마스킹한 뒤 저장합니다. 수집 데이터(`out/`, `saves/`)는 저장소에 포함하지 않습니다.

## 공개본 안내

내부 IP·호스트명·사이트명·계정명은 예시 값으로 바꾸었고, 단말 원격 디버그 요청의 실제 형식은 생략했습니다.
시험 코드는 바뀐 예시 값 기준으로 모두 통과합니다(`.venv/bin/python -m pytest -q`).

## 라이선스

[CC BY-NC-ND 4.0](https://creativecommons.org/licenses/by-nc-nd/4.0/) — Copyright (c) 2026 HDC Labs Co., Ltd.
