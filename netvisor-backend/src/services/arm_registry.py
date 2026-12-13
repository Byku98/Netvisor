"""Arm-phase bookkeeping for the two-phase synchronized mission start
(issue #16, frozen decision 5 — in-memory on the dialer, NO DB schema
change).

Flow recap (PROTOCOL.md §3b): NV offers to all selected hosts; each agent
PREPARES on accept but does NOT open packet sources; when every task has
settled its arm phase (accepted — or refused, which settles it
negatively: a refused host can never arm, so waiting for the arm timeout
would only delay the healthy hosts' release by up to
capture_arm_timeout_sec for no benefit), NV sends ``mission_release`` to
the armed agents; at the arm timeout the partial-arm policy fires instead
(release the armed ones, fail the rest — dialer._execute_release).

This module owns ONLY the bookkeeping data structure: per mission the
expected agent CN set, the accepted/refused CN sets, the creation-time
timer anchor and the arm-timeout timer handle. The release EXECUTION
(liveness probe, DB transitions, wire sends) lives on the dialer — the
registry never touches the database or the network, so its lock is always
a leaf (never held while acquiring dialer's _MISSION_STATE_LOCK).

Everything here is deliberately VOLATILE: an NV restart mid-arm-phase
loses the registry, and the affected missions degrade to the existing
recovery machinery (the agent's own release-timeout aborts the prepared
missions; NV's orphan sweep reaps the stuck tasks). That is the accepted
cost of the "in-memory, no schema change" decision.

Invariant (issue #16 spec review): ONE arm phase per mission lifetime.
A consumed arm phase is kept as a TOMBSTONE (released=True, timer
cancelled) until the mission goes terminal, so a registry entry is never
replaced for a mission whose arm phase already progressed; combined with
the dialer's all-pending gate in _ensure_arm_phase, a re-dispatched task
can never re-arm a mission whose captures may already be running.
"""

import threading
from concurrent.futures import Future
from dataclasses import dataclass, field

from src.logging import get_logger

log = get_logger("arm_registry")


@dataclass
class ArmEntry:
    """One mission's arm phase."""

    mission_id: str
    # Every agent CN the mission dispatches to (unique, from the mission's
    # tasks at creation).
    expected: frozenset[str]
    # CNs whose mission_accept frame was processed (the agent prepared).
    accepted: set[str] = field(default_factory=set)
    # CNs whose mission_refuse frame was processed — settled NEGATIVELY:
    # the host can never arm, so the all-settled trigger below must not
    # wait for the arm timeout on its account.
    refused: set[str] = field(default_factory=set)
    # True once the release moment fired (all-settled or timeout) — the
    # loser of that race must no-op. Set under the registry lock.
    released: bool = False
    # The arm-timeout timer handle: the concurrent.futures.Future returned
    # by asyncio.run_coroutine_threadsafe for the dialer-loop timer
    # coroutine (None when the dialer loop was not running at
    # registration). Cancelling it cancels the sleeping timer task.
    timer: Future | None = None


