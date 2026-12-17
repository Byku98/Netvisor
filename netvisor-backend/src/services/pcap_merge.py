"""Chronological PCAP merge for multi-file uploads.

Primary path: mergecap (ships with Wireshark, next to tshark) — its
default merge mode orders packets chronologically by frame timestamp.
Fallback path (shared hosting without Wireshark): a STREAMING k-way
chronological merge — scapy PcapReaders over all inputs are merged by
frame timestamp with heapq.merge and written packet-by-packet to a
pcapng via PcapNgWriter. No full packet list is ever held (one packet
per input file, issue #17): the previous sort-all-packets fallback
materialized every frame of the merged capture in RAM, which OOM-killed
the finalize pod on large multi-host missions.

Parity requirement: both paths must produce the SAME packet sequence
(order + counts) for the same inputs — verified by tests. The streaming
merge is a STABLE chronological merge (ties keep file order, then
intra-file order — the same tie-break Python's stable sort gave the old
fallback), so its output sequence is unchanged from the sort-based
fallback it replaces.
"""

import heapq
import shutil
import subprocess
from pathlib import Path

from src.config import settings
from src.logging import get_logger

log = get_logger("pcap_merge")

# Common mergecap installation paths on Windows (next to tshark.exe)
_WINDOWS_MERGECAP_PATHS = [
    Path(r"C:\Program Files\Wireshark\mergecap.exe"),
    Path(r"C:\Program Files (x86)\Wireshark\mergecap.exe"),
]

_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_mergecap() -> str | None:
    """Locate the mergecap executable; None when unavailable.

    Search order: NETVISOR_MERGECAP_PATH (explicit deployment override),
    then PATH (shutil.which), then common Windows install locations
    (same layout as the tshark finder in services/tshark.py).
    """
    explicit = settings.mergecap_path.strip()
    if explicit:
        return explicit
    found = shutil.which("mergecap")
    if found:
        return found
    for p in _WINDOWS_MERGECAP_PATHS:
        if p.exists():
            log.info("mergecap found at non-PATH location: %s", p)
            return str(p)
    return None


def merge_pcaps(input_paths: list[Path], output_path: Path) -> str:
    """Merge capture files chronologically into output_path (pcapng).

    Returns the method used: "mergecap" or "scapy". Raises RuntimeError
    when both paths fail.
    """
    mergecap = find_mergecap()
    if mergecap:
        try:
            _merge_with_mergecap(mergecap, input_paths, output_path)
            return "mergecap"
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            # Fall through to scapy — shared hosting may have a broken
            # mergecap; the upload must not fail because of it.
            log.warning("mergecap merge failed (%s); falling back to scapy", e)
    _merge_with_scapy(input_paths, output_path)
    return "scapy"


def _merge_with_mergecap(
    mergecap: str, input_paths: list[Path], output_path: Path
) -> None:
    """mergecap -w out.pcapng in1 in2 ... (default = chronological merge)."""
    cmd = [mergecap, "-w", str(output_path), *[str(p) for p in input_paths]]
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        creationflags=_no_window,
    )
    if result.returncode != 0:
        raise RuntimeError(f"mergecap error: {result.stderr.strip()}")


def _merge_with_scapy(input_paths: list[Path], output_path: Path) -> None:
    """Streaming k-way chronological merge (no mergecap available).

    One PcapReader per input, merged by frame timestamp with
    heapq.merge and written straight to the pcapng output — peak RAM is
    ONE packet per input file, independent of capture size (issue #17;
    the previous fallback sorted a list of every packet).

    Stability: heapq.merge yields equal-timestamp packets from the
    earlier inputs first, preserving intra-file order — identical to the
    stable sort the old fallback used, so the output sequence is exactly
    what the sort-based fallback produced.
    """
    from scapy.all import PcapNgWriter, PcapReader

    readers = []
    try:
        for path in input_paths:
            readers.append(PcapReader(str(path)))
        writer = PcapNgWriter(str(output_path))
        try:
            for pkt in heapq.merge(*readers, key=lambda p: float(p.time)):
                writer.write(pkt)
        finally:
            writer.close()
    except Exception:
        # The old fallback only opened the writer after every packet was
        # in memory, so a failure left NO output file; keep that contract
        # (callers clean temps, but never re-read a partial merge).
        output_path.unlink(missing_ok=True)
        raise
    finally:
        for reader in readers:
            reader.close()
