"""Shared computed frame-set filters for BOTH packet engines.

Filters that need cross-packet Python logic (issue #43 `analysis=`,
issue #91 `new_hosts_window_s=`) produce one 1-based frame-number set from
the parsed packet list. tshark applies it through an explicit
`frame.number` clause (tshark.build_display_filter `frame_numbers`), scapy
through the same precomputed set — parity by construction.

Different computed filters AND together (set intersection), matching the
cross-type filter rule (different filter types AND).
"""

from src.services.new_hosts import match_new_host_frames, parse_new_hosts_window
from src.services.parser import RawPacket
from src.services.tcp_analysis import match_analysis_frames, parse_analysis_filter


def compute_filtered_frames(
    packets: list[RawPacket],
    *,
    analysis: str | None = None,
    new_hosts_window_s: float | str | None = None,
    first_seen: dict[str, float] | None = None,
) -> set[int] | None:
    """Combined computed frame set; None when no computed filter is set."""
    frames: set[int] | None = None
    names = parse_analysis_filter(analysis)
    if names:
        frames = match_analysis_frames(packets, names)
    window = parse_new_hosts_window(new_hosts_window_s)
    if window is not None:
        new_frames = match_new_host_frames(packets, window, first_seen)
        frames = new_frames if frames is None else (frames & new_frames)
    return frames
