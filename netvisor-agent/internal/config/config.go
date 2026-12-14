// Package config loads the capture-agent configuration.
//
// Deliberately boring: a flat JSON file (one object, no nesting beyond what
// is shown) with NV_AGENT_* environment overrides. No YAML, no TOML — the
// file must be trivially renderable by an Ansible template and auditable by
// a conservative administrator.
package config

import (
	"encoding/json"
	"fmt"
	"net"
	"os"
	"reflect"
	"strconv"
	"strings"
)

// Config holds every tunable of the agent. Field names use lowercase
// snake_case JSON keys so the config file reads like the design doc.
type Config struct {
	// TLS listener for inbound NV connections (NV always dials the agent,
	// decision #11). Bind this to the management interface only.
	ListenAddr string `json:"listen_addr"`

	// TLS material (deploy-time paths, CSR flow — decision #10).
	CAFile     string `json:"ca_cert"`      // platform CA that signed BOTH sides
	CertFile   string `json:"agent_cert"`   // own cert, CN = host identity
	KeyFile    string `json:"agent_key"`    // own key, never leaves the host
	NVClientCN string `json:"nv_client_cn"` // expected CN of NV's client cert

	// NV mission-signing public key (ed25519, raw 32 bytes base64 or hex).
	// Pinned at deploy time; missions from any other key are refused.
	NVSigningPubFile string `json:"nv_signing_pubkey"`

	// Allowlist manifest (decision #13.5): approved ports + interfaces.
	ManifestPath string `json:"allowlist_path"`

	// Append-only local audit log (decision #13.7). Syslog write-through is
	// unconditional on Linux and needs no config.
	AuditLogPath string `json:"audit_log"`

	// Local operator emergency brake (decision #13.6): while this file
	// exists the agent refuses to start any capture.
	PanicFile string `json:"panic_file"`

	// Capture chunking (decision #15): rotate when EITHER limit is hit.
	ChunkSeconds  int `json:"chunk_seconds"`   // default 5
	ChunkMaxBytes int `json:"chunk_max_bytes"` // default 5 MiB (compressed)
	Snaplen       int `json:"snaplen"`         // default 65535

	// Delivery / rolling buffer (decision #16).
	BufferBytes         int `json:"buffer_bytes"`          // default 5 MiB
	MaxRetries          int `json:"max_retries"`           // default 4
	AckTimeoutMS        int `json:"ack_timeout_ms"`        // per-chunk ack wait, default 3000
	OrphanBufferSeconds int `json:"orphan_buffer_seconds"` // keep orphaned buffer this long, default 300

	// Agent-side hard caps (decisions #13.4, #20, #22).
	MaxMissionSeconds int   `json:"max_mission_seconds"`     // default 900 (15 min)
	MaxMissionBytes   int64 `json:"max_mission_bytes"`       // default 100 MiB
	MaxConcurrent     int   `json:"max_concurrent_missions"` // default 2

	// Two-phase synchronized start (issue #16): on accept the agent
	// PREPARES (filter + buffer) but does NOT open packet sources; the
	// capture opens only on mission_release. If no release arrives within
	// ArmTimeoutSeconds + ReleaseGraceSeconds of the accept, the agent
	// aborts the prepared mission itself (audit mission_release_timeout,
	// buffer still empty — nothing is lost). ArmTimeoutSeconds must be >=
	// NV's capture_arm_timeout_sec (same name, default 60) so the agent
	// always outlasts NV's release decision; the grace covers dispatch
	// latency. Operators who override NV's timeout must mirror it here.
	ArmTimeoutSeconds   int `json:"arm_timeout_seconds"`   // default 60
	ReleaseGraceSeconds int `json:"release_grace_seconds"` // default 30

	// Keepalive watchdog (decision #12): 3 missed pings -> orphan.
	HeartbeatIntervalSeconds int `json:"heartbeat_interval_seconds"` // default 5
	MissedPings              int `json:"missed_pings"`               // default 3
}

// EnvPrefix is prepended to the upper-cased JSON key for environment overrides.
const EnvPrefix = "NV_AGENT_"

