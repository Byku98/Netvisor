package signature

import (
	"crypto/ed25519"
	"testing"

	"github.com/Byku98/NetVisor/netvisor-agent/internal/protocol"
)

func testPayload() protocol.MissionPayload {
	return protocol.MissionPayload{
		MissionID:    "11111111-2222-3333-4444-555555555555",
		Host:         "host-a",
		Owner:        "alice",
		Reason:       "investigate prometheus scrape path",
		Interfaces:   []string{"eth0", "ens3"},
		Filter:       protocol.Filter{Proto: "tcp", Ports: []int{443, 9090}, Hosts: []string{"10.0.0.5"}},
		WindowStart:  "2026-12-02T10:00:00Z",
		WindowEnd:    "2026-12-02T10:05:00Z",
		MaxBytes:     104857600,
		ChunkSeconds: 5,
		IssuedAt:     "2026-12-02T09:59:00Z",
	}
}

// The canonical encoding is PART of the protocol (PROTOCOL.md §5); this
// literal pins the exact byte layout for Branch 2.
const expectedCanonical = `{"mission_id":"11111111-2222-3333-4444-555555555555","host":"host-a","owner":"alice","reason":"investigate prometheus scrape path","interfaces":["eth0","ens3"],"filter":{"proto":"tcp","ports":[443,9090],"hosts":["10.0.0.5"]},"window_start":"2026-12-02T10:00:00Z","window_end":"2026-12-02T10:05:00Z","max_bytes":104857600,"chunk_seconds":5,"issued_at":"2026-12-02T09:59:00Z"}`

func TestCanonicalizationDeterministicAndPinned(t *testing.T) {
	p := testPayload()
	a, err := Canonicalize(p)
	if err != nil {
		t.Fatal(err)
	}
	b, err := Canonicalize(p)
	if err != nil {
		t.Fatal(err)
	}
	if string(a) != string(b) {
		t.Fatal("canonicalization not deterministic")
	}
	if string(a) != expectedCanonical {
		t.Fatalf("canonical form drifted!\n got: %s\nwant: %s", a, expectedCanonical)
	}
}

func TestSignVerifyHappyPath(t *testing.T) {
	pub, priv, err := ed25519.GenerateKey(nil)
	if err != nil {
		t.Fatal(err)
	}
	p := testPayload()
	sig, err := Sign(priv, p)
	if err != nil {
		t.Fatal(err)
	}
	if err := Verify(pub, p, sig); err != nil {
		t.Fatalf("happy path must verify: %v", err)
	}
}

func TestTamperedPayloadRejected(t *testing.T) {
	pub, priv, _ := ed25519.GenerateKey(nil)
	p := testPayload()
	sig, _ := Sign(priv, p)

	p.Reason = "tampered reason"
	if err := Verify(pub, p, sig); err == nil {
		t.Fatal("tampered payload must be rejected")
	}

	p2 := testPayload()
	p2.Filter.Ports = []int{22} // swapped to a non-approved port
	if err := Verify(pub, p2, sig); err == nil {
		t.Fatal("swapped filter must be rejected")
	}
}

func TestWrongKeyRejected(t *testing.T) {
	_, privA, _ := ed25519.GenerateKey(nil)
	pubB, _, _ := ed25519.GenerateKey(nil)
	p := testPayload()
	sig, _ := Sign(privA, p)
	if err := Verify(pubB, p, sig); err == nil {
		t.Fatal("signature from another key must be rejected")
	}
}

func TestGarbageSignatureRejected(t *testing.T) {
	pub, _, _ := ed25519.GenerateKey(nil)
	if err := Verify(pub, testPayload(), "not-base64!!!"); err == nil {
		t.Fatal("garbage signature must be rejected")
	}
	if err := Verify(pub, testPayload(), "AAAA"); err == nil {
		t.Fatal("truncated signature must be rejected")
	}
}

func TestParsePublicKeyFormats(t *testing.T) {
	pub, _, _ := ed25519.GenerateKey(nil)
	b64 := base64Encode(pub)
	hexStr := hexEncode(pub)
	fromB64, err := ParsePublicKey([]byte(b64 + "\n"))
	if err != nil {
		t.Fatalf("base64: %v", err)
	}
	fromHex, err := ParsePublicKey([]byte(hexStr))
	if err != nil {
		t.Fatalf("hex: %v", err)
	}
	if string(fromB64) != string(pub) || string(fromHex) != string(pub) {
		t.Fatal("parsed keys must equal the original")
	}
	if _, err := ParsePublicKey([]byte("nope")); err == nil {
		t.Fatal("garbage must be rejected")
	}
}
