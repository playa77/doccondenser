"""Tests for ConfigStore: defaults, permissions, round-trip, validation."""

import json
import os
import stat

import pytest

from doccondenser.config.store import ConfigStore
from doccondenser.domain.errors import ConfigError
from doccondenser.domain.models import (
    AppConfig,
    ProviderConfig,
)


def make_store(tmp_path):
    return ConfigStore(tmp_path / "config.json")


class TestDefaultCreation:
    def test_missing_file_creates_defaults_and_writes(self, tmp_path):
        store = make_store(tmp_path)
        config = store.load()
        assert (tmp_path / "config.json").exists()
        assert config.model_id == "z-ai/glm-5.3-flash"
        assert config.active_provider == "openrouter"
        assert config.last_ratios == [10]
        assert config.last_folder == ""
        assert config.ratio_tolerance_pct == 15
        assert config.max_ratio_retries == 2
        assert config.context_window_tokens == 32000
        assert config.request_timeout_sec == 120
        assert set(config.providers) == {"openrouter", "opencode_go"}

    def test_created_file_and_dir_permissions(self, tmp_path):
        store = make_store(tmp_path)
        store.load()
        assert stat.S_IMODE(os.stat(tmp_path / "config.json").st_mode) == 0o600
        assert stat.S_IMODE(os.stat(tmp_path).st_mode) == 0o700

    def test_load_second_time_is_stable(self, tmp_path):
        store = make_store(tmp_path)
        first = store.load()
        second = store.load()
        assert first == second


class TestRoundTrip:
    def test_save_load_preserves_fields(self, tmp_path):
        store = make_store(tmp_path)
        config = store.load()
        updated = type(config)(
            schema_version=2,
            active_provider="opencode_go",
            model_id="some/other-model",
            last_folder="/mnt/share/docs",
            last_ratios=[5, 10, 20],
            ratio_tolerance_pct=20,
            max_ratio_retries=1,
            context_window_tokens=64000,
            request_timeout_sec=60,
            providers=config.providers,
        )
        store.save(updated)
        reloaded = ConfigStore(tmp_path / "config.json").load()
        assert reloaded == updated
        assert reloaded.active_provider == "opencode_go"
        assert reloaded.last_ratios == [5, 10, 20]
        assert reloaded.model_id == "some/other-model"
        assert reloaded.last_folder == "/mnt/share/docs"
        assert reloaded.context_window_tokens == 64000

    def test_saved_file_stays_0600(self, tmp_path):
        store = make_store(tmp_path)
        config = store.load()
        store.save(config)
        assert stat.S_IMODE(os.stat(tmp_path / "config.json").st_mode) == 0o600

    def test_save_persists_api_key(self, tmp_path):
        store = make_store(tmp_path)
        config = store.load()
        providers = dict(config.providers)
        providers["openrouter"] = ProviderConfig(
            id="openrouter",
            label="OpenRouter",
            base_url="https://openrouter.ai/api/v1",
            api_key="sk-test-123",
        )
        updated = AppConfig(
            schema_version=config.schema_version,
            active_provider=config.active_provider,
            model_id=config.model_id,
            last_folder=config.last_folder,
            last_ratios=config.last_ratios,
            ratio_tolerance_pct=config.ratio_tolerance_pct,
            max_ratio_retries=config.max_ratio_retries,
            context_window_tokens=config.context_window_tokens,
            request_timeout_sec=config.request_timeout_sec,
            providers=providers,
        )
        store.save(updated)
        raw = json.loads((tmp_path / "config.json").read_text())
        assert raw["providers"]["openrouter"]["api_key"] == "sk-test-123"
        assert updated.providers["openrouter"].api_key == "sk-test-123"


