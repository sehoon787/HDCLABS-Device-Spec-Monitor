"""분석·리포트 상수 — 모든 임계값과 가정은 여기에만 둔다.

담당: 프로토콜 사실, 분석 임계값, 후보 설계값(측정값이 아님)의 단일 출처.
담당하지 않음: 측정 결과 계산(analyze), 문장 생성(report).
"""
from __future__ import annotations

# --- protocol facts (from the ORC/device contract, not measured) ---
UPLINK_SAMPLE_RATE_HZ = 16_000  # int16 LE mono, per protocol
UPLINK_BYTES_PER_SAMPLE = 2
UPLINK_FRAME_MS = 100.0
MSG_STREAM = 1
WAV_HEADER_BYTES = 44  # canonical PCM WAV header, decoded-buffer overhead
BASE64_EXPANSION = 4 / 3  # play_tts carries WAV as base64 inside a text frame
INT16_BITS = 16

# --- timing / gap thresholds ---
GAP_THRESHOLDS_MS = (200, 500, 1000)  # inter-arrival gaps counted
STREAM_GAP_MS = 500.0  # a gap above this means "not streaming" for uptime / duty
SEQ_GAP_MAX = 10_000  # seq jump larger than this is treated as a counter restart, not loss
DRIFT_MIN_FRAMES = 50  # need this many frames for a drift regression
DRIFT_MIN_SECONDS = 30.0
PERCENTILES = (50, 95, 99, 99.9)

# --- level statistics ---
DIGITAL_SILENCE_DBFS = -100.0  # frames at/below this are treated as digital silence (DSP gate)
NOISE_FLOOR_PERCENTILE = 5
RMS_PERCENTILES = (5, 50, 95, 99)
PEAK_PERCENTILE = 99
ENOB_OFFSET_DB = 1.76  # ENOB = (SNR_dB - 1.76) / 6.02
DB_PER_BIT = 6.02

# --- time / join ---
LOG_UTC_OFFSET_HOURS = 9.0  # ORC log timestamps are naive local time; default Asia/Seoul. Override via CLI.
TTS_JOIN_WINDOW_S = 30.0  # max |tap play_tts time - ORC [tts] log time| to join the same utterance
DONE_JOIN_WINDOW_S = 120.0  # playback_done must follow play_tts within this to be joined

# --- report: design candidates (NOT measurements; clearly labelled in the report) ---
JITTER_BUFFER_CANDIDATES_MS = (100, 200, 500)  # streamed-TTS jitter buffer sizes to evaluate

# --- device-side probing (T527, via box ssh + adb tunnel) ---
IMAP_ACCOUNT_DEFAULT = "debug-user"  # keychain account name AND the id sent in the request
KEYCHAIN_SERVICE_DEFAULT = "specmon-remote-debug"
KEYCHAIN_ADD_HINT = "security add-generic-password -U -s specmon-remote-debug -a debug-user -w"
SSH_CONNECT_TIMEOUT_S = 8
SSH_DEFAULT_TIMEOUT_S = 20.0
IMAP_RESPONSE_WAIT_S = 3  # how long the remote shell keeps stdin open so the reply can arrive
ADB_CMD_TIMEOUT_S = 8.0
PSS_EVERY_N_SAMPLES = 6  # `dumpsys meminfo` is heavy; sample it less often
TUNNEL_WAIT_S = 6.0
TOP_THREADS_SHOWN = 10
TAP_LIVE_WINDOW_S = 120.0  # rolling window for live uplink stats in the UI
TAP_LIVE_MAX_FRAMES = 5_000
UI_POLL_MS = 5_000
APP_PROCESS_HINT = "wallpad"  # `ps -A | grep -i <hint>` when no package is configured
# thread-name classes (regex, case-insensitive) used to split the app's CPU
THREAD_CLASSES = {
    "audio_capture": r"AudioRecord|AudioTrack|capture|audio|AudioIn",
    "websocket": r"OkHttp|WebSocket|websocket|\bws\b|Reader|Writer",
    "media_player": r"MediaPlayer|NuPlayer|mediaplayer|MediaCodec|Codec",
}
NET_IFACE_PREFIXES = ("wlan", "eth")

# --- permessage-deflate (report formulas; zlib figures, MCU libraries differ) ---
UPLINK_AUDIO_HEADER_BYTES = 16  # audio header inside each binary message
WS_UNCOMPRESSED_FRAME_OVERHEAD = 8  # 2 B header + 2 B extended length + 4 B mask (126-byte-length frames, client side)
ZLIB_DEFAULT_MEMLEVEL = 8  # zlib deflateInit2 default memLevel
ZLIB_INFLATE_STATE_BYTES = 7 * 1024  # assumption: zlib inflate_state struct size, library dependent
WINDOW_BITS_CANDIDATES = (9, 12, 15)  # design candidates for client/server_max_window_bits

