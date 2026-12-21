"""Full NETVISOR_* env parametrization audit (issue #46).

Pins the defaults of the settings introduced by the audit (zero behavior
change when env is unset — every new default equals the historical
hardcoded value) and proves the env override is honored for each.
Pattern: Settings(_env_file=None) reads os.environ only — the same
isolation as the .env.ga4 layering tests.
"""

from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

import src.config as config_module
from src.config import Settings, settings

# Conftest pins the per-store paths in os.environ BEFORE src.config is
# imported; the derivation tests below need them deleted so a parent
# override can derive them (monkeypatch restores them after every test).
_PATH_ENV_VARS = [
    "NETVISOR_BASE_DIR",
    "NETVISOR_DATA_DIR",
    "NETVISOR_DB_PATH",
    "NETVISOR_PCAP_DIR",
    "NETVISOR_PCAPSTORE_DIR",
    "NETVISOR_TOPOLOGY_DIR",
    "NETVISOR_CAPTURE_CA_DIR",
    "NETVISOR_CAPTURE_CHUNKS_DIR",
    "NETVISOR_LOG_DIR",
]


@pytest.fixture()
def clean_path_env(monkeypatch):
    """Remove the path-related env vars for one test."""
    for var in _PATH_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


# ── Defaults (zero behavior change when env is unset) ───────────────────


def test_new_settings_defaults(clean_path_env):
    """Every audit-era default equals the historical hardcoded value."""
    settings = Settings(_env_file=None)
    assert settings.cookie_secure is None  # auto: auth cookie HTTPS-detect, anon never
    assert settings.cookie_samesite == "lax"
    assert settings.anon_retention_hours == 24
    assert settings.tshark_path == ""
    assert settings.mergecap_path == ""
    assert settings.log_dir == Path(config_module.__file__).resolve().parent.parent / "logs"
    assert settings.log_level == "DEBUG"
    assert settings.log_max_bytes == 10 * 1024 * 1024
    assert settings.log_backup_count == 5


def test_unset_env_keeps_historical_derived_paths(clean_path_env):
    """With no path env vars set, every derived path is exactly the
    historical default (base_dir -> data_dir -> per-store paths)."""
    s = Settings(_env_file=None)
    default_base = Path(config_module.__file__).resolve().parent.parent
    data = default_base / "data"
    assert s.base_dir == default_base
    assert s.data_dir == data
    assert s.db_path == data / "netvisor.db"
    assert s.pcap_dir == data / "pcaps"
    assert s.pcapstore_dir == data / "pcapstore"
    assert s.topology_dir == data / "topology"
    assert s.capture_ca_dir == data / "capture-ca"
    assert s.capture_chunks_dir == data / "capture-chunks"


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_base_dir_means_unset(clean_path_env, monkeypatch, blank):
    """Empty/whitespace NETVISOR_BASE_DIR behaves as unset — before the
    blank normalizer it silently became Path(".") (issue #46 review)."""
    monkeypatch.setenv("NETVISOR_BASE_DIR", blank)
    s = Settings(_env_file=None)
    default_base = Path(config_module.__file__).resolve().parent.parent
    assert s.base_dir == default_base
    assert s.data_dir == default_base / "data"
    assert s.db_path == default_base / "data" / "netvisor.db"


def test_blank_env_pins_load_as_defaults(clean_path_env, monkeypatch):
    """The conftest dev-shell-leak pins (empty string for every new var)
    must load as the defaults — a blank value behaves as unset, never a
    config error (before the blank normalizer the Literal/int/Path pins
    failed the settings load)."""
    for var in [
        "NETVISOR_COOKIE_SECURE",
        "NETVISOR_COOKIE_SAMESITE",
        "NETVISOR_ANON_RETENTION_HOURS",
        "NETVISOR_LOG_DIR",
        "NETVISOR_LOG_LEVEL",
        "NETVISOR_LOG_MAX_BYTES",
        "NETVISOR_LOG_BACKUP_COUNT",
        "NETVISOR_TSHARK_PATH",
        "NETVISOR_MERGECAP_PATH",
    ]:
        monkeypatch.setenv(var, "")
    s = Settings(_env_file=None)
    assert s.cookie_secure is None
    assert s.cookie_samesite == "lax"
    assert s.anon_retention_hours == 24
    assert s.tshark_path == ""
    assert s.mergecap_path == ""
    assert s.log_dir == Path(config_module.__file__).resolve().parent.parent / "logs"
    assert s.log_level == "DEBUG"
    assert s.log_max_bytes == 10 * 1024 * 1024
    assert s.log_backup_count == 5