// Default returns the documented defaults, pre-populated with the design's
// production paths. Callers then overlay the JSON file and the environment.
func Default() Config {
	return Config{
		ListenAddr:               ":7600",
		CAFile:                   "/etc/netvisor-agent/ca.crt",
		CertFile:                 "/etc/netvisor-agent/agent.crt",
		KeyFile:                  "/etc/netvisor-agent/agent.key",
		NVClientCN:               "netvisor-mission-service",
		NVSigningPubFile:         "/etc/netvisor-agent/nv-signing.pub",
		ManifestPath:             "/etc/netvisor-agent/allowlist.json",
		AuditLogPath:             "/var/lib/netvisor-agent/audit.jsonl",
		PanicFile:                "/etc/netvisor-agent/CAPTURE_DISABLED",
		ChunkSeconds:             5,
		ChunkMaxBytes:            5 << 20,
		Snaplen:                  65535,
		BufferBytes:              5 << 20,
		MaxRetries:               4,
		AckTimeoutMS:             3000,
		OrphanBufferSeconds:      300,
		MaxMissionSeconds:        900,
		MaxMissionBytes:          100 << 20,
		MaxConcurrent:            2,
		ArmTimeoutSeconds:        60,
		ReleaseGraceSeconds:      30,
		HeartbeatIntervalSeconds: 5,
		MissedPings:              3,
	}
}

// Load reads the JSON file (if any), applies NV_AGENT_* environment overrides
// and validates the result.
func Load(path string) (Config, error) {
	cfg := Default()
	if path != "" {
		raw, err := os.ReadFile(path)
		if err != nil {
			return cfg, fmt.Errorf("read config %s: %w", path, err)
		}
		if err := json.Unmarshal(raw, &cfg); err != nil {
			return cfg, fmt.Errorf("parse config %s: %w", path, err)
		}
	}
	applyEnv(&cfg)
	if err := cfg.Validate(); err != nil {
		return cfg, err
	}
	return cfg, nil
}

// applyEnv overlays NV_AGENT_<UPPER_JSON_KEY> environment variables.
func applyEnv(cfg *Config) {
	v := reflect.ValueOf(cfg).Elem()
	t := v.Type()
	for i := 0; i < t.NumField(); i++ {
		key := EnvPrefix + strings.ToUpper(t.Field(i).Tag.Get("json"))
		raw, ok := os.LookupEnv(key)
		if !ok {
			continue
		}
		f := v.Field(i)
		switch f.Kind() {
		case reflect.String:
			f.SetString(raw)
		case reflect.Int:
			n, err := strconv.Atoi(raw)
			if err == nil {
				f.SetInt(int64(n))
			}
		case reflect.Int64:
			n, err := strconv.ParseInt(raw, 10, 64)
			if err == nil {
				f.SetInt(n)
			}
		case reflect.Bool:
			b, err := strconv.ParseBool(raw)
			if err == nil {
				f.SetBool(b)
			}
		}
	}
}

// ListenPort extracts the TCP port the agent's TLS listener binds (the
// port half of listen_addr). It identifies the agent's OWN transport for
// the capture self-exclusion (issue #18): NetVisor's source address is not
// stable from the agent's perspective (k8s pod restarts renumber it), the
// listen port is. Returns 0 when listen_addr carries no parsable numeric
// port in [1,65535]. Validate() rejects every listen_addr whose port half
// EXISTS but is not such a number (port 0, empty or named port - each
// binds an ephemeral or externally-resolved port: NV has nothing to dial
// and the exclusion would silently vanish on a running agent), so after
// validation the 0 return is only reachable for genuinely unparsable
// listen_addr values - which also fail at listener startup - or for
// hand-built Config structs. 0 disables the exclusion instead of guessing.
func (c Config) ListenPort() int {
	_, port, err := net.SplitHostPort(c.ListenAddr)
	if err != nil {
		return 0
	}
	p, err := strconv.Atoi(port)
	if err != nil || p < 1 || p > 65535 {
		return 0
	}
	return p
}

