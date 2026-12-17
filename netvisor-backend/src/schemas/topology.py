"""Pydantic schemas matching the frontend TypeScript types exactly.

Frontend types: netvisor-frontend/src/types/network.types.ts
"""

from pydantic import BaseModel

# --- Node & Edge data (inside Cytoscape { data: ... } wrapper) ---


class HostnameEvidence(BaseModel):
    """One hostname-candidate observation trail entry (issue #49 M1/M2).

    `source` is where the claim was seen: dhcp (option 12),
    mdns_a/mdns_aaaa/mdns_srv/mdns_ptr/mdns_query, nbns (registration or
    answer), dns_answer/dns_ptr/dns_query. confidence is 0.0-1.0.
    """

    name: str
    source: str
    confidence: float


class NetworkNodeData(BaseModel):
    """Matches frontend NetworkNode interface."""

    id: str
    label: str
    type: str  # "router" | "server" | "client" | "unknown" | "arp"
    totalPackets: int
    totalBytes: int
    protocols: list[str]
    # --- Host classification M1/M2 (issue #49) — optional so pre-#49
    # cached topology JSONs keep loading (defaults serialize as null).
    vendor: str | None = None  # resolved manufacturer ("Google, Inc.")
    confidence: float | None = None  # device-type ladder confidence
    hostname: str | None = None  # best-evidence candidate name
    hostnameConfidence: float | None = None  # of the best candidate
    hostnameEvidence: list[HostnameEvidence] | None = None  # ranked trail


class NetworkEdgeData(BaseModel):
    """Matches frontend NetworkEdge interface."""

    id: str
    source: str
    target: str
    weight: int
    protocols: list[str]
    totalBytes: int
    totalPackets: int


# --- Cytoscape element wrappers ---

class CytoscapeNode(BaseModel):
    """Cytoscape node element: { data: NetworkNodeData }."""

    data: NetworkNodeData


class CytoscapeEdge(BaseModel):
    """Cytoscape edge element: { data: NetworkEdgeData }."""

    data: NetworkEdgeData


class CytoscapeElements(BaseModel):
    """Cytoscape elements container: { nodes: [...], edges: [...] }."""

    nodes: list[CytoscapeNode]
    edges: list[CytoscapeEdge]


# --- Session stats ---

class SessionStats(BaseModel):
    """Matches frontend SessionStats interface."""

    totalPackets: int
    totalBytes: int
    uniqueHosts: int
    protocols: dict[str, int]
    duration: float
    startTime: str
    endTime: str


# --- Top-level response ---

class TopologyResponse(BaseModel):
    """Matches frontend TopologyResponse interface."""

    sessionId: str
    filename: str = ""  # original uploaded file's name ("" for legacy JSON)
    elements: CytoscapeElements
    stats: SessionStats


# --- Session list item (lightweight) ---

class SessionListItem(BaseModel):
    """Summary of a session for the list endpoint."""

    id: str
    filename: str
    totalPackets: int
    totalBytes: int
    uniqueHosts: int
    durationSec: float
    createdAt: str


# --- Session rename (PATCH /api/sessions/{id}) ---

class SessionRenameRequest(BaseModel):
    """Body for renaming a session's display filename.

    Validation (strip, non-empty, 200-char cap) lives in the route so the
    error surfaces as 400 with a readable message, not a 422.
    """

    filename: str


# --- Packet filtering (tshark-based) ---

class FilteredPacket(BaseModel):
    """One packet row from tshark filtering."""

    packetIndex: int
    timestamp: float
    timestampFormatted: str  # human-readable HH:MM:SS.mmm
    srcIp: str
    dstIp: str
    srcPort: int | None
    dstPort: int | None
    protocol: str
    length: int
    info: str
    stream: int | None = None  # TCP stream index (Follow TCP Stream)


class FilteredPacketsResponse(BaseModel):
    """Paginated filtered packet list from tshark."""

    packets: list[FilteredPacket]
    total: int
    page: int
    pageSize: int
    filterApplied: str | None  # the tshark display filter string used
    source: str | None = None  # "tshark" | "scapy"