# ── Derived-path env overrides (issue #46: base_dir must relocate the
#    whole tree — the pre-audit behavior froze child defaults) ───────────


def test_base_dir_env_relocates_every_derived_path(clean_path_env, monkeypatch, tmp_path):
    base = tmp_path / "netvisor"
    monkeypatch.setenv("NETVISOR_BASE_DIR", str(base))
    s = Settings(_env_file=None)
    assert s.base_dir == base
    assert s.data_dir == base / "data"
    assert s.db_path == base / "data" / "netvisor.db"
    assert s.pcap_dir == base / "data" / "pcaps"
    assert s.pcapstore_dir == base / "data" / "pcapstore"
    assert s.topology_dir == base / "data" / "topology"
    assert s.capture_ca_dir == base / "data" / "capture-ca"
    assert s.capture_chunks_dir == base / "data" / "capture-chunks"


def test_data_dir_env_relocates_child_paths_only(clean_path_env, monkeypatch, tmp_path):
    data = tmp_path / "storage"
    monkeypatch.setenv("NETVISOR_DATA_DIR", str(data))
    s = Settings(_env_file=None)
    assert s.data_dir == data
    assert s.base_dir == Path(config_module.__file__).resolve().parent.parent
    assert s.db_path == data / "netvisor.db"
    assert s.pcap_dir == data / "pcaps"
    assert s.pcapstore_dir == data / "pcapstore"
    assert s.topology_dir == data / "topology"
    assert s.capture_ca_dir == data / "capture-ca"
    assert s.capture_chunks_dir == data / "capture-chunks"


