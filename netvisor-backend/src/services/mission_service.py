"""Mission service — create/list/stop for live-capture missions (Branch 2).

Implements the mission record as THE claim (decision #14: no separate
booking entity — mandatory reason, owner auto-filled from the JWT, never
typed) with strict per-user ownership (decision #21: users see/control
only their own missions; other users' missions are indistinguishable from
missing — no existence leak).

All validations raise HTTPException here so the routes stay thin. Filter
checks mirror what the agent will refuse at offer time (PROTOCOL.md §8/§9
— empty ports derive capture_all, any-port filters refused, unfiltered
capture gated by the allowlist manifest): rejecting them up front gives
the operator a 400 instead of a post-dispatch refusal.

States: mission/task vocabulary mirrors the protocol mission_status
states — "pending" (created, not yet offered), "starting", "running",
then terminal "completed" | "stopped" | "orphaned" | "failed". One
NV-INTERNAL task state exists on top: "stopping" = stop requested but the
agent has not confirmed yet; the stop survives reconnects (the dialer
re-sends mission_stop for "stopping" tasks) and the AGENT's final states
stay per protocol — agent mission_status/complete frames drive the
terminal transition. The mission state AGGREGATES its tasks
(compute_mission_state); state flips happen only through agent frames
(dialer) or this bookkeeping stop, never inside create.
"""

import ipaddress
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import joinedload

from src.config import settings
from src.db.models import CaptureAgent, CaptureMission, CaptureMissionTask, User
from src.schemas.capture import MissionCreateRequest, MissionFilter, PreFlightIssue
from src.services import capture_audit

# Task states (PROTOCOL.md §3 vocabulary plus the NV-internal "stopping").
# A task is "pending" until its offer is dispatched, "starting" while the
# agent took the mission and boots the capture (dispatch flip and
# mission_accept both land here), and "running" once the agent's
# mission_status frame reports the capture live.
PENDING_TASK_STATE = "pending"
STARTING_TASK_STATE = "starting"
RUNNING_TASK_STATE = "running"
# NV-internal task state: stop requested, agent not yet confirmed.
STOPPING_TASK_STATE = "stopping"
# Task states that keep a mission active in the AGGREGATE (compute_mission_state).
ACTIVE_TASK_STATES = (PENDING_TASK_STATE, STARTING_TASK_STATE, RUNNING_TASK_STATE)
# Task states that hold a per-agent concurrency slot (decision #20): a
# stopping mission still occupies its capture slot until the agent confirms.
SLOT_HOLDING_TASK_STATES = ACTIVE_TASK_STATES + (STOPPING_TASK_STATE,)
# Terminal task states (PROTOCOL.md §3); "failed" is the NV-side state
# for refused offers / dial failures.
TERMINAL_TASK_STATES = ("completed", "stopped", "orphaned", "failed")

# Aggregation priority when terminal states are mixed across a mission's
# tasks: the worst outcome wins so it is never hidden behind a "completed".
_TERMINAL_PRIORITY = ("failed", "orphaned", "stopped", "completed")


def canonical_filter_json(flt: MissionFilter) -> dict:
    """filter_json as stored on the task row: sorted ports/hosts.

    Sorting is for canonical reproducibility — the signed mission payload
    built later (mission_protocol) must byte-match whatever we stored.

    v1.14.3 deviation (user decision 2026-12-07): capture_all is DERIVED
    from an empty ports list — the UI no longer sends a checkbox. Empty
    ports = no port filter = all traffic, so the stored record reflects
    the effective mission (capture_all=true), which is what the signed
    payload carries and what the agent's manifest gate decides on.
    """
    return {
        "proto": flt.proto,
        "ports": sorted(flt.ports) if flt.ports is not None else None,
        "hosts": sorted(flt.hosts) if flt.hosts is not None else None,
        "capture_all": flt.capture_all or not flt.ports,
    }


