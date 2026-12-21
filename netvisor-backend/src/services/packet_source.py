"""Packet source dispatcher — tshark (preferred) or scapy fallback.

Auto-selects based on tshark availability; overridable via the
NETVISOR_PACKET_SOURCE env var ("tshark" | "scapy").

All functions accept the STRUCTURED filter params (not a tshark display
filter string) so both backends can apply them natively.
"""

import os
from pathlib import Path

from src.logging import get_logger
from src.services import scapy_packets
from src.services.computed_frames import compute_filtered_frames
from src.services.new_hosts import parse_new_hosts_window
from src.services.tcp_analysis import parse_analysis_filter
from src.services.tshark import check_tshark_available

log = get_logger("packet_source")


def get_mode() -> str:
    """Active packet source: "tshark" or "scapy"."""
    from src.config import settings
    # Real env var wins (panel/CI), then settings (picks up .env), then auto
    forced = os.environ.get("NETVISOR_PACKET_SOURCE", "").strip().lower()
    if not forced:
        forced = settings.packet_source.strip().lower()
    if forced in ("tshark", "scapy"):
        return forced
    return "tshark" if check_tshark_available() else "scapy"


def _computed_frame_numbers(pcap_path: Path, params: dict) -> set[int] | None:
    """Computed frame-number set for the analysis= and new_hosts_window_s=
    params on the tshark path (issues #43/#91).

    None = no computed filtering. The shared Python detectors run over the
    cached parse so tshark filters the exact same frame set the scapy engine
    returns; both computed filters AND together (intersection).
    """
    analysis = params.get("analysis")
    window = params.get("new_hosts_window_s")
    if not parse_analysis_filter(analysis) and parse_new_hosts_window(window) is None:
        return None
    packets = scapy_packets.get_cached_packets(pcap_path)
    first_seen = scapy_packets.get_cached_host_first_seen(pcap_path)
    return compute_filtered_frames(
        packets,
        analysis=analysis,
        new_hosts_window_s=window,
        first_seen=first_seen,
    )


def filter_packets(pcap_path: Path, **params) -> dict:
    mode = get_mode()
    if mode == "tshark":
        from src.services.tshark import build_display_filter
        from src.services.tshark import filter_packets as tshark_filter
        frame_numbers = _computed_frame_numbers(pcap_path, params)
        display_filter = build_display_filter(
            protocol=params.get("protocol"),
            protocol_exclude=params.get("protocol_exclude"),
            port=params.get("port"),
            src_port=params.get("src_port"),
            dst_port=params.get("dst_port"),
            src_ip=params.get("src_ip"),
            dst_ip=params.get("dst_ip"),
            stream=params.get("stream"),
            ip=params.get("ip"),
            ip_direction=params.get("ip_direction", "any"),
            subnet=params.get("subnet"),
            subnet_scope=params.get("subnet_scope", "all"),
            search=params.get("search"),
            syn_only=bool(params.get("syn_only", False)),
            rst_only=bool(params.get("rst_only", False)),
            flags=params.get("flags"),
            time_from=params.get("time_from"),
            time_to=params.get("time_to"),
            frame_numbers=frame_numbers,
        )
        result = tshark_filter(
            pcap_path,
            display_filter=display_filter,
            page=params.get("page", 1),
            page_size=params.get("page_size", 50),
        )
    else:
        result = scapy_packets.filter_packets(pcap_path, **params)
    result["source"] = mode
    return result


def get_packet_detail(pcap_path: Path, packet_index: int) -> dict:
    mode = get_mode()
    if mode == "tshark":
        from src.services.tshark import get_packet_detail as tshark_detail
        result = tshark_detail(pcap_path, packet_index)
    else:
        result = scapy_packets.get_packet_detail(pcap_path, packet_index)
    result["source"] = mode
    return result


def get_stream_endpoints(pcap_path: Path, stream: int) -> dict:
    if get_mode() == "tshark":
        from src.services.tshark import get_stream_endpoints as tshark_eps
        return tshark_eps(pcap_path, stream)
    return scapy_packets.get_stream_endpoints(pcap_path, stream)


def get_filter_endpoints(pcap_path: Path, **params) -> dict:
    if get_mode() == "tshark":
        from src.services.tshark import build_display_filter
        from src.services.tshark import get_filter_endpoints as tshark_eps
        frame_numbers = _computed_frame_numbers(pcap_path, params)
        display_filter = build_display_filter(
            protocol=params.get("protocol"),
            protocol_exclude=params.get("protocol_exclude"),
            port=params.get("port"),
            src_port=params.get("src_port"),
            dst_port=params.get("dst_port"),
            src_ip=params.get("src_ip"),
            dst_ip=params.get("dst_ip"),
            stream=params.get("stream"),
            ip=params.get("ip"),
            ip_direction=params.get("ip_direction", "any"),
            subnet=params.get("subnet"),
            subnet_scope=params.get("subnet_scope", "all"),
            search=params.get("search"),
            syn_only=bool(params.get("syn_only", False)),
            rst_only=bool(params.get("rst_only", False)),
            flags=params.get("flags"),
            time_from=params.get("time_from"),
            time_to=params.get("time_to"),
            frame_numbers=frame_numbers,
        )
        return tshark_eps(pcap_path, display_filter)
    return scapy_packets.get_filter_endpoints(pcap_path, **params)