def test_explicit_child_path_beats_derivation(clean_path_env, monkeypatch, tmp_path):
    """An explicit per-store env var wins over the parent derivation."""
    monkeypatch.setenv("NETVISOR_DATA_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("NETVISOR_DB_PATH", str(tmp_path / "elsewhere" / "nv.db"))
    s = Settings(_env_file=None)
    assert s.db_path == tmp_path / "elsewhere" / "nv.db"
    assert s.pcap_dir == tmp_path / "storage" / "pcaps"
    assert s.topology_dir == tmp_path / "storage" / "topology"


def test_base_dir_derivation_not_confused_by_child_env(clean_path_env, monkeypatch, tmp_path):
    """BASE_DIR set together with ALL child overrides: children keep their
    own values (the composition the Docker image and compose file use)."""
    monkeypatch.setenv("NETVISOR_BASE_DIR", str(tmp_path / "root"))
    monkeypatch.setenv("NETVISOR_DATA_DIR", str(tmp_path / "data"))
    s = Settings(_env_file=None)
    assert s.base_dir == tmp_path / "root"
    assert s.data_dir == tmp_path / "data"
    assert s.db_path == tmp_path / "data" / "netvisor.db"


# ── Cookie flags (NETVISOR_COOKIE_SECURE / NETVISOR_COOKIE_SAMESITE) ────


@pytest.mark.parametrize(
    "env_value,expected",
    [("true", True), ("True", True), ("1", True), ("false", False), ("0", False)],
)
def test_cookie_secure_env_override(monkeypatch, env_value, expected):
    monkeypatch.setenv("NETVISOR_COOKIE_SECURE", env_value)
    assert Settings(_env_file=None).cookie_secure is expected


def test_cookie_secure_unset_is_auto(clean_path_env):
    assert Settings(_env_file=None).cookie_secure is None


def test_cookie_secure_empty_value_is_auto(monkeypatch):
    """Empty string (hosting-panel quirk: stripped values) = auto-detect,
    identical to unset — must not fail the settings load."""
    monkeypatch.setenv("NETVISOR_COOKIE_SECURE", "")
    assert Settings(_env_file=None).cookie_secure is None
    monkeypatch.setenv("NETVISOR_COOKIE_SECURE", "  ")
    assert Settings(_env_file=None).cookie_secure is None


def test_cookie_samesite_env_override(monkeypatch):
    monkeypatch.setenv("NETVISOR_COOKIE_SAMESITE", "strict")
    assert Settings(_env_file=None).cookie_samesite == "strict"


def test_cookie_samesite_invalid_value_fails_loudly(monkeypatch):
    """A typo'd SameSite value fails the settings load instead of silently
    sending SameSite=lax (a deploy-time misconfiguration must be loud)."""
    monkeypatch.setenv("NETVISOR_COOKIE_SAMESITE", "sideways")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


# ── Anonymous retention (NETVISOR_ANON_RETENTION_HOURS) ─────────────────


def test_anon_retention_env_override(monkeypatch):
    monkeypatch.setenv("NETVISOR_ANON_RETENTION_HOURS", "48")
    assert Settings(_env_file=None).anon_retention_hours == 48


def test_anon_retention_helper_drives_cookie_max_age(monkeypatch):
    """The cookie max-age and the row expiry derive from the SAME setting,
    so they can never drift apart."""
    from src.api.routes.pcap import _anon_retention

    monkeypatch.setattr(settings, "anon_retention_hours", 48)
    retention = _anon_retention()
    assert retention == timedelta(hours=48)
    assert int(retention.total_seconds()) == 48 * 3600


# ── Explicit binary paths (NETVISOR_TSHARK_PATH / MERGECAP_PATH) ────────


def test_tshark_path_env_override(monkeypatch):
    monkeypatch.setenv("NETVISOR_TSHARK_PATH", "/opt/wireshark/tshark")
    assert Settings(_env_file=None).tshark_path == "/opt/wireshark/tshark"


def test_mergecap_path_env_override(monkeypatch):
    monkeypatch.setenv("NETVISOR_MERGECAP_PATH", "/opt/wireshark/mergecap")
    assert Settings(_env_file=None).mergecap_path == "/opt/wireshark/mergecap"


def test_find_tshark_honors_explicit_override(monkeypatch):
    from src.services import tshark as tshark_module

    monkeypatch.setattr(settings, "tshark_path", " /custom/tshark ")
    assert tshark_module._find_tshark() == "/custom/tshark"


def test_find_tshark_blank_env_falls_back_to_auto_detect(monkeypatch):
    from src.services import tshark as tshark_module

    monkeypatch.setattr(settings, "tshark_path", "   ")
    monkeypatch.setattr(tshark_module.shutil, "which", lambda name: None)
    monkeypatch.setattr(tshark_module, "_WINDOWS_TSHARK_PATHS", [])
    assert tshark_module._find_tshark() == "tshark"


def test_find_mergecap_honors_explicit_override(monkeypatch):
    from src.services.pcap_merge import find_mergecap

    monkeypatch.setattr(settings, "mergecap_path", "/custom/mergecap")
    assert find_mergecap() == "/custom/mergecap"


def test_find_mergecap_blank_env_falls_back_to_auto_detect(monkeypatch):
    from src.services import pcap_merge as pcap_merge_module

    monkeypatch.setattr(settings, "mergecap_path", "")
    monkeypatch.setattr(pcap_merge_module.shutil, "which", lambda name: None)
    monkeypatch.setattr(pcap_merge_module, "_WINDOWS_MERGECAP_PATHS", [])
    assert pcap_merge_module.find_mergecap() is None


# ── Log dir (NETVISOR_LOG_DIR) ──────────────────────────────────────────


def test_log_dir_env_override(clean_path_env, monkeypatch, tmp_path):
    monkeypatch.setenv("NETVISOR_LOG_DIR", str(tmp_path / "var" / "log"))
    assert Settings(_env_file=None).log_dir == tmp_path / "var" / "log"


def test_log_level_and_rotation_env_overrides(monkeypatch):
    """Issue #31 knobs are standalone NETVISOR_* overrides."""
    monkeypatch.setenv("NETVISOR_LOG_LEVEL", "info")
    monkeypatch.setenv("NETVISOR_LOG_MAX_BYTES", "2097152")
    monkeypatch.setenv("NETVISOR_LOG_BACKUP_COUNT", "3")
    s = Settings(_env_file=None)
    assert s.log_level == "INFO"
    assert s.log_max_bytes == 2097152
    assert s.log_backup_count == 3


def test_logging_module_uses_settings_log_dir():
    """logging.py's file handler dir is wired to the setting (NETVISOR_LOG_DIR)."""
    from src.logging import LOG_DIR

    assert LOG_DIR == Path(settings.log_dir)