// Validate rejects values that would make the agent unsafe or unusable.
func (c Config) Validate() error {
	if c.ListenAddr == "" {
		return fmt.Errorf("listen_addr must not be empty")
	}
	// The listen port must be a NUMBER in [1,65535]. Port 0 - and an empty
	// or named port half, which TCP resolution treats the same way - binds
	// an EPHEMERAL or externally-resolved port: the listener would come up
	// fine, but NV has nothing to dial (the registered listen endpoint is
	// useless) and the #18 self-traffic exclusion (config.ListenPort)
	// would silently vanish on a running agent. Verified against
	// net.Listen: ":0", ":" and "127.0.0.1:" all bind an ephemeral port;
	// ":http" binds 80. Genuinely unparsable addresses (no usable
	// host:port split) are NOT caught here - they never bind and fail at
	// listener startup.
	if _, port, err := net.SplitHostPort(c.ListenAddr); err == nil {
		if p, perr := strconv.Atoi(port); perr != nil || p < 1 || p > 65535 {
			return fmt.Errorf("listen_addr port must be numeric in [1,65535] (the agent must know its own listen port for the capture self-exclusion), got %q", port)
		}
	}
	for _, p := range [][2]string{
		{c.CAFile, "ca_cert"}, {c.CertFile, "agent_cert"}, {c.KeyFile, "agent_key"},
		{c.NVSigningPubFile, "nv_signing_pubkey"}, {c.ManifestPath, "allowlist_path"},
		{c.AuditLogPath, "audit_log"}, {c.PanicFile, "panic_file"},
	} {
		if p[0] == "" {
			return fmt.Errorf("%s must not be empty", p[1])
		}
	}
	if c.ChunkSeconds < 1 || c.ChunkSeconds > 300 {
		return fmt.Errorf("chunk_seconds must be in [1,300], got %d", c.ChunkSeconds)
	}
	if c.ChunkMaxBytes < 64<<10 || c.ChunkMaxBytes > 64<<20 {
		return fmt.Errorf("chunk_max_bytes must be in [64KiB,64MiB], got %d", c.ChunkMaxBytes)
	}
	if c.Snaplen < 256 || c.Snaplen > 262144 {
		return fmt.Errorf("snaplen must be in [256,262144], got %d", c.Snaplen)
	}
	if c.BufferBytes < 256<<10 || c.BufferBytes > 512<<20 {
		return fmt.Errorf("buffer_bytes must be in [256KiB,512MiB], got %d", c.BufferBytes)
	}
	if c.BufferBytes < c.ChunkMaxBytes {
		return fmt.Errorf("buffer_bytes (%d) must be at least chunk_max_bytes (%d) so a maximum-sized chunk can be buffered", c.BufferBytes, c.ChunkMaxBytes)
	}
	if c.MaxRetries < 0 || c.MaxRetries > 16 {
		return fmt.Errorf("max_retries must be in [0,16], got %d", c.MaxRetries)
	}
	if c.AckTimeoutMS < 100 || c.AckTimeoutMS > 60000 {
		return fmt.Errorf("ack_timeout_ms must be in [100,60000], got %d", c.AckTimeoutMS)
	}
	if c.OrphanBufferSeconds < 0 || c.OrphanBufferSeconds > 86400 {
		return fmt.Errorf("orphan_buffer_seconds must be in [0,86400], got %d", c.OrphanBufferSeconds)
	}
	if c.MaxMissionSeconds < 1 || c.MaxMissionSeconds > 86400 {
		return fmt.Errorf("max_mission_seconds must be in [1,86400], got %d", c.MaxMissionSeconds)
	}
	if c.MaxMissionBytes < 1<<20 || c.MaxMissionBytes > 1<<40 {
		return fmt.Errorf("max_mission_bytes must be in [1MiB,1TiB], got %d", c.MaxMissionBytes)
	}
	if c.MaxConcurrent < 1 || c.MaxConcurrent > 32 {
		return fmt.Errorf("max_concurrent_missions must be in [1,32], got %d", c.MaxConcurrent)
	}
	if c.ArmTimeoutSeconds < 1 || c.ArmTimeoutSeconds > 3600 {
		return fmt.Errorf("arm_timeout_seconds must be in [1,3600], got %d", c.ArmTimeoutSeconds)
	}
	if c.ReleaseGraceSeconds < 0 || c.ReleaseGraceSeconds > 3600 {
		return fmt.Errorf("release_grace_seconds must be in [0,3600], got %d", c.ReleaseGraceSeconds)
	}
	if c.HeartbeatIntervalSeconds < 1 || c.HeartbeatIntervalSeconds > 120 {
		return fmt.Errorf("heartbeat_interval_seconds must be in [1,120], got %d", c.HeartbeatIntervalSeconds)
	}
	if c.MissedPings < 1 || c.MissedPings > 10 {
		return fmt.Errorf("missed_pings must be in [1,10], got %d", c.MissedPings)
	}
	return nil
}