# --- continuous collection (scope 3) ---
STATE_DISCONNECTED, STATE_TTS_RX, STATE_TTS_PLAYING, STATE_MUTED, STATE_IDLE = (
    "disconnected", "tts_rx", "tts_playing", "muted", "stream_idle")
STATE_ORDER = (STATE_DISCONNECTED, STATE_TTS_RX, STATE_TTS_PLAYING, STATE_MUTED, STATE_IDLE)  # priority, high to low
TTS_RX_WINDOW_S = 2.0  # ASSUMPTION: a play_tts message is "being received" for this long after its first byte
PLAY_DONE_SLACK_S = 3.0  # a playback_done within [send, send + wav duration + slack] closes the playing interval
STATE_LAG_S = 4.0  # state machine runs this far behind the newest event (cross-source ordering)
EMIT_LAG_S = 12.0  # a second is written this long after it ends (device samples arrive late over ssh+adb)
SAMPLE_FILL_MAX_S = 15.0  # a device sample is attributed to at most this many seconds back
DISCONNECT_LAST_SEEN_S = 30.0  # /v1/ops/devices last_seen_ago_s above this = disconnected
FLOW_FRAME_ALIVE_S = 3.0  # IP-keyed row with an uplink frame this recent is connected despite flow_close
ONLINE_FRAME_WINDOW_S = 5  # overview: an IP row counts as online only with uplink frames in its last this-many rows
WAKE_EVENTS = ("wake_indicator", "capture_result")
RESOLUTIONS_S = (1, 10, 60)
QUERY_MAX_POINTS = 1_500
BACKOFF_BASE_S = 2.0
BACKOFF_CAP_S = 120.0
OPS_POLL_INTERVAL_S = 1
TAP_WATCH_INTERVAL_S = 10.0  # how often the tap supervisor re-reads the ORC container id
TAP_WATCH_SSH_TIMEOUT_S = 8.0
TAP_NO_EVENT_S = 30.0  # tap silent this long while ops shows a live device -> restart (stale netns / stuck)
TAP_RESTART_MIN_INTERVAL_S = 30.0  # no restart storm
OPS_LIVE_SEEN_S = 5.0  # ops last_seen_ago_s below this = device is talking right now
OPS_FRESH_S = 10.0  # ops sample older than this is not evidence of a live device
OPS_EXPECT_S = 10.0  # ops source is "지연" when no sample arrived within this
DISCOVER_INTERVAL_S = 60.0
HOUSEKEEPING_INTERVAL_S = 60.0
RAW_UPLINK_KBPS = UPLINK_SAMPLE_RATE_HZ * UPLINK_BYTES_PER_SAMPLE * 8 / 1000.0  # 256 kbps before compression
GAP_QUANTILE_COLUMN = "gap_max_ms"
SOURCES = ("tap", "orc", "ops", "dev")
LOCAL_UI_PORT = 8780
MAX_CATCHUP_S = 3_600  # series builder never back-fills more than this many seconds after a clock jump
DISCOVER_INITIAL_DELAY_S = 3.0  # first discovery waits so the tap can see `register` frames (device ids)
CORRELATE_WINDOW_S = 2.0  # ORC `registered`/`ws_closed` vs tap flow_open/flow_close: same box clock, +-this
CORRELATE_KEEP = 400  # recent events of each kind kept for correlation
TTS_BURST_MIN_BYTES = 20 * 1024  # a downlink frame this big is a compressed play_tts burst
TTS_BURST_GROUP_S = 1.0  # consecutive burst frames of one flow within this are one utterance
TTS_BURST_MIN_VOTES = 2  # unique burst<->[tts] matches needed (1 is enough if only one device ever spoke)
IDENTITY_FILE = "identity.json"
ROLE_TYPES = {"speaker": "speaker", "wallpad": "wallpad", "other": "other"}
AUTH_FAILED_MESSAGE = "키체인 값 확인 필요"

