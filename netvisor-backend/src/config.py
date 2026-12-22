"""Application settings loaded from environment variables."""

from pathlib import Path
from typing import Any, Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Single source of truth for the app version (release tag without the "v"
# prefix). Bumped by the /release command as part of each release's
# changelog commit.
APP_VERSION = "1.19.1"

# Fields covered by the free-text packet search (?search= on
# /sessions/{id}/packets and /packets/endpoints) — served via GET
# /api/config (searchFields) so the FE renders the hint from one source.
# Both engines (tshark 4.x / scapy) cover this exact list; on tshark 3.x
# only "info" is covered (degraded, never a 500).
# - payloadText: case-insensitive ASCII substring inside the packet's
#   raw frame bytes (what the hex dump / payload endpoint shows)
# - hexBytes: raw byte-sequence match — term in hex syntax (0x prefix
#   or :/-/space separators, even-length pure hex), e.g. 0xdeadbeef,
#   de:ad, DE-AD-BEEF; invalid hex falls back to plain text search
SEARCH_FIELDS = [
    "info",
    "srcIp",
    "dstIp",
    "srcPort",
    "dstPort",
    "protocol",
    "payloadText",
    "hexBytes",
]


# Fields derived from a parent path (base_dir -> data_dir -> per-store
# paths). Used by the model validator below: when a parent path is set via
# env/init and a child path is NOT, the child is recomputed from the parent
# so one NETVISOR_BASE_DIR / NETVISOR_DATA_DIR override relocates the whole
# tree. An explicitly-set child var always wins over the derivation.
_DERIVED_PATHS: dict[str, str] = {
    "db_path": "netvisor.db",
    "pcap_dir": "pcaps",
    "pcapstore_dir": "pcapstore",
    "topology_dir": "topology",
    "capture_ca_dir": "capture-ca",
    "capture_chunks_dir": "capture-chunks",
}


# Fields where an EMPTY value must behave as unset (hosting-panel env
# UIs and compose templates deliver blank strings; before this hook an
# empty NETVISOR_BASE_DIR silently became Path(".") — issue #46 review).
_BLANK_AS_UNSET_FIELDS = (
    "base_dir",
    "log_dir",
    "log_level",
    "log_max_bytes",
    "log_backup_count",
    "cookie_secure",
    "cookie_samesite",
    "anon_retention_hours",
    "tshark_path",
    "mergecap_path",
)


class Settings(BaseSettings):
    """Global app configuration."""

    model_config = SettingsConfigDict(
        # ".env.ga4" is the CI-delivered GA4 fragment: the release pipeline
        # (release.yml) uploads it next to the app's .env from the
        # GA4_MEASUREMENT_ID GitHub secret. Later files in the tuple win, so
        # .env.ga4 overrides .env for the same var, while real environment
        # variables still beat both (pydantic-settings default). A missing
        # .env.ga4 (self-hosted/Docker) is silently ignored.
        env_file=(".env", ".env.ga4"),
        env_file_encoding="utf-8",
        env_prefix="NETVISOR_",
        extra="ignore"
    )

    # ── Paths ───────────────────────────────────────────────────────────
    # Derivation chain (validated below): base_dir -> data_dir -> every
    # per-store path. Each level is only derived when the child itself was
    # not set explicitly (env or init) — an explicit NETVISOR_DB_PATH etc.
    # always wins. The class-body defaults below are the derived values for
    # the DEFAULT base_dir (this file's parent.parent) and apply unchanged
    # when no env var is set.
    base_dir: Path = Path(__file__).resolve().parent.parent
    data_dir: Path = base_dir / "data"
    db_path: Path = data_dir / "netvisor.db"
    # External database URL (issue #2): when set, passed VERBATIM to
    # SQLAlchemy create_engine() and to alembic - the SQLAlchemy dialect
    # decides the engine (postgresql+psycopg://..., mysql+pymysql://...,
    # even a remote sqlite:// URL). Empty/unset keeps the zero-config
    # default above (local SQLite file). PostgreSQL first: the psycopg
    # driver ships behind the optional extra `pip install .[postgres]`,
    # NOT as a hard dependency (shared-hosting SQLite installs stay lean).
    db_url: str = ""
    pcap_dir: Path = data_dir / "pcaps"
    # Content-addressed PCAP blob store (shared across sessions/users;
    # sessions reference blobs via pcap_path). Created lazily on first
    # write — unlike pcap_dir/topology_dir it stays absent until used.
    pcapstore_dir: Path = data_dir / "pcapstore"
    topology_dir: Path = data_dir / "topology"
    # Server-side log file dir (netvisor.log) — independent of the data
    # root (own env var: NETVISOR_LOG_DIR). Created at import by logging.py.
    # The Docker image writes /app/logs by default (its own volume).
    log_dir: Path = Path(__file__).resolve().parent.parent / "logs"

    # Fields where an EMPTY value must behave as unset: see
    # _BLANK_AS_UNSET_FIELDS (module level, above the class).

    @model_validator(mode="before")
    @classmethod
    def _prepare_values(cls, values: Any) -> Any:
        """Pre-process the raw settings input, in two ordered stages.

        Stage 1 - blank means unset: an empty/whitespace value for the
        fields in _BLANK_AS_UNSET_FIELDS behaves as if the field was never
        set (hosting-panel env UIs and compose templates deliver blank
        strings; before this hook an empty NETVISOR_BASE_DIR silently
        became Path(".") — issue #46 review). Same normalizer pattern as
        the rest of the panel-quirk handling (crypto.py restores the
        Fernet key's padding); here a blank value drops the key so the
        class default applies.

        Stage 2 - derive paths: class-body defaults are evaluated ONCE
        from the default base_dir (this file's location), so without this
        stage NETVISOR_BASE_DIR or NETVISOR_DATA_DIR would move the parent
        while every child default kept pointing at the original location.
        base_dir -> data_dir -> children, each child derived only when the
        child itself was not explicitly provided (an explicit
        NETVISOR_DB_PATH etc. beats the derivation).

        Stage 1 MUST run before stage 2 so the derivation never sees a
        blank parent.
        """
        if not isinstance(values, dict):
            return values

        # Stage 1: blank -> unset
        for field in _BLANK_AS_UNSET_FIELDS:
            if field in values and isinstance(values[field], str) and not values[field].strip():
                del values[field]

        # Stage 2: derive paths from an explicitly-set parent
        if "base_dir" in values and "data_dir" not in values:
            values["data_dir"] = Path(values["base_dir"]) / "data"
        if "data_dir" in values:
            data = Path(values["data_dir"])
            for field, sub in _DERIVED_PATHS.items():
                if field not in values:
                    values[field] = data / sub
        return values

    # Built frontend (production: NETVISOR_STATIC_DIR env var points to dist/)
    static_dir: Path | None = None

    # Auto-run DB migrations at startup (issue #7): startup_init() runs
    # 'alembic upgrade head' against the configured DB before first use.
    # Failure is logged (with the manual remediation) and startup continues.
    auto_migrate: bool = True

    # Console (stdout) logging — ON by default everywhere (issue #12):
    # containers (k8s/Docker) have no tty and `kubectl logs` shows only
    # stdout, so gating the console handler on sys.stdout.isatty() made
    # every app log line vanish there (kubectl logs showed just uvicorn's
    # own lines). Override via NETVISOR_LOG_STDOUT=false only on hosts
    # where stdout is not a real log sink (shared hosting: Passenger pipes
    # stdout into the web server's error log). The file handler is
    # unaffected and always active.
    log_stdout: bool = True

    # Root log level (issue #31 — the level was hardcoded to DEBUG). One of
    # DEBUG/INFO/WARNING/ERROR/CRITICAL, case-insensitive; an invalid value
    # fails the settings load loudly. Default DEBUG preserves the historical
    # behavior.
    log_level: str = "DEBUG"

    # Size-based log rotation (issue #31): netvisor.log rolls over at
    # log_max_bytes and keeps log_backup_count rotated backups
    # (netvisor.log.1 .. .N), bounding total log storage at roughly
    # (backup_count + 1) * max_bytes — defaults 10 MiB x 5 backups give a
    # ~60 MiB cap on the 1 Gi netvisor-logs PVC. log_max_bytes = 0 disables
    # rotation rollover (pre-#31 unbounded single-file behavior). Negative
    # values and log_backup_count < 1 fail the settings load loudly.
    log_max_bytes: int = 10 * 1024 * 1024  # 10 MiB
    log_backup_count: int = 5

    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            raise ValueError(
                "NETVISOR_LOG_LEVEL must be one of DEBUG, INFO, WARNING, "
                "ERROR, CRITICAL"
            )
        return normalized

    @field_validator("log_max_bytes")
    @classmethod
    def _validate_log_max_bytes(cls, value: int) -> int:
        if value < 0:
            raise ValueError(
                "NETVISOR_LOG_MAX_BYTES must be >= 0 (0 disables rotation)"
            )
        return value

    @field_validator("log_backup_count")
    @classmethod
    def _validate_log_backup_count(cls, value: int) -> int:
        if value < 1:
            raise ValueError(
                "NETVISOR_LOG_BACKUP_COUNT must be >= 1 "
                "(use NETVISOR_LOG_MAX_BYTES=0 to disable rotation)"
            )
        return value

    # Upload limit — override via NETVISOR_MAX_UPLOAD_BYTES env (deployment-
    # configurable: Docker/K8s can raise it for fat-pipe environments).
    max_upload_bytes: int = 15 * 1024 * 1024  # 15 MB

    # Multi-file upload: total size cap for one upload batch (sum of all
    # files). Override via NETVISOR_MAX_BUNDLE_BYTES; served to the FE via
    # GET /api/config (maxBundleBytes) so the dropzone enforces it at
    # add time too.
    max_bundle_bytes: int = 15 * 1024 * 1024  # 15 MB

    # CORS
    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://localhost:3000",
    ]

    # Auth — JWT
    jwt_secret: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"
    # Single auth cookie (7 days). The old 15-min access + refresh pair had
    # no refresh flow, and two Set-Cookie headers get collapsed by lswsgi
    # on shared hosting — one long-lived cookie avoids both problems.
    auth_token_expire_days: int = 7

    # Cookie flags shared by the login (access_token) and anonymous-session
    # (netvisor_session) cookies:
    # - cookie_secure: unset = auto (login cookie Secure over HTTPS via
    #   X-Forwarded-Proto, anonymous cookie never Secure — the historical
    #   behavior). true/false forces the flag on BOTH cookies for HTTPS-only
    #   (or plain-HTTP) deployments where the auto-detection is not enough.
    # - cookie_samesite: SameSite attribute for both cookies (lowercase;
    #   browsers compare case-insensitively). An invalid value fails the
    #   settings load loudly instead of silently sending "SameSite=lax"
    #   (a blank value behaves as unset, see _prepare_values).
    cookie_secure: bool | None = None
    cookie_samesite: Literal["lax", "none", "strict"] = "lax"

    # Anonymous session retention, hours (upload-side cookie max-age and the
    # row's expires_at are derived from this single value). Default 24h —
    # the historical hardcoded value. Logged-in users' sessions never expire.
    anon_retention_hours: int = 24

    # Auth — Google OAuth
    google_client_id: str = ""  # Set via NETVISOR_GOOGLE_CLIENT_ID environment variable

    # Packet source override: "tshark" | "scapy" (empty = auto-detect).
    # Local dev: set "scapy" in .env to match prod; tshark stays opt-in.
    packet_source: str = ""

    # Explicit binary paths for the drill-down/filtering toolchain (empty =
    # auto-detect: PATH, then the common Windows install locations). For
    # hosts where tshark/mergecap live outside PATH and the standard dirs.
    tshark_path: str = ""
    mergecap_path: str = ""

    # AI assistant (slice 1) — all optional. Enterprise mode is active iff
    # llm_api_key is set; personal BYO-key mode additionally needs
    # encryption_key (Fernet) to store user keys encrypted.
    llm_api_key: str = ""  # enterprise key — presence activates enterprise mode
    llm_provider: str = "openai"  # openai (any OpenAI-compatible) | anthropic
    llm_base_url: str = ""  # override endpoint (OpenRouter, vLLM, Ollama...)
    llm_model: str = ""  # model id — practically required in enterprise mode
    llm_allow_personal_keys: bool = True  # false = force everyone onto enterprise key
    llm_rate_limit_15min: int = 20  # questions/user/15min on enterprise key; 0 = unlimited
    llm_enabled: bool = True  # kill-switch
    # Server Fernet KEK (NETVISOR_ENCRYPTION_KEY / data/encryption.key):
    # encrypts stored personal LLM keys AND the auto-generated capture PKI
    # private keys at rest (capture_ca.py). One secret, one implementation.
    encryption_key: str = ""

    # Live capture (Branch 2, mission service) — per the frozen design
    # (.opencode/memory/backend/plans/2026-12-02-live-capture-design.md,
    # decisions #10, #15, #20, #22). All deployment-configurable via
    # NETVISOR_CAPTURE_* env vars.
    capture_max_mission_duration_sec: int = 900  # decision #22: 15 min default
    capture_max_mission_bytes: int = 100 * 1024 * 1024  # decision #22: 100 MB bundled pcap
    capture_retention_days: int = 0  # 0 = retain forever (decision #22)
    capture_max_concurrent_per_agent: int = 2  # decision #20
    capture_chunk_seconds: int = 5  # chunk cadence override sent to agents (decision #15)
    # NV -> agent ping cadence (PROTOCOL.md section 2: NV MUST ping at
    # least every heartbeat_interval_seconds, agent default 5; NV uses 4 s
    # to stay safely under the agent's 3-missed-pings watchdog trip).
    capture_heartbeat_interval_sec: int = 4
    # CA material (decision #10: "CA external via config variable,
    # auto-generated if absent"). When capture_ca_cert AND capture_ca_key
    # point at an external CA they are loaded; otherwise a self-signed CA is
    # generated on first use under capture_ca_dir. capture_signing_key is
    # the NV ed25519 mission-signing private key (optional external path;
    # auto-generated under capture_ca_dir when unset). Both path pairs must
    # be set together (one without the other is a config error).
    capture_ca_cert: Path | None = None
    capture_ca_key: Path | None = None
    capture_signing_key: Path | None = None
    capture_ca_dir: Path = data_dir / "capture-ca"
    # CSR issuance mode (external-CA mode, issue #36): "auto" (default) =
    # NV signs agent CSRs immediately (decision #10 semantics: external CA
    # files when capture_ca_cert/KEY are configured, auto-generated
    # self-signed CA otherwise). "external" = the operator's OWN PKI/HSM
    # issues every agent certificate: CSRs land in a PENDING queue
    # (operator retrieves them, signs them outside NV and submits the
    # signed cert back through PUT /api/capture/agents/{cn}/certificate)
    # and NV NEVER touches the CA private key (NETVISOR_CAPTURE_CA_KEY is
    # then rejected; the CA CERT path is required as the trust anchor).
    # Auto-generated material is never touched in external mode. Unset or
    # empty resolves to "auto" — the byte-identical legacy behavior.
    capture_ca_mode: str = "auto"

    @field_validator("capture_ca_mode")
    @classmethod
    def _validate_ca_mode(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized in ("", "auto"):
            return "auto"
        if normalized == "external":
            return "external"
        raise ValueError(
            "NETVISOR_CAPTURE_CA_MODE must be 'auto' or 'external'"
        )

    # NV dialer client certificate (outbound-mTLS towards agents): file
    # paths for the cert/key pair. Unset = auto-issued by the capture CA
    # under capture_ca_dir (legacy behavior, auto mode only). EXTERNAL
    # CA MODE REQUIRES this pair: NV's own client certificate must come
    # from the operator's PKI (the auto-issuance path would need the CA
    # key, which external mode forbids). The CN must match the agent's
    # nv_client_cn config (default netvisor-mission-service).
    capture_dialer_cert: Path | None = None
    capture_dialer_key: Path | None = None
    # Mission chunk store (slice 3 milestone A): raw gzipped classic-pcap
    # chunk files as delivered by agents, scoped per (mission, agent).
    # Milestone B merges them into the bundled pcap. Created lazily on
    # first write — like pcapstore_dir, it stays absent until used.
    capture_chunks_dir: Path = data_dir / "capture-chunks"
    # Static deploy token protecting the machine-facing CSR endpoint
    # (Authorization: Bearer). Unset = CSR endpoint disabled (403 always).
    # Never served via GET /api/config and never logged.
    capture_deploy_token: str = ""
    # SSE live-graph stream (slice 3 milestone B): keepalive comment
    # cadence so idle proxies do not kill the stream. Deployments behind
    # aggressive idle-timeout proxies can lower it via env.
    capture_sse_keepalive_sec: int = 15
    # Orphan handling (slice 4, PROTOCOL.md §5): a task in
    # starting/running/stopping whose agent connection is down (or has
    # sent no frames) for longer than this is marked ORPHANED by the NV
    # sweep and the mission finalizes from the chunks already delivered.
    # The agent itself orphans at ~15 s of missed pings and frees its
    # chunk buffer after orphan_buffer_seconds (agent default 300 s) —
    # the NV threshold deliberately matches that retention window, so NV
    # never finalizes while the agent might still re-deliver buffered
    # chunks on a reconnect.
    capture_orphan_threshold_sec: int = 300
    # Master switch for the background orphan/retention sweeper thread
    # (owned by the dialer thread lifecycle). Tests disable it via env to
    # drive the sweep deterministically; production leaves it on.
    capture_orphan_sweep_enabled: bool = True
    # Two-phase synchronized mission start (issue #16, frozen decisions
    # #3/#5): the arm-phase timer, anchored at mission CREATION. NV offers
    # to every host; agents accept + prepare WITHOUT opening packet
    # sources; when every task has settled its arm phase (accepted, or
    # refused — settled negatively) NV sends mission_release, and at THIS
    # timeout the partial-arm policy fires instead (release the armed
    # hosts, fail the rest with "did not arm within {N}s"). Kept well
    # below the orphan threshold (300 s) so the sweep never interferes
    # with the arm phase.
    capture_arm_timeout_sec: int = 60
    # N-host capture volume governance (issue #29, frozen decision #7):
    # a mission may target at most this many hosts (hard block at create)
    # and carries a PER-MISSION byte budget that is split evenly across
    # the hosts — each task's offer max_bytes becomes
    # min(capture_max_mission_bytes, capture_max_mission_bytes_total //
    # host_count), so 10 hosts x 30 MiB fit the 300 MiB default budget
    # and no single host ever exceeds the per-agent cap. The per-agent
    # capture_max_mission_bytes remains the hard ceiling (the agent
    # clamps again on its side).
    capture_max_hosts_per_mission: int = 10
    capture_max_mission_bytes_total: int = 300 * 1024 * 1024
    # Periodic agent liveness probe (rides on the dialer thread
    # lifecycle): every N seconds every registered agent WITHOUT a live
    # mission connection and WITHOUT a dispatchable pending offer gets
    # one mTLS hello probe, so IDLE agents (no active tasks -> the
    # dialer holds no connection for them) show a truthful online/offline
    # status in the agents list instead of staying "offline" until the
    # next mission. The pending-offer exclusion keeps the probe from ever
    # occupying the agent's single connection slot while a mission dial
    # needs it (issue #23); for such agents without a live connection the
    # sweep re-kicks the mission dispatch itself, so an offer stranded by
    # a backend restart is recovered on the next sweep. Agents still in
    # status "unknown" (CSR issued, never connected) are probed too, but
    # a failed probe leaves them "unknown" ("not yet installed" must not
    # read as "down" — the offline write carries a status guard) while a
    # valid hello flips them online: the automatic unknown->online
    # transition (issue #15 — without it an installed agent could never
    # leave "unknown", because the UI blocks dispatch to non-online
    # agents). <= 0 disables the probe
    # entirely (tests disable it via env, mirroring
    # capture_orphan_sweep_enabled).
    capture_agent_probe_interval_sec: int = 30

    # Visitor analytics (GA4) — DEMO-ONLY by policy: the Measurement ID is
    # delivered only to the operator's public demo deployment via the CI
    # .env.ga4 fragment (see model_config above); panel env vars do not
    # reliably reach the Passenger process on that host. The repo
    # contains no ID and compose/.env.example/README deliberately do not
    # mention this variable (user decision 2026-11-27: self-hosted
    # deployments must never track). Empty string = analytics OFF; the FE
    # loads gtag.js only when the value served via GET /api/config is
    # non-empty.
    ga4_measurement_id: str = ""  # Set via NETVISOR_GA4_MEASUREMENT_ID (demo deployment only)


settings = Settings()

# Ensure directories exist
settings.data_dir.mkdir(parents=True, exist_ok=True)
settings.pcap_dir.mkdir(parents=True, exist_ok=True)
settings.topology_dir.mkdir(parents=True, exist_ok=True)
