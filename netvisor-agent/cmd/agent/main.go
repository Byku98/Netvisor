// netvisor-agent: the NetVisor live-capture agent (Branch 1).
//
// A dumb listener (decision #11): NetVisor always initiates the mTLS
// connection; the agent accepts signed missions, captures on approved
// interfaces/ports only, streams gzip pcap chunks and heartbeats.
//
// Stdlib-only build: CGO_ENABLED=0, no third-party modules.
package main

import (
	"context"
	"crypto/tls"
	"flag"
	"fmt"
	"io"
	"net"
	"os"
	"os/signal"
	"syscall"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/agent"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/allowlist"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/audit"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/capability"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/config"
	"github.com/Byku98/NetVisor/netvisor-agent/internal/signature"
)

// version is set at build time via -ldflags.
var version = "dev"

func main() {
	cfgPath := flag.String("config", "/etc/netvisor-agent/agent.json", "path to the JSON config file")
	showVersion := flag.Bool("version", false, "print version and exit")
	flag.Parse()

	if *showVersion {
		fmt.Println("netvisor-agent", version, "protocol v1")
		return
	}

	if err := run(*cfgPath); err != nil {
		fmt.Fprintln(os.Stderr, "fatal:", err)
		os.Exit(1)
	}
}

func run(cfgPath string) error {
	cfg, err := config.Load(cfgPath)
	if err != nil {
		return err
	}

	// TLS material + identity (own cert CN = host identity).
	identity, err := agent.IdentityFromCert(&cfg)
	if err != nil {
		return err
	}
	tlsCfg, err := agent.TLSServerConfig(&cfg)
	if err != nil {
		return err
	}

	// Pinned NV mission-signing key (decision #13.2).
	pubRaw, err := os.ReadFile(cfg.NVSigningPubFile)
	if err != nil {
		return fmt.Errorf("read NV signing pubkey: %w", err)
	}
	pub, err := signature.ParsePublicKey(pubRaw)
	if err != nil {
		return fmt.Errorf("%s: %w", cfg.NVSigningPubFile, err)
	}
	verifier := signature.NewVerifier(pub)

	// Allowlist manifest (decision #13.5).
	manifest, err := allowlist.LoadManifest(cfg.ManifestPath)
	if err != nil {
		return err
	}

	// Audit: append-only local JSONL + write-through to host syslog (the
	// syslog sink is Linux-only; nil elsewhere).
	auditFile, err := os.OpenFile(cfg.AuditLogPath, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return fmt.Errorf("open audit log: %w", err)
	}
	defer auditFile.Close()
	var extra []io.Writer
	if w, err := audit.NewSyslogWriter("netvisor-agent"); err == nil && w != nil {
		extra = append(extra, w)
	}
	logger := audit.New(auditFile, extra...)
	_ = logger.Log("agent_boot", "", fmt.Sprintf("version=%s identity=%s nv_key=%s", version, identity, signature.Fingerprint(pub)))

	ag := agent.New(agent.Deps{
		Cfg:      &cfg,
		Allow:    manifest,
		Verif:    verifier,
		Identity: identity,
		Version:  version,
		Audit:    logger,
		Caps: func() capability.Sheet {
			// Passive-only capability collection (design invariant).
			sheet, err := capability.Collect(identity)
			if err != nil {
				_ = logger.Log("capability_error", "", err.Error())
				return capability.Sheet{Protocol: capability.ProtocolVersion, AgentID: identity}
			}
			return sheet
		},
		Open: agent.DefaultOpen,
	})

	raw, err := tlsListen(cfg.ListenAddr)
	if err != nil {
		return err
	}
	ln := tls.NewListener(raw, tlsCfg)

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	fmt.Fprintf(os.Stderr, "netvisor-agent %s listening on %s (host identity %q)\n", version, cfg.ListenAddr, identity)
	return ag.Run(ctx, ln)
}

func tlsListen(addr string) (net.Listener, error) {
	return net.Listen("tcp", addr)
}