# --- spec tiers (최소/중간/최대, 실시간 필수 스펙 패널) ---
TIER_MID_MARGIN = 1.5  # 중간 = observed p99 x this
TIER_MAX_MARGIN = 2.0  # 최대 = observed max x this
TIER_MID_PERCENTILE = 99  # 중간 uses this percentile of the observed distribution
TTS_LENGTH_CAP_MS = 15_000  # forward condition: designed TTS length cap = max(observed max, this); configurable
TLS_BUFFER_BYTES = 2 * 16 * 1024  # ESTIMATE: mbedTLS-style in+out record buffers (16 KB each), library dependent
TLS_HANDSHAKE_BYTES = 40 * 1024  # ESTIMATE: transient handshake heap (certs, ECDHE), library dependent
NET_STACK_BYTES = 32 * 1024  # ESTIMATE: lwIP pbuf/PCB pool for one TCP connection
STREAM_CHUNK_BYTES = 4 * 1024  # ESTIMATE: receive chunk for streaming playback (x2 double buffer)
CAPTURE_NOTE = "현 T527 캡처 48 kHz stereo(보고된 값) -> 16 kHz mono 로 다운샘플 후 전송"
DEFAULT_PLAYBACK_RATE_HZ = 22_050  # only for streaming-buffer sizing when no TTS was seen (flagged 추정)
FLASH_IMAGE_KB = {"min": 1024, "mid": 2048, "max": 4096}  # ESTIMATE: app image per tier; OTA dual bank = 2x
SIDE_AUTO_PX = 1400  # below this window width the right spec panel starts collapsed (toggle remembers the choice)
# MCU class text. Architecture A = streaming TTS (no whole-message buffer), B = whole message buffered. ESTIMATE only.
MCU_CLASS_TEXT = {
    "min": "A(스트리밍): Cortex-M4F/M33급 100~150 MHz, SRAM 256 KB 이상",
    "mid": "A(스트리밍): Cortex-M7/M33급 200~300 MHz, SRAM 512 KB 이상",
    "max": "B(전체 수신 후 재생) 또는 TLS+전체 버퍼: Cortex-M7급 400 MHz 이상, SRAM 1 MB 이상 또는 외장 PSRAM",
}

# MCU recommendation numbers per tier (ESTIMATE). Architecture A = voice DSP chip kept, B = MCU runs AEC/NS.
CORE_BUSY_PCT = 20.0  # a T527 core counts as "busy" above this per-core utilisation
MCU_CORES_TEXT = {"min": "1", "mid": "1~2", "max": "2"}  # A: 1 (2 if network and audio are split), B: 2
MCU_MHZ_TEXT = {"min": "100~150", "mid": "200~300", "max": "400+"}  # numeric form of MCU_CLASS_TEXT
MCU_ISA_TEXT = {"min": "FPU", "mid": "FPU", "max": "FPU + DSP/SIMD"}  # A: FPU recommended, B: FPU + DSP/SIMD required
MCU_AUDIO_IF_TEXT = "I2S 입력 1 + 출력 1"  # mic I2S/PDM 1 (2ch), speaker I2S 1, AEC loopback 1
MCU_NET_IF_TEXT = "이더넷 MAC"  # RMII + PoE PD (devices are PoE)

# Echo-leak approximation (mic level while TTS plays minus idle level) and the reference shown for architecture B.
ECHO_MIN_SECONDS = 20  # need at least this many seconds of both tts_playing and stream_idle rows
ECHO_NOTE = ("단말 DSP(FM1388) 처리 후 신호 기준 — 정식 TCL/ERLE 아님. "
             "규격 참고: ITU-T P.340·ETSI ES 202 740 TCL 46 dB 이상(권고 50)")
ESP_SR_REF = "ESP-SR AEC(FD_HIGH_PERF) 약 RAM 146 KB · CPU 25 % (ESP32-P4 240 MHz 1코어) — Espressif ESP-SR 문서"

# --- recording sessions ---
RECORDING_FILE = "recording.json"
AUTOSAVE_INTERVAL_S = 600.0  # checkpoint cadence; the checkpoint folder is replaced atomically each time
AUTOSAVE_SUFFIX = "autosave"
CHECKPOINT_CSV_RES_S = 60  # checkpoint series CSV resolution (raw data stays in out/, nothing is copied)
CHECKPOINT_STATS_RES_S = 10  # rows behind the checkpoint's state table / live spec (cheaper than 1 s rows)
CHECKPOINT_SHUTDOWN_BUDGET_S = 5.0  # time budget of the checkpoint written at stop(); devices left over are skipped
ZIP_MAX_BYTES = 200 * 1024 * 1024  # a final save whose raw slices exceed this gets no zip automatically
SAVE_META_FILE = "meta.json"
MANIFEST_FILE = "manifest.json"  # checkpoint: which raw files under out/ the session covers

# --- durable device identity (ip <-> device id survives `serve` restarts) ---
LEARNED_FILE = "identity-learned.json"  # learned mappings (identity.json stays the manual UI file)
LEARNED_TTL_S = 24 * 3600  # an ip mapping is used while that ip streams, else only this long after it was last seen
REPLAY_DAYS = 2  # startup replay reads today's and yesterday's stored tap/orc files
REPLAY_MAX_BYTES = 64 * 1024 * 1024  # newest files first until this many bytes are chosen; older ones are skipped
LEARNED_SOURCE_RANK = {"register": 4, "orc_db": 3, "tts_burst": 2, "correlation": 1}  # manual outranks all

# --- name tag next to the ip (identity from the ORC device DB) ---
ROOM_LABELS = {"living": "거실", "meeting": "회의실", "executive": "임원실", "studio": "스튜디오"}  # unknown: as-is
TYPE_LABELS = {"speaker": "스피커", "wallpad": "월패드"}  # unknown types shown as-is
ORC_DB_EXPECT_S = 2 * 60.0  # orc_db source is "지연" when no successful read arrived within this
