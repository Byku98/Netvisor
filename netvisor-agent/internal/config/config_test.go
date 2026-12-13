package config

import (
	"os"
	"path/filepath"
	"testing"
)

func TestDefaultsValidate(t *testing.T) {
	cfg := Default()
	if err := cfg.Validate(); err != nil {
		t.Fatalf("defaults must validate: %v", err)
	}
	if cfg.ChunkSeconds != 5 || cfg.BufferBytes != 2<<20 || cfg.MaxRetries != 4 {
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
	if cfg.BufferBytes != 2<<20 {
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
