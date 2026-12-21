"""Computed new-hosts window filter shared by BOTH packet engines (issue #91).

The `new_hosts_window_s=` query param is implemented as a COMPUTED frame-set
filter, the same architecture as the `analysis=` filters (issue #43):

- A host is any packet endpoint (IPv4 or IPv6 address, ARP protocol address,
  broadcast/multicast address included — whatever the parser puts into
  `src_ip` / `dst_ip`).
- `first_seen[host]` is the minimum packet timestamp over every packet in
  which the host appears as an endpoint. With non-monotonic capture
  timestamps the earliest timestamp wins, matching the "first-seen in the
  capture" definition.
- A host is `new` for W seconds after its first packet: a packet matches when
  AT LEAST ONE endpoint satisfies
  `packet.timestamp - first_seen[endpoint] <= W` (inclusive boundary). Late
  joiners anywhere in the capture are caught; a capture that starts
  mid-conversation simply first-sees all hosts at their first captured
  packet (expected by this definition).
- W must be a finite positive number of seconds. Absent/empty input means no
  filtering; anything else raises ValueError (the routes turn that into a
  400, same convention as the flag/analysis classifiers).

One Python detector produces the matching 1-based frame numbers from the
parsed packet list; the scapy engine applies the precomputed set and the
tshark engine filters with an explicit `frame.number` clause derived from
the same set — parity holds by construction.
"""

import math

from src.services.parser import RawPacket


def parse_new_hosts_window(value: str | float | int | None) -> float | None:
    """Parse/validate the new_hosts_window_s param (shared classifier).

    None/empty/whitespace -> None (no filtering). A finite positive number
    of seconds -> float. Non-numeric, non-finite, zero or negative input
    raises ValueError naming the constraint; the routes turn that into a
    400 (same convention as parse_flag_filter / parse_analysis_filter).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(
            f"Invalid new_hosts_window_s: {value!r}. "
            "Must be a positive number of seconds"
        )
    if isinstance(value, str):
        clean = value.strip()
        if not clean:
            return None
        try:
            number = float(clean)
        except ValueError:
            raise ValueError(
                f"Invalid new_hosts_window_s: {value!r}. "
                "Must be a positive number of seconds"
            ) from None
    else:
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(
                f"Invalid new_hosts_window_s: {value!r}. "
                "Must be a positive number of seconds"
            ) from None
    if not math.isfinite(number) or number <= 0:
        raise ValueError(
            f"Invalid new_hosts_window_s: {value!r}. "
            "Must be a positive number of seconds"
        )
    return number


def compute_first_seen(packets: list[RawPacket]) -> dict[str, float]:
    """Map each endpoint host -> its first-seen timestamp (minimum)."""
    first: dict[str, float] = {}
    for p in packets:
        for host in (p.src_ip, p.dst_ip):
            if not host:
                continue
            prev = first.get(host)
            if prev is None or p.timestamp < prev:
                first[host] = p.timestamp
    return first


def match_new_host_frames(
    packets: list[RawPacket],
    window_s: float,
    first_seen: dict[str, float] | None = None,
) -> set[int]:
    """1-based frame numbers where at least one endpoint is still new.

    Matches when `packet.timestamp - first_seen[endpoint] <= window_s` for
    the source or the destination host (inclusive boundary). `first_seen`
    may be passed in from the parse cache; computed from `packets` when
    omitted.
    """
    if first_seen is None:
        first_seen = compute_first_seen(packets)
    frames: set[int] = set()
    for p in packets:
        for host in (p.src_ip, p.dst_ip):
            if not host:
                continue
            seen = first_seen.get(host)
            if seen is None:
                continue
            if p.timestamp - seen <= window_s:
                frames.add(p.index + 1)
                break
    return frames
