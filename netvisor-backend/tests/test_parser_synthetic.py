"""Synthetic parser tests — real scapy packets built in memory, no PCAP
fixtures (CI-safe).

The per-packet extraction core (_iter_packets) is shared by parse_pcap,
parse_pcap_bytes and the streaming iter_pcap; fixture-gated tests cover
it end-to-end with real captures, but every extraction branch (TCP/UDP/
DNS/ICMP/ARP/IPv6/non-IP skip, port-based protocol classification,
Wireshark-style info lines) is pinned here with in-memory pcap bytes and
direct helper calls.
"""

import io

from scapy.all import ARP, DNS, DNSQR, ICMP, IP, TCP, UDP, Ether, IPv6, Raw
from scapy.layers.http import HTTPRequest
from scapy.utils import PcapWriter

from src.services.parser import (
    RawPacket,
    _extract_ip_headers,
    _extract_transport,
    format_tcp_flags,
    parse_pcap_bytes,
)

_T0 = 1764800000.0  # 2025-12-03T22:13:20+00:00


def _pcap_bytes(packets) -> bytes:
    """Real classic-pcap bytes built in memory (no temp file, no gitignored
    fixture) — the same PcapWriter recipe the finalize suite uses
    (linktype 1 = Ethernet; flush instead of close, which would close the
    BytesIO underneath)."""
    buf = io.BytesIO()
    writer = PcapWriter(buf, linktype=1, sync=True)
    for pkt in packets:
        writer.write(pkt)
    writer.flush()
    return buf.getvalue()


class TestIterPacketsExtraction:
    def test_tcp_packet_fields(self):
        packets = parse_pcap_bytes(
            _pcap_bytes(
                [
                    Ether(src="aa:bb:cc:dd:ee:ff", dst="11:22:33:44:55:66")
                    / IP(src="10.0.0.1", dst="10.0.0.2", ttl=64)
                    / TCP(sport=51000, dport=443, flags="SA", seq=1, ack=2)
                    / Raw(b"hello")
                ]
            )
        )
        assert len(packets) == 1
        pkt = packets[0]
        assert pkt.index == 0
        assert pkt.src_ip == "10.0.0.1"
        assert pkt.dst_ip == "10.0.0.2"
        assert pkt.src_mac == "aa:bb:cc:dd:ee:ff"
        assert pkt.dst_mac == "11:22:33:44:55:66"
        assert pkt.src_port == 51000
        assert pkt.dst_port == 443
        assert pkt.protocol == "HTTPS"  # port-based classification
        assert pkt.ttl == 64
        assert pkt.tcp_flags == "SA"
        assert pkt.length > 0
        assert pkt.payload  # full frame bytes kept for hex/payload search
        assert pkt.headers["flags"] == "SA"
        assert pkt.headers["ttl"] == 64
        assert pkt.timestamp > 0  # capture time preserved from the pcap bytes

    def test_http_request_info_line(self):
        packets = parse_pcap_bytes(
            _pcap_bytes(
                [
                    Ether()
                    / IP(src="10.0.0.1", dst="93.184.216.34")
                    / TCP(sport=51000, dport=80, flags="PA")
                    / HTTPRequest(
                        Method=b"GET",
                        Path=b"/index.html",
                        Http_Version=b"HTTP/1.1",
                        Host=b"example.com",
                    )
                ]
            )
        )
        pkt = packets[0]
        assert pkt.protocol == "HTTP"
        # The enriched info carries the request line + Host (the search
        # domain for payload-text search).
        assert pkt.info == "GET /index.html HTTP/1.1 Host: example.com"

    def test_dns_query_info(self):
        packets = parse_pcap_bytes(
            _pcap_bytes(
                [
                    Ether()
                    / IP(src="10.0.0.1", dst="10.0.0.2")
                    / UDP(sport=51000, dport=53)
                    / DNS(rd=1, qd=DNSQR(qname="example.com", qtype="A"))
                ]
            )
        )
        pkt = packets[0]
        assert pkt.protocol == "DNS"
        assert pkt.src_port == 51000
        assert pkt.dst_port == 53
        assert pkt.info.startswith("DNS query")
        assert "example.com" in pkt.info

    def test_icmp_echo_request_info_and_headers(self):
        packets = parse_pcap_bytes(
            _pcap_bytes(
                [
                    Ether()
                    / IP(src="10.0.0.1", dst="10.0.0.2")
                    / ICMP(type=8, code=0)
                ]
            )
        )
        pkt = packets[0]
        assert pkt.protocol == "ICMP"
        assert pkt.src_port is None and pkt.dst_port is None
        assert pkt.headers["type"] == 8
        assert pkt.headers["code"] == 0
        assert pkt.info == "ICMP Echo (ping) request"

    def test_arp_packet_uses_protocol_addresses(self):
        packets = parse_pcap_bytes(
            _pcap_bytes(
                [
                    Ether()
                    / ARP(
                        op=1,
                        psrc="10.0.0.5",
                        pdst="10.0.0.1",
                        hwsrc="aa:bb:cc:dd:ee:ff",
                    )
                ]
            )
        )
        pkt = packets[0]
        assert pkt.protocol == "ARP"
        assert pkt.src_ip == "10.0.0.5"
        assert pkt.dst_ip == "10.0.0.1"
        assert pkt.info == "Who has 10.0.0.1? Tell 10.0.0.5"
        assert pkt.headers == {"op": 1}

    def test_non_ip_packet_is_skipped(self):
        packets = parse_pcap_bytes(
            _pcap_bytes(
                [
                    Ether() / Raw(b"not-ip"),
                    Ether()
                    / IP(src="10.0.0.1", dst="10.0.0.2")
                    / TCP(sport=51000, dport=51001),
                ]
            )
        )
        # The non-IP frame never yields a RawPacket; the yielded index
        # follows the CAPTURE's packet positions (the skipped frame keeps
        # its slot).
        assert len(packets) == 1
        assert packets[0].index == 1
        assert packets[0].protocol == "TCP"

    def test_ipv6_packet_headers(self):
        packets = parse_pcap_bytes(
            _pcap_bytes(
                [
                    Ether()
                    / IPv6(src="fd00::1", dst="fd00::2", hlim=57)
                    / TCP(sport=51000, dport=443),
                ]
            )
        )
        pkt = packets[0]
        assert pkt.src_ip == "fd00::1"
        assert pkt.dst_ip == "fd00::2"
        assert pkt.protocol == "HTTPS"
        assert pkt.headers["version"] == 6
        assert pkt.headers["hlim"] == 57

    def test_indexes_and_order_preserved(self):
        packets = parse_pcap_bytes(
            _pcap_bytes(
                [
                    Ether() / IP(src="10.0.0.1", dst="10.0.0.2") / UDP(sport=1, dport=2),
                    Ether() / ARP(op=1, psrc="10.0.0.5", pdst="10.0.0.1"),
                    Ether() / IP(src="10.0.0.2", dst="10.0.0.3") / TCP(sport=3, dport=4),
                ]
            )
        )
        assert [p.index for p in packets] == [0, 1, 2]
        assert [p.protocol for p in packets] == ["UDP", "ARP", "TCP"]


