"""Wire framing for the agent protocol (Branch 2, live capture).

Implements PROTOCOL.md section 1 EXACTLY: every frame on the wire is

    +----------------+--------+----------------------+
    | len: uint32 BE | type:1 | payload (len-1 bytes)|
    +----------------+--------+----------------------+

where `len` counts the type byte plus the payload but NOT the 4 length
bytes (len = 1 + len(payload)); total bytes on the wire are 4 + len. A
frame violating the length bounds is a protocol violation: the receiver
sends an error frame (when possible) and closes — read_frame() raises
FrameError for that and ConnectionError on a clean EOF.

This module is the single framing source for the dialer (slice 2) and the
chunk ingest path (slice 3) so the two can never drift apart.
"""

import asyncio
import struct

# Frame type constants (PROTOCOL.md section 1 table).
HELLO = 0x01
PING = 0x02
PONG = 0x03
MISSION = 0x10
MISSION_ACCEPT = 0x11
MISSION_REFUSE = 0x12
MISSION_STOP = 0x13
MISSION_STATUS = 0x14
MISSION_COMPLETE = 0x15
# Two-phase synchronized start (issue #16): NV -> agent after the arm
# phase; the agent opens its packet sources on receipt. mTLS-authenticated
# but NOT ed25519-signed (the signed offer already authorized the
# mission's window/limits; the release only picks the start moment).
MISSION_RELEASE = 0x16
CHUNK = 0x20
CHUNK_ACK = 0x21
ERROR = 0x30

# Length-field value bound (PROTOCOL.md: max frame 8 MiB); total wire size
# for one frame is 4 + len.
MAX_FRAME_BYTES = 8 << 20

_HEADER = struct.Struct(">IB")


class FrameError(Exception):
    """Frame violates the length bounds (protocol violation -> close)."""


def encode_frame(frame_type: int, payload: bytes) -> bytes:
    """Encode one frame: struct '>IB' (len, type) followed by the payload.

    len = 1 + len(payload) (type byte + payload, NOT the 4 length bytes).
    Raises ValueError when the frame would exceed MAX_FRAME_BYTES — callers
    must split or reject instead of silently truncating.
    """
    length = 1 + len(payload)
    if length > MAX_FRAME_BYTES:
        raise ValueError(
            f"frame too large: {length} bytes exceeds limit {MAX_FRAME_BYTES}"
        )
    return _HEADER.pack(length, frame_type) + payload


async def read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    """Read exactly one frame; returns (frame_type, payload).

    - EOF before the header or before the body -> ConnectionError.
    - Length field outside 1..MAX_FRAME_BYTES -> FrameError (the caller
      sends an error frame when possible and closes).
    """
    try:
        header = await reader.readexactly(4)  # len: uint32 BE
    except asyncio.IncompleteReadError as exc:
        raise ConnectionError("connection closed while reading frame header") from exc
    (length,) = struct.unpack(">I", header)
    if not 1 <= length <= MAX_FRAME_BYTES:
        raise FrameError(f"frame length {length} outside 1..{MAX_FRAME_BYTES}")
    try:
        body = await reader.readexactly(length)  # type byte + payload
    except asyncio.IncompleteReadError as exc:
        raise ConnectionError("connection closed while reading frame body") from exc
    return body[0], body[1:]