def create_mission(
    db: DbSession, owner_user: User, body: MissionCreateRequest
) -> CaptureMission:
    """Validate + persist a new pending mission with one task per host.

    Commits on success. Raises HTTPException — nothing is written when
    validation fails:

    - 400 plain-string detail for mission-level failures (empty reason,
      duration outside capture_max_mission_duration_sec, duplicate agent
      CN, hosts cap capture_max_hosts_per_mission exceeded);
    - 400 with a per-host reason LIST ({agent_cn, reason} —
      schemas.capture.PreFlightIssue) when any task fails the pre-flight
      (issue #16, frozen decision #6): the registry-row checks below PLUS
      the agent status must be "online" — the API-level hard block that
      closes the offline-agent bypass (issue #15's residual);
    - 409 when a host is at its per-agent concurrency cap (decision #20).
    """
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(status_code=400, detail="reason must not be empty")

    duration = body.duration_sec
    if duration is None:
        duration = settings.capture_max_mission_duration_sec
    elif duration <= 0 or duration > settings.capture_max_mission_duration_sec:
        raise HTTPException(
            status_code=400,
            detail=(
                "duration exceeds capture_max_mission_duration_sec="
                f"{settings.capture_max_mission_duration_sec}"
            ),
        )

    # N-host capture volume governance (#29, frozen decision #7): the
    # hosts cap is a mission-level property — one plain-detail 400.
    hosts_cap = settings.capture_max_hosts_per_mission
    if len(body.tasks) > hosts_cap:
        raise HTTPException(
            status_code=400,
            detail=(
                f"mission exceeds capture_max_hosts_per_mission={hosts_cap} "
                f"(got {len(body.tasks)} tasks)"
            ),
        )

    seen_cns: list[str] = []
    for task in body.tasks:
        if task.agent_cn in seen_cns:
            raise HTTPException(status_code=400, detail=f"duplicate agent CN={task.agent_cn}")
        seen_cns.append(task.agent_cn)

    # Pre-flight hard block (issue #16, frozen decision #6): every task
    # is validated against its agent's registry row (the checks mirror
    # the agent's own offer-time refusals) PLUS the agent's status must
    # be "online" — an API-level mission to an offline/unknown agent is
    # rejected HERE instead of stranding offers. Per-task failures
    # collect into a per-host reason list so the UI can show exactly
    # which host is not ready and why; the entries are SCHEMA-VALIDATED
    # (schemas.capture.PreFlightIssue) so the 400 body shape is
    # contractual for the FE.
    issues: list[PreFlightIssue] = []
    for task in body.tasks:
        issue = _pre_flight_task(db, task)
        if issue is not None:
            issues.append(issue)
    if issues:
        raise HTTPException(
            status_code=400,
            detail=[issue.model_dump() for issue in issues],
        )

    _check_concurrency_cap(db, seen_cns)

    mission = CaptureMission(
        owner_user_id=owner_user.id,
        reason=reason,
        state="pending",
        requested_duration_sec=duration,
        # window_start/window_end stay NULL: window_end is computed at
        # dispatch time (mission_protocol, from the then-current clock) so
        # a queued mission can never carry a stale window.
    )
    db.add(mission)
    # SessionLocal runs with autoflush=False: flush so mission.id exists
    # before the task rows and the audit row reference it.
    db.flush()
    for task in body.tasks:
        db.add(
            CaptureMissionTask(
                mission_id=mission.id,
                agent_cn=task.agent_cn,
                filter_json=canonical_filter_json(task.filter),
                interfaces=list(task.interfaces) if task.interfaces is not None else None,
                state="pending",
            )
        )
    capture_audit.record_audit(
        db,
        "mission_created",
        actor_user_id=owner_user.id,
        mission_id=mission.id,
        detail={
            "reason": reason,
            "duration_sec": duration,
            "tasks": [
                {
                    "agent_cn": task.agent_cn,
                    "filter": canonical_filter_json(task.filter),
                    "interfaces": task.interfaces,
                }
                for task in body.tasks
            ],
        },
    )
    db.commit()
    return mission


def list_missions(db: DbSession, owner_user_id: str) -> list[CaptureMission]:
    """The user's own missions, newest first (decision #21: no admin role,
    no cross-user visibility)."""
    return (
        db.query(CaptureMission)
        .options(joinedload(CaptureMission.tasks))
        .filter(CaptureMission.owner_user_id == owner_user_id)
        .order_by(CaptureMission.created_at.desc())
        .all()
    )


