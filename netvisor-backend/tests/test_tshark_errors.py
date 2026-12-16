"""tshark error-branch tests — faked subprocess, CI-safe (no tshark
binary and no PCAP fixture required).

The tshark engine's subprocess failure paths (missing binary, timeouts,
non-zero exits, empty dissections, short/odd field output) run on prod
whenever tshark is absent or broken; they were previously uncovered
because exercising them needs a real failing tshark. Here
tshark_module.subprocess.run is faked with shape-dispatched outcomes.
"""

import subprocess
from pathlib import Path

import pytest

from src.services import tshark as tshark_module


def _dummy_pcap(tmp_path: Path) -> Path:
    """A file whose mere existence is all the tshark callers check
    (the subprocess itself is faked)."""
    path = tmp_path / "capture.pcapng"
    path.write_bytes(b"")
    return path


def _fake_run_factory(
    count_stdout: str = "",
    page_returncode: int = 0,
    page_stdout: str = "",
    page_stderr: str = "",
    count_error: Exception | None = None,
    page_error: Exception | None = None,
):
    """A subprocess.run stand-in dispatching on the command shape:
    `--version` probes, `-c` marks filter_packets' page fetch, anything
    else is the count pass."""
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if "--version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")
        if count_error is not None:
            raise count_error
        if "-c" in cmd:
            if page_error is not None:
                raise page_error
            return subprocess.CompletedProcess(
                cmd, page_returncode, stdout=page_stdout, stderr=page_stderr
            )
        return subprocess.CompletedProcess(cmd, 0, stdout=count_stdout, stderr="")

    return fake_run, calls


# One synthetic tshark -T fields row: 14 pipe-separated fields
# (frame.number, frame.time_epoch, ip.src, ip.dst, arp.src, arp.dst,
# tcp.srcport, tcp.dstport, udp.srcport, udp.dstport, protocol, frame.len,
# info, tcp.stream).
_ROW_TEMPLATE = '{n}|1764800000.000000000|10.0.0.1|10.0.0.2|||443|51000|||TCP|60|{info}|0'


