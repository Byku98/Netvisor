/**
 * Display helpers for the host-classification trust surface (issue #49 M2):
 * the graph hover tooltip and the NodeDetails hostname-evidence list.
 * Display-only — the raw node fields stay authoritative in the data.
 */
import type { TKey } from "@/i18n";

/**
 * Legal-entity suffixes trimmed for tooltip copy ("Google, Inc." → "Google").
 * Repeat-trimmed up to 3 passes so chains like "Samsung Electronics Co.,Ltd"
 * resolve to "Samsung Electronics".
 */
const VENDOR_SUFFIX_RE =
  /(?:,|\s)*\b(?:inc|incorporated|ltd|limited|llc|llp|corp|corporation|co|gmbh|plc)\b\.?$/i;

/** Short manufacturer name for display copy — suffixes stripped, never empty. */
export function formatVendor(vendor: string): string {
  let name = vendor.trim();
  let stripped = false;
  for (let pass = 0; pass < 3; pass++) {
    const next = name
      .replace(VENDOR_SUFFIX_RE, "")
      .replace(/[\s,;.]+$/u, "");
    if (!next || next === name) break;
    name = next;
    stripped = true;
  }
  // Trailing separators may remain after the last strip ("... Ind." from a
  // "Co.,Ltd" chain) — clean them up, but never mangle an unstripped name.
  return (stripped ? name.replace(/[\s,;.]+$/u, "") : name) || vendor;
}

/** Compact confidence for display: 0.85 → "0.85", 0.7 → "0.7", 1 → "1". */
export function formatConf(value: number): string {
  return String(parseFloat(value.toFixed(2)));
}

/** Compact conf word for tooltip copy — "conf X" / "pewność X"; null when the
 *  value itself is absent. */
export function confPart(
  value: number | null | undefined,
  t: (key: TKey) => string,
): string | null {
  return value == null ? null : `${t("nodeConfWord")} ${formatConf(value)}`;
}

/**
 * Parenthesized tooltip tail — " (conf X)" or " (lead, conf X)", built once
 * for both tooltip lines (vendor: bare conf; hostname: source family lead).
 * Empty string when there is nothing to show (no lead and no confidence).
 */
export function confTail(
  lead: string | null | undefined,
  value: number | null | undefined,
  t: (key: TKey) => string,
): string {
  const conf = confPart(value, t);
  if (conf == null) return lead ? ` (${lead})` : "";
  return lead ? ` (${lead}, ${conf})` : ` (${conf})`;
}

/**
 * Evidence source → i18n family label key. Compact families (DHCP / mDNS /
 * NBNS / DNS) keep tooltips and evidence rows short; the per-source nuance
 * (mdns_a vs mdns_ptr, ...) stays in the backend schema docs.
 */
const SOURCE_FAMILY_KEY: Record<string, TKey> = {
  dhcp: "hostSourceDhcp",
  mdns_a: "hostSourceMdns",
  mdns_aaaa: "hostSourceMdns",
  mdns_srv: "hostSourceMdns",
  mdns_ptr: "hostSourceMdns",
  mdns_query: "hostSourceMdns",
  nbns: "hostSourceNbns",
  dns_answer: "hostSourceDns",
  dns_ptr: "hostSourceDns",
  dns_query: "hostSourceDns",
};

/**
 * Label for one HostnameEvidence.source: the i18n family name (DHCP / mDNS /
 * NBNS / DNS), or the raw source string when no family maps yet (defensive
 * against future sources).
 */
export function hostnameSourceFamily(
  source: string,
  t: (key: TKey) => string,
): string {
  const key = SOURCE_FAMILY_KEY[source];
  return key ? t(key) : source;
}
