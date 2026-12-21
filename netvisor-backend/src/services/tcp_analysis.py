"""Computed TCP analysis filters shared by BOTH packet engines (issue #43).

The `analysis=` query param is implemented as a COMPUTED frame-set filter:
one Python detector runs over the parsed packet list and produces matching
1-based frame numbers. The tshark engine filters with an explicit
`frame.number` clause derived from that set, the scapy engine with the same
precomputed set — so both engines apply identical semantics by
construction. tshark's `tcp.analysis.*` fields are deliberately NOT mirrored
here; they are only used as a test oracle on the synthetic parity fixture
(see tests/test_packet_parity.py).
"""

from src.services.parser import RawPacket

# Supported analysis names — extensible comma-list, same classifier
# conventions as the TCP `flags` param. Slice A (#43) ships retransmissions.
ANALYSIS_TYPES: tuple[str, ...] = ("retransmissions",)

_MOD32 = 1 << 32
_HALF32 = 1 << 31


def parse_analysis_filter(value: str | None) -> list[str]:
    """Parse a comma-separated analysis filter string (shared classifier).

    None/empty/whitespace input means no analysis filtering ([]). Names are
    case-insensitive, order-insensitive and deduplicated. Unknown names
    raise ValueError listing the valid values — the routes turn that into a
    400 (same convention as parse_flag_filter).
    """
    if not value or not value.strip():
        return []
    names: list[str] = []
    for token in value.split(","):
        name = token.strip().lower()
        if not name:
            continue
        if name not in ANALYSIS_TYPES:
            raise ValueError(
                f"Unknown analysis filter: {name!r}. "
                f"Valid values: {', '.join(ANALYSIS_TYPES)}"
            )
        if name not in names:
            names.append(name)
    return names


def _seq_delta(a: int, b: int) -> int:
    """Signed distance a - b in 32-bit TCP sequence space (wrap-safe)."""
    d = (a - b) & 0xFFFFFFFF
    return d - _MOD32 if d >= _HALF32 else d


def _merge_range(intervals: list[tuple[int, int]], start: int, end: int) -> None:
    """Merge [start, end) into a sorted disjoint interval list in place."""
    merged: list[tuple[int, int]] = []
    inserted = False
    for s, e in intervals:
        if e < start:
            merged.append((s, e))
        elif end < s:
            if not inserted:
                merged.append((start, end))
                inserted = True
            merged.append((s, e))
        else:
            start = min(start, s)
            end = max(end, e)
    if not inserted:
        merged.append((start, end))
    intervals[:] = merged


def detect_retransmission_frames(packets: list[RawPacket]) -> set[int]:
    """1-based frame numbers of TCP retransmission segments.

    Exact semantics (shared by both engines):
    - Only TCP packets participate; grouping key is the conversation
      (canonical endpoint pair, IPv4 or IPv6) + the sender direction.
    - A segment's sequence range is
      [seq, seq + 1(SYN) + payload_len + 1(FIN)) in 32-bit sequence space.
      It is a retransmission when that non-empty range overlaps any range
      already observed in the SAME stream direction, regardless of whether
      the stream's SYN was captured. Sequence offsets are taken relative to
      the direction's first captured segment (captures spanning under
      2**31 sequence bytes per direction).
    - Zero-length segments (pure ACK, duplicate ACK, RST) carry no sequence
      range and are never retransmissions.
    - Exact duplicate payloads, SYN/SYN-ACK retransmissions, FIN
      retransmissions and partial overlaps all count; out-of-order or
      gap-filling segments with unseen sequence space do not.
    - A keep-alive probe (payload <= 1 byte at seq == highest seen end
      sequence - 1, no SYN/FIN) is excluded — Wireshark classifies it as
      TCP Keep-Alive, not a retransmission.
    """
    bases: dict[tuple, int] = {}
    seen: dict[tuple, list[tuple[int, int]]] = {}
    max_end: dict[tuple, int] = {}
    matches: set[int] = set()

    for p in packets:
        # parser._extract_transport only emits seq/flags/payload_len for TCP
        if "seq" not in p.headers or p.src_port is None or p.dst_port is None:
            continue
        flags = (p.headers.get("flags") or p.tcp_flags or "").upper()
        has_syn = "S" in flags
        has_fin = "F" in flags
        payload_len = int(p.headers.get("payload_len", 0) or 0)
        seg_len = payload_len + (1 if has_syn else 0) + (1 if has_fin else 0)
        if seg_len <= 0:
            continue

        src = (p.src_ip, p.src_port)
        dst = (p.dst_ip, p.dst_port)
        conv = (src, dst) if src <= dst else (dst, src)
        key = (conv, src)

        seq = int(p.headers["seq"]) & 0xFFFFFFFF
        base = bases.setdefault(key, seq)
        rel = _seq_delta(seq, base)
        start, end = rel, rel + seg_len

        intervals = seen.setdefault(key, [])
        overlaps = any(s < end and start < e for s, e in intervals)
        prev_end = max_end.get(key)
        is_keepalive = (
            overlaps
            and payload_len <= 1
            and not has_syn
            and not has_fin
            and prev_end is not None
            and start == prev_end - 1
        )
        if overlaps and not is_keepalive:
            matches.add(p.index + 1)

        # Record the observed sequence range and extend the highest end.
        _merge_range(intervals, start, end)
        if prev_end is None or end > prev_end:
            max_end[key] = end

    return matches


def match_analysis_frames(packets: list[RawPacket], names: list[str]) -> set[int]:
    """Frame-number set for a parsed, non-empty analysis name list.

    OR across names (same-type OR, matching the comma-list filter
    convention); only `retransmissions` exists today.
    """
    frames: set[int] = set()
    if "retransmissions" in names:
        frames |= detect_retransmission_frames(packets)
    return frames