def get_own_mission(
    db: DbSession, mission_id: str, owner_user_id: str
) -> CaptureMission | None:
    """Fetch one mission owned by the user, or None.

    None covers BOTH a missing id and another user's mission — the route
    answers 404 either way, so foreign missions are indistinguishable
    from missing ones (same pattern as the sessions routes).
    """
    return (
        db.query(CaptureMission)
        .options(joinedload(CaptureMission.tasks))
        .filter(
            CaptureMission.id == mission_id,
            CaptureMission.owner_user_id == owner_user_id,
        )
        .first()
    )


def stop_mission(db: DbSession, mission: CaptureMission, owner_user: User) -> CaptureMission:
    """Record a stop REQUEST: every non-terminal task flips to the
    NV-internal "stopping" state so the stop SURVIVES RECONNECTS — the
    dialer re-sends mission_stop for "stopping" tasks after any
    reconnect, and the agent's mission_status frames drive the terminal
    transition (the agent's final states stay per protocol:
    completed|stopped|orphaned|failed). The mission's own state column is
    NOT flipped here; it keeps aggregating (compute_mission_state).

    Issue #21: when the stored state is still active but EVERY task
    ALREADY reads terminal (a stranded aggregate — the #19 handler race
    could leave one behind; the sweep heals it within 15 s), there is
    nothing to flip — the mission is force-settled HERE (settle_mission
    recomputes the aggregate from the terminal tasks and stamps
    ended_at) and the route runs the usual finalize + live-feed tail.
    Race-safe WITHOUT _MISSION_STATE_LOCK, for the same reason the
    orphan sweep's heal is (see the lock comment in dialer.py): the
    force-settle fires only on an all-terminal read, terminal task
    states are immutable, so a concurrently settling handler computes
    the IDENTICAL aggregate from the same committed rows, and finalize's
    claim (finalized_at IS NULL) is idempotent. The check runs BEFORE
    any flip: when any task is non-terminal the normal stop flow
    proceeds unchanged (the flip loop owns that case)."""
    if mission.state not in ACTIVE_TASK_STATES:
        raise HTTPException(status_code=409, detail=f"mission already {mission.state}")
    if mission.tasks and all(
        task.state in TERMINAL_TASK_STATES for task in mission.tasks
    ):
        # Stranded aggregate: the flip loop would no-op and the stop
        # would return 200 while the mission stays active forever
        # (field evidence: mission b34c6b35..., three accepted stops
        # over 2+ h, nothing settled). A taskless mission is never
        # force-settled — a vacuous all() must not read as finished
        # (same stance as the sweep's heal scan).
        settle_mission(mission)
    else:
        for task in mission.tasks:
            if task.state not in TERMINAL_TASK_STATES:
                task.state = STOPPING_TASK_STATE
    capture_audit.record_audit(
        db,
        "mission_stop_requested",
        actor_user_id=owner_user.id,
        mission_id=mission.id,
        detail={"hosts": [task.agent_cn for task in mission.tasks]},
    )
    db.commit()
    return mission


def stop_mission_task(
    db: DbSession, mission: CaptureMission, agent_cn: str, owner_user: User
) -> CaptureMission:
    """Per-host stop REQUEST (issue #32): flip ONLY the targeted host's
    task to the NV-internal "stopping" state — the whole-mission
    stop_mission above (STOP ALL) is unchanged.

    404 when the mission has no task for agent_cn (the route already
    answered 404 for foreign/missing missions); 409 when the TARGETED
    task is already terminal — an honest conflict with NO
    stranded-aggregate force-settle (that path exists on the
    whole-mission endpoint only: a per-task stop must never settle a
    mission whose OTHER hosts may still be capturing, and a terminal
    task needs no stop).

    The flip reuses the ordinary stop machinery: the task keeps holding
    its per-agent concurrency slot in "stopping"
    (SLOT_HOLDING_TASK_STATES), the dialer re-sends mission_stop across
    reconnects (services.dialer._pending_stops), and the agent's
    mission_status frames drive the terminal transition — nothing in the
    frame handlers had to change.

    Audit: reuses the `mission_stop_requested` kind WITH agent_cn set
    (the whole-mission row carries no agent_cn and a "hosts" detail list
    of every task). Deliberate: the orphan sweep's stale-stop anchor
    (capture_lifecycle._stop_request_stale) matches exactly this action
    by mission_id and takes the latest row — a fresh per-host stop
    extends the grace window like any other stop request instead of
    silently dodging it."""
    task = next((t for t in mission.tasks if t.agent_cn == agent_cn), None)
    if task is None:
        raise HTTPException(status_code=404, detail="Host not part of this mission")
    if task.state in TERMINAL_TASK_STATES:
        raise HTTPException(status_code=409, detail=f"task already {task.state}")
    task.state = STOPPING_TASK_STATE
    capture_audit.record_audit(
        db,
        "mission_stop_requested",
        actor_user_id=owner_user.id,
        mission_id=mission.id,
        agent_cn=agent_cn,
        detail={"hosts": [agent_cn]},
    )
    db.commit()
    return mission