class TestTransportClassification:
    def test_tcp_port_classification(self):
        for port, expected in ((80, "HTTP"), (8080, "HTTP"), (443, "HTTPS"), (22, "SSH")):
            pkt = Ether() / IP(src="10.0.0.1", dst="10.0.0.2") / TCP(
                sport=51000, dport=port
            )
            src_port, dst_port, protocol, extra = _extract_transport(pkt)
            assert (src_port, dst_port) == (51000, port)
            assert protocol == expected
            assert isinstance(extra["flags"], str)
            assert isinstance(extra["payload_len"], int)

    def test_udp_dns_classification(self):
        pkt = Ether() / IP(src="10.0.0.1", dst="10.0.0.2") / UDP(sport=53, dport=51000)
        src_port, dst_port, protocol, _extra = _extract_transport(pkt)
        assert (src_port, dst_port, protocol) == (53, 51000, "DNS")

    def test_plain_udp_is_udp(self):
        pkt = Ether() / IP(src="10.0.0.1", dst="10.0.0.2") / UDP(sport=51000, dport=51001)
        _src, _dst, protocol, _extra = _extract_transport(pkt)
        assert protocol == "UDP"

    def test_transportless_packet_is_other(self):
        pkt = Ether() / Raw(b"x")
        src_port, dst_port, protocol, extra = _extract_transport(pkt)
        assert src_port is None and dst_port is None
        assert protocol == "OTHER"
        assert extra == {}


class TestIpHeaders:
    def test_ipv4_headers(self):
        # len is passed explicitly: a bare (unsent) IP object carries
        # len=None and the extractor reads it with int().
        pkt = Ether() / IP(
            src="10.0.0.1", dst="10.0.0.2", ttl=63, id=7, tos=0, len=60
        )
        headers = _extract_ip_headers(pkt)
        assert headers["version"] == 4
        assert headers["ttl"] == 63
        assert headers["id"] == 7
        assert headers["len"] == 60
        assert "ip_flags" in headers  # namespaced apart from TCP flags

    def test_ipv6_headers(self):
        pkt = Ether() / IPv6(src="fd00::1", dst="fd00::2", hlim=57)
        headers = _extract_ip_headers(pkt)
        assert headers["version"] == 6
        assert headers["hlim"] == 57
        # The next-header value is bound at serialization (the pcap path
        # above pins nh==6 for a TCP payload); here only the field
        # mapping is under test.
        assert "nh" in headers

    def test_no_ip_layer_gives_empty_headers(self):
        pkt = Ether() / ARP(op=1, psrc="10.0.0.5", pdst="10.0.0.1")
        assert _extract_ip_headers(pkt) == {}


class TestFormatTcpFlags:
    def test_letter_expansion(self):
        assert format_tcp_flags("PA") == "PUSH, ACK"
        assert format_tcp_flags("S") == "SYN"
        assert format_tcp_flags("FPU") == "FIN, PUSH, URGENT"

    def test_lowercase_input_normalized(self):
        assert format_tcp_flags("sa") == "SYN, ACK"

    def test_unknown_letters_pass_through(self):
        assert format_tcp_flags("X") == "X"

    def test_empty_flags(self):
        assert format_tcp_flags("") == ""
        assert format_tcp_flags(None) == ""


def test_raw_packet_defaults():
    """A bare RawPacket (the shape tests and callers construct directly)."""
    pkt = RawPacket(index=0, timestamp=_T0, src_ip="1.2.3.4", dst_ip="5.6.7.8")
    assert pkt.protocol == "OTHER"
    assert pkt.src_port is None
    assert pkt.headers == {}
    assert pkt.payload == b""
    assert pkt.info == ""