class ArmRegistry:
    """Thread-safe in-memory arm-phase registry (one entry per mission in
    its arm phase)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, ArmEntry] = {}

    def register(self, mission_id: str, expected_cns: list[str]) -> ArmEntry | None:
        """Open the arm phase for a mission (called from the create-mission
        notify path, before any offer is dispatched — an accept can only
        arrive after its offer). Idempotent: a repeated registration for
        the same mission returns None and changes nothing (the timer is
        never re-armed)."""
        with self._lock:
            if mission_id in self._entries:
                return None
            entry = ArmEntry(
                mission_id=mission_id, expected=frozenset(expected_cns)
            )
            self._entries[mission_id] = entry
            return entry

    def attach_timer(self, mission_id: str, timer: Future) -> None:
        """Store the arm-timeout timer handle on the entry (best effort —
        the entry may already be gone)."""
        with self._lock:
            entry = self._entries.get(mission_id)
            if entry is not None:
                entry.timer = timer

    def record_accept(self, mission_id: str, cn: str) -> bool:
        """Record a processed mission_accept. Returns True when THIS accept
        settled the last outstanding arm phase (every expected host has now
        accepted or refused) and the release has not fired yet — the caller
        must then trigger the release exactly once."""
        with self._lock:
            entry = self._entries.get(mission_id)
            if entry is None or entry.released:
                return False
            entry.accepted.add(cn)
            return self._all_settled(entry)

    def record_refuse(self, mission_id: str, cn: str) -> bool:
        """Record a processed mission_refuse (negative arm settlement).
        Same return contract as record_accept."""
        with self._lock:
            entry = self._entries.get(mission_id)
            if entry is None or entry.released:
                return False
            entry.refused.add(cn)
            return self._all_settled(entry)

    @staticmethod
    def _all_settled(entry: ArmEntry) -> bool:
        """True when every expected host has settled (accepted or refused).
        Caller holds the lock."""
        return entry.expected <= (entry.accepted | entry.refused)

    def claim_release(self, mission_id: str) -> frozenset[str] | None:
        """Claim the release moment (all-settled trigger or arm timeout):
        marks the entry released and returns the accepted-CN snapshot, or
        None when the mission already released / has no entry (terminal
        before the timeout, dialer restart, unknown mission). The caller
        owns everything that happens after the claim."""
        with self._lock:
            entry = self._entries.get(mission_id)
            if entry is None or entry.released:
                return None
            entry.released = True
            return frozenset(entry.accepted)

    def tombstone(self, mission_id: str) -> None:
        """Keep the entry as a TOMBSTONE after the release moment fired
        (issue #16 spec review): the arm phase is consumed (released is
        already True) but the entry must SURVIVE so _ensure_arm_phase can
        never re-open the arm phase for this mission — ONE arm phase per
        mission lifetime. Cancels the arm-timeout timer (no longer
        needed) and keeps the entry; the terminal-mission cleanups (the
        frame handlers' tails, or the release executor when the mission
        went terminal during its bookkeeping) drop the tombstone later."""
        with self._lock:
            entry = self._entries.get(mission_id)
            timer = entry.timer if entry is not None else None
            if entry is not None:
                entry.timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:  # pragma: no cover - defensive
                log.warning("arm timer cancel failed for mission %s", mission_id)

    def get(self, mission_id: str) -> ArmEntry | None:
        with self._lock:
            return self._entries.get(mission_id)

    def drop(self, mission_id: str) -> None:
        """Close the arm phase (mission terminal, or the release moment
        consumed the entry): cancel the arm-timeout timer when it has not
        started running yet (cancelling a running/finished future is a
        harmless False no-op) and forget the entry."""
        with self._lock:
            entry = self._entries.pop(mission_id, None)
            timer = entry.timer if entry is not None else None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:  # pragma: no cover - defensive
                log.warning("arm timer cancel failed for mission %s", mission_id)

    def clear(self) -> None:
        """Drop every entry (dialer reset — tests)."""
        with self._lock:
            entries = list(self._entries.values())
            self._entries.clear()
        for entry in entries:
            if entry.timer is not None:
                try:
                    entry.timer.cancel()
                except Exception:  # pragma: no cover - defensive
                    pass

    def tombstoned_mission_ids(self) -> list[str]:
        """Mission ids of the entries whose arm phase is already CONSUMED
        (released=True — tombstones waiting for their mission to go
        terminal). Active arm phases (released=False) are deliberately
        NOT reported: the sweep's cleanup must never touch them."""
        with self._lock:
            return [
                mission_id
                for mission_id, entry in self._entries.items()
                if entry.released
            ]

    def timer_futures(self) -> list[Future]:
        """Snapshot of every entry's arm-timeout timer handle (dialer-loop
        cancellation on shutdown)."""
        with self._lock:
            return [
                entry.timer
                for entry in self._entries.values()
                if entry.timer is not None
            ]


ARM_REGISTRY = ArmRegistry()