def compute_mission_state(tasks) -> str:
    """Aggregate task states into the mission state (pure function).

    Any active task (or a task in the NV-internal "stopping" state — the
    mission is still live until the agent confirms) keeps the mission
    active: "pending" only while no task has moved past pending, else
    "running". All-terminal missions take the worst outcome:
    failed > orphaned > stopped > completed — with ONE deliberate
    exception: a terminal "stopped" that merely CONFIRMED a user-initiated
    stop (task.stopped_by_user, set by the dialer's stop-confirmation
    handlers) aggregates as "completed", so a capture the operator ended
    on purpose reads as a finished capture. "stopped" remains the
    aggregate for abnormal ends only (an agent reporting stopped OUTSIDE
    a user stop — SIGTERM/panic), and it still wins over a user-stopped
    task's "completed" (worst outcome wins, an abnormal stop is never
    hidden behind a "completed").
    """
    states = [task.state for task in tasks]
    if any(
        state in ACTIVE_TASK_STATES or state == STOPPING_TASK_STATE for state in states
    ):
        return (
            "running"
            if any(
                state in ("starting", "running") or state == STOPPING_TASK_STATE
                for state in states
            )
            else "pending"
        )
    effective = [
        "completed"
        if task.state == "stopped" and _confirmed_user_stop(task)
        else task.state
        for task in tasks
    ]
    for state in _TERMINAL_PRIORITY:
        if state in effective:
            return state
    return "completed"


def _confirmed_user_stop(task) -> bool:
    """True when the task's terminal "stopped" state answered a
    user-initiated stop (getattr keeps duck-typed state-only task stubs
    working — tests aggregate plain state holders)."""
    return bool(getattr(task, "stopped_by_user", False))


def settle_mission(mission: CaptureMission) -> None:
    """Recompute the aggregate state + stamp ended_at when every task is
    terminal — the shared tail of every agent-frame handler (dialer) and
    the orphan sweep (capture_lifecycle)."""
    mission.state = compute_mission_state(mission.tasks)
    if mission.state in TERMINAL_TASK_STATES and mission.ended_at is None:
        mission.ended_at = datetime.now(UTC)


# ── Validation helpers (raise, never write) ────────────────────────────


def _validate_task(db: DbSession, task) -> CaptureAgent:
    """Validate one per-host task against the agent's registry row.
    Returns the agent row (the pre-flight's online check reads its
    status) — raises HTTPException on any failure."""
    agent = db.query(CaptureAgent).filter(CaptureAgent.cn == task.agent_cn).first()
    if agent is None:
        raise HTTPException(status_code=400, detail=f"unknown agent CN={task.agent_cn}")
    if not agent.listen_addr or not agent.listen_port:
        # NV is always the dialer (decision #11) — without a listen
        # endpoint there is nothing to dial.
        raise HTTPException(
            status_code=400, detail=f"agent {task.agent_cn} has no listen endpoint"
        )
    manifest = agent.approved_manifest
    if not isinstance(manifest, dict):
        # Conservative: no manifest means nothing is approved, so nothing
        # is capturable on this host.
        raise HTTPException(
            status_code=400, detail=f"agent {task.agent_cn} has no approved manifest"
        )
    _validate_filter(task.filter, manifest, task.agent_cn)
    _validate_interfaces(agent, task)
    return agent


def _pre_flight_task(db: DbSession, task) -> PreFlightIssue | None:
    """One task's pre-flight (frozen decision #6): the registry-row
    checks of _validate_task PLUS the agent status must be "online".
    Returns a schema-validated PreFlightIssue for the 400 reason list,
    None when the host is ready."""
    try:
        agent = _validate_task(db, task)
    except HTTPException as exc:
        return PreFlightIssue(agent_cn=task.agent_cn, reason=str(exc.detail))
    if agent.status != "online":
        return PreFlightIssue(
            agent_cn=task.agent_cn,
            reason=f"agent not online (status: {agent.status})",
        )
    return None