class TestValidation:
    def write_raw(self, tmp_path, mutate):
        """Create defaults via the production path, mutate, write back."""
        path = tmp_path / "config.json"
        store = make_store(tmp_path)
        raw = json.loads(store.load() and path.read_text())
        mutate(raw)
        path.write_text(json.dumps(raw))
        return path

    def test_malformed_json_raises_config_error(self, tmp_path):
        path = tmp_path / "config.json"
        path.write_text("{not valid json")
        with pytest.raises(ConfigError, match="config.json"):
            ConfigStore(path).load()

    def test_unknown_active_provider_rejected(self, tmp_path):
        path = self.write_raw(
            tmp_path, lambda raw: raw.update(active_provider="anthropic")
        )
        with pytest.raises(ConfigError):
            ConfigStore(path).load()

    def test_invalid_last_ratio_rejected(self, tmp_path):
        path = self.write_raw(tmp_path, lambda raw: raw.update(last_ratios=[7]))
        with pytest.raises(ConfigError):
            ConfigStore(path).load()

    def test_last_ratios_must_be_list_of_int(self, tmp_path):
        path = self.write_raw(tmp_path, lambda raw: raw.update(last_ratios="10"))
        with pytest.raises(ConfigError):
            ConfigStore(path).load()

    def test_last_ratios_empty_allowed(self, tmp_path):
        path = self.write_raw(tmp_path, lambda raw: raw.update(last_ratios=[]))
        config = ConfigStore(path).load()
        assert config.last_ratios == []

    def test_missing_provider_key_rejected(self, tmp_path):
        path = self.write_raw(
            tmp_path, lambda raw: raw["providers"].pop("opencode_go")
        )
        with pytest.raises(ConfigError):
            ConfigStore(path).load()

    def test_insecure_base_url_rejected(self, tmp_path):
        path = self.write_raw(
            tmp_path,
            lambda raw: raw["providers"]["openrouter"].update(
                base_url="http://evil.example.com/v1"
            ),
        )
        with pytest.raises(ConfigError, match="https"):
            ConfigStore(path).load()

    def test_localhost_http_allowed(self, tmp_path):
        path = self.write_raw(
            tmp_path,
            lambda raw: raw["providers"]["openrouter"].update(
                base_url="http://127.0.0.1:1234/v1"
            ),
        )
        config = ConfigStore(path).load()
        assert config.providers["openrouter"].base_url == "http://127.0.0.1:1234/v1"

    def test_localhost_lookalike_rejected(self, tmp_path):
        path = self.write_raw(
            tmp_path,
            lambda raw: raw["providers"]["openrouter"].update(
                base_url="http://localhost.evil.example.com/v1"
            ),
        )
        with pytest.raises(ConfigError, match="https"):
            ConfigStore(path).load()

    def test_unknown_schema_version_rejected(self, tmp_path):
        path = self.write_raw(tmp_path, lambda raw: raw.update(schema_version=99))
        with pytest.raises(ConfigError):
            ConfigStore(path).load()

    def test_schema_v1_and_v2_accepted(self, tmp_path):
        for version in (1, 2):
            path = self.write_raw(
                tmp_path, lambda raw, v=version: raw.update(schema_version=v)
            )
            ConfigStore(path).load()  # must not raise

    def test_tolerance_out_of_range_rejected(self, tmp_path):
        path = self.write_raw(
            tmp_path, lambda raw: raw.update(ratio_tolerance_pct=90)
        )
        with pytest.raises(ConfigError):
            ConfigStore(path).load()

    def test_default_config_helper(self, tmp_path):
        store = make_store(tmp_path)
        assert store.default_config() == store.load()


class TestV1Migration:
    """Dan's existing v1 config (last_ratio: int) must survive the upgrade."""

    def test_v1_last_ratio_migrates_to_list(self, tmp_path):
        path = tmp_path / "config.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "active_provider": "openrouter",
            "model_id": "z-ai/glm-5.3-flash",
            "last_folder": "/mnt/books",
            "last_ratio": 20,
            "ratio_tolerance_pct": 15,
            "max_ratio_retries": 2,
            "context_window_tokens": 32000,
            "request_timeout_sec": 120,
            "providers": {
                "openrouter": {"label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "api_key": "sk-kept"},
                "opencode_go": {"label": "OpenCode Go", "base_url": "https://api.opencode.ai/v1", "api_key": ""},
            },
        }))
        config = ConfigStore(path).load()
        assert config.last_ratios == [20]
        assert config.providers["openrouter"].api_key == "sk-kept"
        # Round-trip: saving upgrades the file to v2 with the list form.
        store = ConfigStore(path)
        store.save(config)
        raw = json.loads(path.read_text())
        assert raw["schema_version"] == 2
        assert raw["last_ratios"] == [20]
        assert "last_ratio" not in raw


class TestEnvOverride:
    def test_doccondenser_config_path_env(self, tmp_path, monkeypatch):
        """Spec §4.1: DOCCONDENSER_CONFIG_PATH redirects ConfigStore (#review-6)."""
        custom = tmp_path / "custom-dir" / "custom.json"
        monkeypatch.setenv("DOCCONDENSER_CONFIG_PATH", str(custom))
        store = ConfigStore()
        assert store.config_path == custom
        config = store.load()
        assert custom.exists()
        assert config.model_id == "z-ai/glm-5.3-flash"
