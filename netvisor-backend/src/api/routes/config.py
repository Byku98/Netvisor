"""Public app configuration endpoint.

Exposes NON-SECRET runtime config to the frontend. The Google OAuth client
ID is public by design (Google enforces security via Authorized JavaScript
origins + backend ID-token verification, not by hiding the ID).
Secrets (JWT keys, OAuth secrets) never appear here.
"""

from fastapi import APIRouter

from src.config import APP_VERSION, SEARCH_FIELDS, settings
from src.schemas.config import AppConfigResponse

router = APIRouter()


@router.get("/config", response_model=AppConfigResponse)
def get_app_config():
    """Public runtime config — same endpoint serves localhost and production."""
    return {
        "version": APP_VERSION,
        "googleClientId": settings.google_client_id or "",
        # Frontend dropzone mirrors this limit so the user sees it BEFORE
        # uploading (single source of truth: NETVISOR_MAX_UPLOAD_BYTES)
        "maxUploadBytes": settings.max_upload_bytes,
        # Multi-file upload bundle cap (single source of truth:
        # NETVISOR_MAX_BUNDLE_BYTES) — FE dropzone enforces it at add time
        "maxBundleBytes": settings.max_bundle_bytes,
        # Fields the packet searchbar matches (single source of truth for
        # the FE hint: "Searches: packet info, IPs, ports, protocol")
        "searchFields": SEARCH_FIELDS,
        # GA4 Measurement ID (env-gated, demo-only by policy). Empty string
        # = analytics OFF — the FE loads gtag.js only when non-empty.
        "ga4MeasurementId": settings.ga4_measurement_id or "",
        # Live-capture mission caps (single source of truth:
        # NETVISOR_CAPTURE_* env) — the mission composer renders its
        # duration/host/byte limits from these instead of hardcoding.
        "maxMissionDurationSec": settings.capture_max_mission_duration_sec,
        "maxHostsPerMission": settings.capture_max_hosts_per_mission,
        # The PER-MISSION byte budget that splits evenly across the
        # mission's hosts (issue #29).
        "maxMissionBytes": settings.capture_max_mission_bytes_total,
    }
