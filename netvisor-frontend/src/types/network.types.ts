/** Classification of a network host based on its role and manufacturer. */
export type NodeType =
  | "router"
  | "switch"
  | "server"
  | "firewall"
  | "client"
  | "arp"
  | "unknown";

/**
 * Where one hostname candidate was observed in the serialized evidence
 * trail (backend HostnameEvidence.source). Every source that claims a
 * NAME — the DHCP vendor class (option 60) never appears here: the
 * fold diverts it into the node's vendor field, so the union mirrors
 * only sources in services/hostnames.py that produce hostnameEvidence
 * entries (dhcp = option 12 hostnames).
 */
export type HostnameSource =
  | "dhcp"
  | "mdns_a"
  | "mdns_aaaa"
  | "mdns_srv"
  | "mdns_ptr"
  | "mdns_query"
  | "nbns"
  | "dns_answer"
  | "dns_ptr"
  | "dns_query";

/** One hostname-candidate observation for a host (backend HostnameEvidence). */
export interface HostnameEvidenceItem {
  /** The candidate hostname as it appeared in the packet. */
  name: string;
  /** Which protocol claimed it (HostnameSource). */
  source: HostnameSource;
  /** Evidence strength, 0.0-1.0 (dhcp 0.9 ... dns_query 0.3). */
  confidence: number;
}

/** Represents a single network host (node) in the topology graph. */
export interface NetworkNode {
  /** Unique identifier (typically the IP address). */
  id: string;
  /** Display label for the node. */
  label: string;
  /** Role classification of this host. */
  type: NodeType;
  /** Total number of packets sent or received by this host. */
  totalPackets: number;
  /** Total bytes transferred by this host. */
  totalBytes: number;
  /** List of protocols used by this host (e.g. "TCP", "UDP", "HTTP"). */
  protocols: string[];
  /** Resolved manufacturer from MAC OUI (DHCP vendor class fallback) —
   *  null on pre-#49 cached topologies. */
  vendor?: string | null;
  /** Device-type classification confidence (0.0-1.0), or null pre-#49. */
  confidence?: number | null;
  /** Best-evidence hostname candidate (highest-confidence source), or null. */
  hostname?: string | null;
  /** Confidence of the best hostname candidate, or null. */
  hostnameConfidence?: number | null;
  /** Ranked hostname evidence trail (best first, capped server-side), or null. */
  hostnameEvidence?: HostnameEvidenceItem[] | null;
}

/** Represents a connection (edge) between two network hosts. */
export interface NetworkEdge {
  /** Unique identifier for this edge. */
  id: string;
  /** ID of the source node. */
  source: string;
  /** ID of the target node. */
  target: string;
  /** Connection weight (typically packet count between the two hosts). */
  weight: number;
  /** Protocols observed on this connection. */
  protocols: string[];
  /** Total bytes transferred on this connection. */
  totalBytes: number;
  /** Total packets transferred on this connection. */
  totalPackets: number;
}

/** Aggregate statistics for an entire PCAP parsing session. */
export interface SessionStats {
  /** Total number of packets in the capture. */
  totalPackets: number;
  /** Total bytes in the capture. */
  totalBytes: number;
  /** Number of unique host IPs detected. */
  uniqueHosts: number;
  /** Map of protocol name to packet count (e.g. { "TCP": 150, "UDP": 42 }). */
  protocols: Record<string, number>;
  /** Duration of the capture in seconds. */
  duration: number;
  /** ISO 8601 timestamp of the first packet. */
  startTime: string;
  /** ISO 8601 timestamp of the last packet. */
  endTime: string;
}

/** Full response from the PCAP upload endpoint. */
export interface TopologyResponse {
  /** Unique session identifier, used as a cache key. */
  sessionId: string;
  /** Original uploaded file name (e.g. "office-capture.pcapng"). */
  filename: string;
  /** Graph elements formatted for Cytoscape.js consumption. */
  elements: {
    nodes: Array<{ data: NetworkNode }>;
    edges: Array<{ data: NetworkEdge }>;
  };
  /** Aggregate statistics for the parsed capture. */
  stats: SessionStats;
}

/**
 * One entry of the batch checksum ownership lookup (POST /pcap/checksums).
 * The response array is aligned by index to the requested checksum list.
 */
export interface ChecksumLookupItem {
  /** True when this checksum belongs to one of the caller's own sessions
   *  (cross-user matches are never reported — transparent by design). */
  owned: boolean;
  /** Session id of the owning session (present only when owned). */
  sessionId?: string;
  /** Filename/label of the owning session (present only when owned). */
  filename?: string;
}
