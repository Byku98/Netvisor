package config

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestDefaultsValidate(t *testing.T) {
	cfg := Default()
	if err := cfg.Validate(); err != nil {
		t.Fatalf("defaults must validate: %v", err)
	}
	if cfg.ChunkSeconds != 5 || cfg.ChunkMaxBytes != 5<<20 || cfg.BufferBytes != 5<<20 || cfg.MaxRetries != 4 {
		t.Fatalf("design defaults drifted: %+v", cfg)
	}
	if cfg.MaxMissionSeconds != 900 || cfg.MaxMissionBytes != 100<<20 || cfg.MaxConcurrent != 2 {
		t.Fatalf("cap defaults drifted: %+v", cfg)
	}
	if cfg.HeartbeatIntervalSeconds != 5 || cfg.MissedPings != 3 {
		t.Fatalf("watchdog defaults drifted: %+v", cfg)
	}
}

func TestLoadFileOverridesDefaults(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "agent.json")
	raw := `{
		"listen_addr": ":9443",
		"chunk_seconds": 10,
		"max_concurrent_missions": 4,
		"nv_client_cn": "nv-test"
	}`
	if err := os.WriteFile(path, []byte(raw), 0o600); err != nil {
		t.Fatal(err)
	}
	cfg, err := Load(path)
	if err != nil {
		t.Fatalf("load: %v", err)
	}
	if cfg.ListenAddr != ":9443" || cfg.ChunkSeconds != 10 || cfg.MaxConcurrent != 4 || cfg.NVClientCN != "nv-test" {
		t.Fatalf("overrides not applied: %+v", cfg)
	}
	// Untouched fields keep defaults.
	if cfg.BufferBytes != 5<<20 {
		t.Fatalf("default buffer lost: %d", cfg.BufferBytes)
	}
}

func TestEnvOverrides(t *testing.T) {
	t.Setenv("NV_AGENT_CHUNK_SECONDS", "7")
	t.Setenv("NV_AGENT_LISTEN_ADDR", ":8443")
	t.Setenv("NV_AGENT_MAX_MISSION_BYTES", "209715200")
	cfg, err := Load("")
	if err != nil {
		t.Fatalf("load: %v", err)
	}
	if cfg.ChunkSeconds != 7 || cfg.ListenAddr != ":8443" || cfg.MaxMissionBytes != 200<<20 {
		t.Fatalf("env overrides not applied: %+v", cfg)
	}
}

func TestLoadValidatesEffectiveBufferLimit(t *testing.T) {
	path := filepath.Join(t.TempDir(), "agent.json")
	raw := []byte(`{"chunk_max_bytes": 5242880, "buffer_bytes": 2097152}`)
	if err := os.WriteFile(path, raw, 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("NV_AGENT_BUFFER_BYTES", "")
	t.Setenv("NV_AGENT_CHUNK_MAX_BYTES", "")
	if _, err := Load(path); err == nil || !strings.Contains(err.Error(), "buffer_bytes (2097152) must be at least chunk_max_bytes (5242880)") {
		t.Fatalf("expected a buffer and chunk size validation error, got %v", err)
	}

	t.Setenv("NV_AGENT_BUFFER_BYTES", "5242880")
	if _, err := Load(path); err != nil {
		t.Fatalf("equal effective buffer and chunk limits must validate: %v", err)
	}

	t.Setenv("NV_AGENT_CHUNK_MAX_BYTES", "6291456")
	if _, err := Load(path); err == nil || !strings.Contains(err.Error(), "buffer_bytes (5242880) must be at least chunk_max_bytes (6291456)") {
		t.Fatalf("expected the environment chunk limit to be validated, got %v", err)
	}
}

func TestInvalidValuesRejected(t *testing.T) {
	cases := map[string]func(*Config){
		"chunk_seconds":  func(c *Config) { c.ChunkSeconds = 0 },
		"chunk_seconds2": func(c *Config) { c.ChunkSeconds = 301 },
		"snaplen":        func(c *Config) { c.Snaplen = 1 },
		"buffer":         func(c *Config) { c.BufferBytes = 1024 },
		"retries":        func(c *Config) { c.MaxRetries = 99 },
		"concurrent":     func(c *Config) { c.MaxConcurrent = 0 },
		"heartbeat":      func(c *Config) { c.HeartbeatIntervalSeconds = 0 },
		"missed":         func(c *Config) { c.MissedPings = 0 },
		"listen":         func(c *Config) { c.ListenAddr = "" },
		"listen_port_0":  func(c *Config) { c.ListenAddr = ":0" },
		"ca":             func(c *Config) { c.CAFile = "" },
	}
	for name, mutate := range cases {
		cfg := Default()
		mutate(&cfg)
		if err := cfg.Validate(); err == nil {
			t.Errorf("%s: expected validation error", name)
		}
	}
}

func TestBrokenJSONRejected(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "agent.json")
	if err := os.WriteFile(path, []byte("{not json"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Load(path); err == nil {
		t.Fatal("expected parse error")
	}
}

func TestListenPort(t *testing.T) {
	// The self-traffic exclusion (issue #18) keys off this port.
	cases := []struct {
		addr string
		want int
	}{
		{":7600", 7600},        // the default (port-only)
		{"0.0.0.0:7600", 7600}, // host:port
		{"[::]:7600", 7600},    // ipv6 bind
		{":0", 0},              // wildcard port: not a stable identity
		{"no-port-here", 0},    // unparsable: no exclusion, not a guess
		{"", 0},                // invalid config (Validate rejects it anyway)
	}
	for _, tc := range cases {
		cfg := Default()
		cfg.ListenAddr = tc.addr
		if got := cfg.ListenPort(); got != tc.want {
			t.Errorf("ListenPort(%q) = %d, want %d", tc.addr, got, tc.want)
		}
	}
}

func TestValidateListenAddrPort(t *testing.T) {
	// Issue #18 follow-up: the listen port must be a NUMBER in [1,65535].
	// Every rejected form below BINDS successfully at net.Listen (verified
	// empirically) but leaves the agent unable to identify its own listen
	// port - the #18 self-traffic exclusion would silently vanish on a
	// running agent, and an ephemeral port gives NV nothing to dial.
	rejected := []string{
		":0",           // explicit ephemeral port (the reviewed case)
		"192.0.2.10:0", // same, with a host part
		"[::]:0",       // same, IPv6 bind
		"127.0.0.1:",   // empty port string resolves to port 0
		":",            // same
		":http",        // service-name port: binds 80, agent cannot know it
		":-1",          // negative port
		":70000",       // out of range
	}
	for _, addr := range rejected {
		cfg := Default()
		cfg.ListenAddr = addr
		err := cfg.Validate()
		if err == nil {
			t.Errorf("Validate(%q) must reject the listen_addr", addr)
		} else if !strings.Contains(err.Error(), "listen_addr port must be numeric") {
			t.Errorf("Validate(%q) error must state the port rule, got: %v", addr, err)
		}
	}
	accepted := []string{
		":7600",            // the default
		":65535",           // a valid high port
		"192.0.2.10:65535", // host:port, high port
		"[::]:7600",        // IPv6 bind
		// Genuinely unparsable addresses are NOT this check's business:
		// they never bind (net.Listen rejects them) and fail at listener
		// startup - the documented boundary of the disabled-exclusion path.
		":0:extra",
		"no-port-here",
	}
	for _, addr := range accepted {
		cfg := Default()
		cfg.ListenAddr = addr
		if err := cfg.Validate(); err != nil {
			t.Errorf("Validate(%q) must pass: %v", addr, err)
		}
	}
}
