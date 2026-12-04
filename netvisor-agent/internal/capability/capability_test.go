package capability

import (
	"reflect"
	"strings"
	"testing"
	"testing/fstest"
)

const procTCPFixture = `  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000:01BB 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 12345 1 0000000000000000 100 0 0 10 0
   1: 0100007F:0F27 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 12346 1 0000000000000000 100 0 0 10 0
   2: 0100007F:0F27 0100007F:9C40 01 00000000:00000000 00:00000000 00000000     0        0 0 1 0000000000000000 100 0 0 10 0
   3: 00000000:0016 00000000:0000 06 00000000:00000000 00:00000000 00000000     0        0 12347 1 0000000000000000 100 0 0 10 0
`

// 0x01BB = 443, 0x0F27 = 3879, 0x0016 = 22 (state 06 = not listening).
func TestParseProcNetTCP(t *testing.T) {
	ls, err := ParseProcNetListeners(strings.NewReader(procTCPFixture), "tcp")
	if err != nil {
		t.Fatal(err)
	}
	want := []Listener{{Proto: "tcp", Port: 443}, {Proto: "tcp", Port: 3879}}
	if !reflect.DeepEqual(ls, want) {
		t.Fatalf("got %+v want %+v", ls, want)
	}
}

func TestParseProcNetUDP(t *testing.T) {
	fixture := `  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000:007B 00000000:0000 07 00000000:00000000 00:00000000 00000000     0        0 999 1 0000000000000000 100 0 0 10 0
   1: 00000000:0000 00000000:0000 07 00000000:00000000 00:00000000 00000000     0        0 998 1 0000000000000000 100 0 0 10 0
`
	ls, err := ParseProcNetListeners(strings.NewReader(fixture), "udp")
	if err != nil {
		t.Fatal(err)
	}
	// Port 0 (unbound/autobind socket) must be filtered from the sheet.
	if len(ls) != 1 || ls[0].Port != 123 || ls[0].Proto != "udp" {
		t.Fatalf("udp parse wrong (port-0 entry must be dropped): %+v", ls)
	}
}

func TestParseProcNetRejectsBadProto(t *testing.T) {
	if _, err := ParseProcNetListeners(strings.NewReader(""), "icmp"); err == nil {
		t.Fatal("bad proto must be rejected")
	}
}

func TestParseSysfsInterfaces(t *testing.T) {
	fsys := fstest.MapFS{
		"eth0/ifindex":   {Data: []byte("2\n")},
		"eth0/mtu":       {Data: []byte("1500\n")},
		"eth0/operstate": {Data: []byte("up\n")},
		"lo/ifindex":     {Data: []byte("1\n")},
		"lo/mtu":         {Data: []byte("65536\n")},
		"lo/operstate":   {Data: []byte("unknown\n")},
		"ens3/ifindex":   {Data: []byte("3")},
		"ens3/mtu":       {Data: []byte("9000")},
		// ens3 has no operstate file -> defaults to "unknown"
	}
	ifs, err := ParseSysfsInterfaces(fsys)
	if err != nil {
		t.Fatal(err)
	}
	if len(ifs) != 3 {
		t.Fatalf("want 3 interfaces, got %d", len(ifs))
	}
	byName := map[string]Interface{}
	for _, i := range ifs {
		byName[i.Name] = i
	}
	eth0 := byName["eth0"]
	if eth0.Ifindex != 2 || eth0.MTU != 1500 || eth0.OperState != "up" {
		t.Fatalf("eth0 parsed wrong: %+v", eth0)
	}
	lo := byName["lo"]
	if lo.MTU != 65536 {
		t.Fatalf("lo MTU wrong: %+v", lo)
	}
	ens3 := byName["ens3"]
	if ens3.OperState != "unknown" {
		t.Fatalf("missing operstate must default: %+v", ens3)
	}
	// Sorted by name.
	if ifs[0].Name != "ens3" || ifs[1].Name != "eth0" || ifs[2].Name != "lo" {
		t.Fatalf("interfaces must be sorted: %v", ifs)
	}
}