class TestFilterPacketErrors:
    def test_missing_pcap_file_raises_file_not_found(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            tshark_module.filter_packets(tmp_path / "nope.pcapng")

    def test_count_phase_timeout_raises_timeout_error(self, tmp_path, monkeypatch):
        fake_run, _calls = _fake_run_factory(
            count_error=subprocess.TimeoutExpired(cmd="tshark", timeout=60)
        )
        monkeypatch.setattr(tshark_module.subprocess, "run", fake_run)
        with pytest.raises(TimeoutError, match="counting packets"):
            tshark_module.filter_packets(_dummy_pcap(tmp_path))

    def test_page_phase_timeout_raises_timeout_error(self, tmp_path, monkeypatch):
        fake_run, _calls = _fake_run_factory(
            count_stdout="1\n2\n",
            page_error=subprocess.TimeoutExpired(cmd="tshark", timeout=120),
        )
        monkeypatch.setattr(tshark_module.subprocess, "run", fake_run)
        with pytest.raises(TimeoutError, match="filtering packets"):
            tshark_module.filter_packets(_dummy_pcap(tmp_path))

    def test_nonzero_exit_raises_runtime_error_with_stderr(self, tmp_path, monkeypatch):
        fake_run, _calls = _fake_run_factory(
            count_stdout="1\n",
            page_returncode=2,
            page_stderr="tshark: bad display filter",
        )
        monkeypatch.setattr(tshark_module.subprocess, "run", fake_run)
        with pytest.raises(RuntimeError, match="tshark: bad display filter"):
            tshark_module.filter_packets(_dummy_pcap(tmp_path))

    def test_field_output_parsed_and_paginated(self, tmp_path, monkeypatch):
        """The success path over synthetic field output: the count pass
        sizes the total, the page pass is sliced by page/page_size, and
        the 14-field rows map onto the packet dicts (ports, protocol,
        length, stream, formatted timestamp)."""
        rows = "\n".join(
            _ROW_TEMPLATE.format(n=n, info=f"packet {n}") for n in (1, 2, 3)
        )
        fake_run, calls = _fake_run_factory(
            count_stdout="1\n2\n3\n",
            page_stdout=rows + "\n",
        )
        monkeypatch.setattr(tshark_module, "_find_tshark", lambda: "tshark-fake")
        monkeypatch.setattr(tshark_module.subprocess, "run", fake_run)

        result = tshark_module.filter_packets(
            _dummy_pcap(tmp_path), display_filter="tcp.port == 443", page=2, page_size=2
        )

        assert result["total"] == 3
        assert result["page"] == 2
        assert result["pageSize"] == 2
        assert result["filterApplied"] == "tcp.port == 443"
        assert [p["packetIndex"] for p in result["packets"]] == [3]
        packet = result["packets"][0]
        assert packet["srcIp"] == "10.0.0.1"
        assert packet["dstIp"] == "10.0.0.2"
        assert packet["srcPort"] == 443
        assert packet["dstPort"] == 51000
        assert packet["protocol"] == "TCP"
        assert packet["length"] == 60
        assert packet["stream"] == 0
        assert packet["timestamp"] == 1764800000.0
        assert packet["timestampFormatted"] == "22:13:20.000"
        # Both subprocess passes carried the display filter and the fake
        # binary path.
        assert len(calls) == 2
        for cmd in calls:
            assert cmd[0] == "tshark-fake"
            assert "tcp.port == 443" in cmd

    def test_malformed_rows_are_skipped_not_fatal(self, tmp_path, monkeypatch):
        """Rows with too few fields (or unparsable numbers) are skipped —
        one odd row must not break the page."""
        rows = "\n".join(
            [
                "1|1764800000.0|10.0.0.1|10.0.0.2|||443|51000|||TCP|60|ok|0",
                "garbage-row",
                "2|1764800000.0|10.0.0.3|10.0.0.4|||9999||||UDP|10|not-a-number-len|x",
            ]
        )
        fake_run, _calls = _fake_run_factory(count_stdout="1\n2\n", page_stdout=rows)
        monkeypatch.setattr(tshark_module.subprocess, "run", fake_run)
        result = tshark_module.filter_packets(_dummy_pcap(tmp_path))
        assert [p["packetIndex"] for p in result["packets"]] == [1]


class TestPacketDetailErrors:
    def test_missing_pcap_file_raises_file_not_found(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            tshark_module.get_packet_detail(tmp_path / "nope.pcapng", 1)

    def test_subprocess_timeout_raises_timeout_error(self, tmp_path, monkeypatch):
        def fake_run(cmd, **kwargs):
            if "--version" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")
            raise subprocess.TimeoutExpired(cmd="tshark", timeout=30)

        monkeypatch.setattr(tshark_module.subprocess, "run", fake_run)
        with pytest.raises(TimeoutError, match="dissecting packet"):
            tshark_module.get_packet_detail(_dummy_pcap(tmp_path), 1)

    def test_nonzero_exit_raises_runtime_error(self, tmp_path, monkeypatch):
        def fake_run(cmd, **kwargs):
            if "--version" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")
            return subprocess.CompletedProcess(
                cmd, 1, stdout="", stderr="tshark: The file was not found"
            )

        monkeypatch.setattr(tshark_module.subprocess, "run", fake_run)
        with pytest.raises(RuntimeError, match="The file was not found"):
            tshark_module.get_packet_detail(_dummy_pcap(tmp_path), 1)

    def test_empty_dissection_raises_packet_not_found(self, tmp_path, monkeypatch):
        def fake_run(cmd, **kwargs):
            if "--version" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(tshark_module.subprocess, "run", fake_run)
        with pytest.raises(FileNotFoundError, match="Packet 7 not found"):
            tshark_module.get_packet_detail(_dummy_pcap(tmp_path), 7)


class TestTsharkBinaryProbes:
    def test_check_tshark_available_false_when_binary_missing(self, monkeypatch):
        def fake_run(cmd, **kwargs):
            raise FileNotFoundError("[WinError 2] tshark not found")

        monkeypatch.setattr(tshark_module.subprocess, "run", fake_run)
        assert tshark_module.check_tshark_available() is False

    def test_check_tshark_available_true_on_zero_exit(self, monkeypatch):
        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        monkeypatch.setattr(tshark_module.subprocess, "run", fake_run)
        assert tshark_module.check_tshark_available() is True

    def test_major_version_parsed_and_cached(self, monkeypatch):
        monkeypatch.setattr(tshark_module, "_TSHARK_VERSION_MAJOR", None)

        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout="TShark (Wireshark) 4.2.0 (Git v4.2.0 packaged as 4.2.0-1)",
                stderr="",
            )

        monkeypatch.setattr(tshark_module.subprocess, "run", fake_run)
        assert tshark_module.get_tshark_major_version() == 4
        # The probe result is cached for the process lifetime.
        assert tshark_module._TSHARK_VERSION_MAJOR == 4

    def test_major_version_zero_when_unavailable(self, monkeypatch):
        monkeypatch.setattr(tshark_module, "_TSHARK_VERSION_MAJOR", None)

        def fake_run(cmd, **kwargs):
            raise FileNotFoundError("[WinError 2] tshark not found")

        monkeypatch.setattr(tshark_module.subprocess, "run", fake_run)
        assert tshark_module.get_tshark_major_version() == 0