def _validate_filter(flt: MissionFilter, manifest: dict, agent_cn: str) -> None:
    """Filter checks mirroring the agent's allowlist refusals.

    v1.14.3 deviation (user decision 2026-12-07): capture_all is DERIVED
    from an empty ports list — the UI no longer sends a checkbox state.
    Empty ports = no port filter = all traffic, gated by the manifest's
    allow_unfiltered_capture exactly like an explicit capture_all=true
    (PROTOCOL.md §9 — the agent refuses with the same code otherwise).
    """
    if flt.capture_all or not flt.ports:
        # Explicit or derived unfiltered capture: one shared manifest gate.
        if not manifest.get("allow_unfiltered_capture"):
            raise HTTPException(
                status_code=400,
                detail=f"unfiltered capture not allowed for agent {agent_cn}",
            )
    approved_ports = manifest.get("approved_ports") or []
    for port in flt.ports or []:
        if not 1 <= port <= 65535:
            raise HTTPException(status_code=400, detail=f"port {port} out of range 1-65535")
        if port not in approved_ports:
            raise HTTPException(
                status_code=400, detail=f"port {port} not approved for agent {agent_cn}"
            )
    if flt.capture_all and not manifest.get("allow_unfiltered_capture"):
        raise HTTPException(
            status_code=400,
            detail=f"unfiltered capture not allowed for agent {agent_cn}",
        )
    _validate_hosts(flt.hosts)


def _validate_hosts(hosts: list[str] | None) -> None:
    """hosts: bare IP addresses only (no CIDR in v1), one address family
    (PROTOCOL.md §8 — the agent's matcher cannot mix families)."""
    if not hosts:
        return
    families: set[int] = set()
    for host in hosts:
        try:
            families.add(ipaddress.ip_address(host).version)
        except ValueError:
            raise HTTPException(
                status_code=400, detail=f"filter host {host} is not a bare IP address"
            ) from None
    if len(families) > 1:
        raise HTTPException(
            status_code=400, detail="filter hosts must be a single address family"
        )


def _validate_interfaces(agent: CaptureAgent, task) -> None:
    """Requested interfaces must exist on THIS host's capability sheet —
    filters are composed only from what the agent itself reported.

    v1.14.3 deviation (user decision 2026-12-07): interfaces=null (empty
    selection) is accepted and means ALL approved interfaces — the agent
    resolves them from its allowlist manifest at offer time (PROTOCOL.md
    §9); null is not a refusal.
    """
    if task.interfaces is None:
        return
    reported: set[str] = set()
    capabilities = agent.capabilities
    if isinstance(capabilities, dict):
        for iface in capabilities.get("interfaces") or []:
            if isinstance(iface, dict) and iface.get("name"):
                reported.add(str(iface["name"]))
    for name in task.interfaces:
        if name not in reported:
            raise HTTPException(
                status_code=400,
                detail=f"interface {name} not reported by agent {agent.cn}",
            )


def _check_concurrency_cap(db: DbSession, agent_cns: list[str]) -> None:
    """Per-agent concurrency cap (decision #20): every new mission adds
    one active task per host; refuse if that would exceed the cap. A
    stopping mission still holds its slot (the agent has not confirmed
    the stop yet — SLOT_HOLDING_TASK_STATES)."""
    cap = settings.capture_max_concurrent_per_agent
    active = (
        db.query(CaptureMissionTask.agent_cn, func.count(CaptureMissionTask.id))
        .join(CaptureMission, CaptureMissionTask.mission_id == CaptureMission.id)
        .filter(
            CaptureMissionTask.agent_cn.in_(agent_cns),
            CaptureMissionTask.state.in_(SLOT_HOLDING_TASK_STATES),
        )
        .group_by(CaptureMissionTask.agent_cn)
        .all()
    )
    counts = {agent_cn: count for agent_cn, count in active}
    for agent_cn in agent_cns:
        if counts.get(agent_cn, 0) + 1 > cap:
            raise HTTPException(
                status_code=409,
                detail=f"agent {agent_cn} busy: concurrency cap {cap} reached",
            )
