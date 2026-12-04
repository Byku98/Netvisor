// Package signature implements the NV mission signature (decision #13.2):
// ed25519 over the DETERMINISTIC canonical JSON encoding of the mission
// payload. The agent pins NV's signing public key at deploy time and
// verifies before executing anything.
//
// Canonicalization (must match PROTOCOL.md §5 exactly):
//   - encoding/json.Marshal semantics on the fixed MissionPayload struct:
//     fields in struct-declaration order, omitempty respected, no
//     whitespace, UTF-8;
//   - HTML escaping DISABLED (SetEscapeHTML(false)) so ">" and "&" in the
//     reason string are not rewritten;
//   - no trailing newline;
//   - timestamps are RFC3339 UTC strings chosen by NV; the verifier
//     re-serializes the DECODED struct, never trusting the offer's raw
//     bytes, so both sides hash identical bytes iff they agree on values.
package signature

import (
	"bytes"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
)

// Canonicalize returns the exact byte sequence the signature covers.
func Canonicalize(p protocol.MissionPayload) ([]byte, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(p); err != nil {
		return nil, err
	}
	return bytes.TrimSuffix(buf.Bytes(), []byte("\n")), nil
}

// Sign returns the base64 signature over the canonical payload.
func Sign(priv ed25519.PrivateKey, p protocol.MissionPayload) (string, error) {
	if len(priv) != ed25519.PrivateKeySize {
		return "", errors.New("invalid ed25519 private key size")
	}
	canonical, err := Canonicalize(p)
	if err != nil {
		return "", err
	}
	return base64.StdEncoding.EncodeToString(ed25519.Sign(priv, canonical)), nil
}

// Verify checks a base64 signature over the canonical payload. Any
// mismatch (wrong key, tampered field, re-serialization difference) fails.
func Verify(pub ed25519.PublicKey, p protocol.MissionPayload, sigB64 string) error {
	if len(pub) != ed25519.PublicKeySize {
		return errors.New("invalid ed25519 public key size")
	}
	sig, err := base64.StdEncoding.DecodeString(sigB64)
	if err != nil {
		return fmt.Errorf("signature is not valid base64: %w", err)
	}
	canonical, err := Canonicalize(p)
	if err != nil {
		return err
	}
	if !ed25519.Verify(pub, canonical, sig) {
		return errors.New("mission signature verification failed")
	}
	return nil
}

// Fingerprint is the hex SHA-256 of the public key (audit + key_id checks).
func Fingerprint(pub ed25519.PublicKey) string {
	sum := sha256.Sum256(pub)
	return hex.EncodeToString(sum[:])
}

// Verifier pins NV's signing public key and verifies mission offers.
type Verifier struct {
	pub ed25519.PublicKey
}

// NewVerifier builds a pinned verifier.
func NewVerifier(pub ed25519.PublicKey) *Verifier { return &Verifier{pub: pub} }

// Verify checks a mission offer against the pinned key.
func (v *Verifier) Verify(p protocol.MissionPayload, sigB64 string) error {
	return Verify(v.pub, p, sigB64)
}

// Fingerprint returns the pinned key's fingerprint (audit lines).
func (v *Verifier) Fingerprint() string { return Fingerprint(v.pub) }

// ParsePublicKey reads a raw 32-byte ed25519 public key from a file whose
// content is either standard base64 of the raw key or its 64-char hex form.
// Comments (#...) and whitespace are ignored.
func ParsePublicKey(raw []byte) (ed25519.PublicKey, error) {
	text := strings.TrimSpace(string(raw))
	for _, line := range strings.Split(text, "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		text = line
		break
	}
	if b, err := base64.StdEncoding.DecodeString(text); err == nil && len(b) == ed25519.PublicKeySize {
		return ed25519.PublicKey(b), nil
	}
	if b, err := hex.DecodeString(text); err == nil && len(b) == ed25519.PublicKeySize {
		return ed25519.PublicKey(b), nil
	}
	preview := text
	if len(preview) > 32 {
		preview = preview[:32]
	}
	return nil, fmt.Errorf("not a raw 32-byte ed25519 public key (base64 or hex): %q", preview)
}
