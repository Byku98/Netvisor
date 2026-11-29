"""Tests for the .env.ga4 env-file layering (GA4 CI delivery mechanism).

The release pipeline uploads a one-line .env.ga4 fragment next to the
server-side .env (from the GA4_MEASUREMENT_ID GitHub secret); Settings loads
both files, with .env.ga4 winning and real env vars beating both. These tests
drive the pydantic-settings `_env_file` override so no real repo .env or env
state is touched.
"""

from pathlib import Path

from src.config import Settings


def _settings_from_env_file(monkeypatch, path: Path | tuple) -> Settings:
    """Instantiate Settings against explicit env-file path(s).

    The shared conftest pins NETVISOR_GA4_MEASUREMENT_ID="" in os.environ,
    and real env vars always beat dotenv files — remove it so the dotenv
    layer under test actually speaks.
    """
    monkeypatch.delenv("NETVISOR_GA4_MEASUREMENT_ID", raising=False)
    return Settings(_env_file=path)


def test_env_ga4_file_sets_measurement_id(tmp_path, monkeypatch):
    """A .env.ga4 fragment carrying the ID feeds ga4_measurement_id."""
    env_ga4 = tmp_path / ".env.ga4"
    env_ga4.write_text("NETVISOR_GA4_MEASUREMENT_ID=G-TEST123\n", encoding="utf-8")
    settings = _settings_from_env_file(monkeypatch, env_ga4)
    assert settings.ga4_measurement_id == "G-TEST123"


def test_missing_env_ga4_file_is_ignored(tmp_path, monkeypatch):
    """A nonexistent .env.ga4 is silently ignored — default (analytics off)."""
    missing = tmp_path / ".env.ga4"  # never written
    settings = _settings_from_env_file(monkeypatch, missing)
    assert settings.ga4_measurement_id == ""


def test_env_ga4_overrides_base_env_file(tmp_path, monkeypatch):
    """Tuple order guarantee: .env.ga4 wins over .env for the same var."""
    env_base = tmp_path / ".env"
    env_base.write_text("NETVISOR_GA4_MEASUREMENT_ID=FROM-BASE\n", encoding="utf-8")
    env_ga4 = tmp_path / ".env.ga4"
    env_ga4.write_text("NETVISOR_GA4_MEASUREMENT_ID=FROM-GA4\n", encoding="utf-8")
    settings = _settings_from_env_file(monkeypatch, (env_base, env_ga4))
    assert settings.ga4_measurement_id == "FROM-GA4"
