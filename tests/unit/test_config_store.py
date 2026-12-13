"""Tests for ConfigStore: defaults, permissions, round-trip, validation.

Provider realities verified live on 2026-12-01:
- OpenRouter base URL: https://openrouter.ai/api/v1; model IDs are
  vendor-prefixed (``vendor/model``).
- OpenCode Go base URL: https://opencode.ai/inference/go/openai/v1; model IDs
  are bare (no vendor prefix). The previously shipped default
  (``https://api.opencode.ai/v1``) was a wrong assumption and must be
  migrated on load.
"""

import json
import os
import stat
from dataclasses import replace

import pytest

from doccondenser.config.store import ConfigStore
from doccondenser.domain.errors import ConfigError
from doccondenser.domain.models import (
    AppConfig,
    ProviderConfig,
)

OPENROUTER_URL = "https://openrouter.ai/api/v1"
GO_URL = "https://opencode.ai/inference/go/openai/v1"


def make_store(tmp_path):
    return ConfigStore(tmp_path / "config.json")


class TestV12AdditiveFields:
    """v1.2 fields: last_words_target, last_web_url, exa_api_key, hermes_command."""

    def test_defaults_for_new_fields(self, tmp_path):
        config = make_store(tmp_path).load()
        assert config.last_words_target == 0
        assert config.last_web_url == ""
        assert config.exa_api_key == ""
        assert config.hermes_command == "hermes"

    def test_v1_1_file_without_new_keys_loads_with_defaults(self, tmp_path):
        """Review-focus: a v1.1 config (no v1.2 keys) must load unchanged."""
        store = make_store(tmp_path)
        store.load()
        raw = json.loads((tmp_path / "config.json").read_text())
        for key in (
            "last_words_target", "last_web_url", "exa_api_key", "hermes_command",
        ):
            del raw[key]
        (tmp_path / "config.json").write_text(json.dumps(raw))
        loaded = store.load()
        assert loaded.last_words_target == 0
        assert loaded.last_web_url == ""
        assert loaded.exa_api_key == ""
        assert loaded.hermes_command == "hermes"

    def test_round_trip_new_fields(self, tmp_path):
        store = make_store(tmp_path)
        config = replace(
            store.load(),
            last_words_target=300,
            last_web_url="https://example.com/article",
            exa_api_key="exa-key-123",
            hermes_command="/usr/local/bin/hermes",
        )
        store.save(config)
        reloaded = ConfigStore(tmp_path / "config.json").load()
        assert reloaded.last_words_target == 300
        assert reloaded.last_web_url == "https://example.com/article"
        assert reloaded.exa_api_key == "exa-key-123"
        assert reloaded.hermes_command == "/usr/local/bin/hermes"

    @pytest.mark.parametrize("bad", (15, 19, 10001, -1))
    def test_words_target_out_of_range_rejected(self, tmp_path, bad):
        store = make_store(tmp_path)
        config = replace(store.load(), last_words_target=bad)
        with pytest.raises(ConfigError):
            store.save(config)

    def test_words_target_zero_allowed(self, tmp_path):
        store = make_store(tmp_path)
        store.save(replace(store.load(), last_words_target=0))

    @pytest.mark.parametrize("field", ("last_web_url", "exa_api_key", "hermes_command"))
    def test_string_fields_reject_non_strings(self, tmp_path, field):
        store = make_store(tmp_path)
        config = replace(store.load(), **{field: 123})
        with pytest.raises(ConfigError):
            store.save(config)

    def test_hermes_command_blank_rejected(self, tmp_path):
        store = make_store(tmp_path)
        config = replace(store.load(), hermes_command="   ")
        with pytest.raises(ConfigError):
            store.save(config)


class TestDefaultCreation:
    def test_missing_file_creates_defaults_and_writes(self, tmp_path):
        store = make_store(tmp_path)
        config = store.load()
        assert (tmp_path / "config.json").exists()
        assert config.active_provider == "openrouter"
        assert config.model_id == "z-ai/glm-5.3-flash"  # mirror of active provider
        assert config.last_ratios == [10]
        assert config.last_folder == ""
        assert config.ratio_tolerance_pct == 15
        assert config.max_ratio_retries == 2
        assert config.context_window_tokens == 32000
        assert config.request_timeout_sec == 120
        assert set(config.providers) == {"openrouter", "opencode_go"}

    def test_provider_presets_are_current_and_verified(self, tmp_path):
        """Base URLs and per-provider model IDs match the live catalogs."""
        config = make_store(tmp_path).load()
        orc = config.providers["openrouter"]
        go = config.providers["opencode_go"]
        assert orc.base_url == OPENROUTER_URL
        assert go.base_url == GO_URL
        assert orc.model_id == "z-ai/glm-5.3-flash"  # vendor-prefixed (live list)
        assert go.model_id == "glm-5.3-flash"  # bare (live Go list)
        # Model ID namespaces never cross providers.
        assert "/" in orc.model_id and "/" not in go.model_id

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
    def make_config(self, tmp_path, active="openrouter", **provider_models):
        store = make_store(tmp_path)
        config = store.load()
        providers = dict(config.providers)
        for pid, model in provider_models.items():
            providers[pid] = replace_provider_model(providers[pid], model)
        active_model = provider_models.get(active, providers[active].model_id)
        return store, AppConfig(
            schema_version=config.schema_version,
            active_provider=active,
            model_id=active_model,
            last_folder="/mnt/share/docs",
            last_ratios=[5, 10, 20],
            ratio_tolerance_pct=20,
            max_ratio_retries=1,
            context_window_tokens=64000,
            request_timeout_sec=60,
            providers=providers,
        )

    def test_save_load_preserves_fields(self, tmp_path):
        store, updated = self.make_config(
            tmp_path, active="opencode_go", opencode_go="kimi-k3"
        )
        store.save(updated)
        reloaded = ConfigStore(tmp_path / "config.json").load()
        assert reloaded == updated
        assert reloaded.active_provider == "opencode_go"
        assert reloaded.providers["opencode_go"].model_id == "kimi-k3"
        assert reloaded.model_id == "kimi-k3"  # mirror follows active provider
        assert reloaded.last_ratios == [5, 10, 20]
        assert reloaded.last_folder == "/mnt/share/docs"
        assert reloaded.context_window_tokens == 64000

    def test_per_provider_models_survive_save_load(self, tmp_path):
        store, updated = self.make_config(
            tmp_path, openrouter="z-ai/glm-5.3", opencode_go="deepseek-v4-pro"
        )
        store.save(updated)
        reloaded = ConfigStore(tmp_path / "config.json").load()
        assert reloaded.providers["openrouter"].model_id == "z-ai/glm-5.3"
        assert reloaded.providers["opencode_go"].model_id == "deepseek-v4-pro"
        # Top-level is a mirror of the ACTIVE provider's model.
        assert reloaded.model_id == reloaded.providers[reloaded.active_provider].model_id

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
            base_url=OPENROUTER_URL,
            api_key="sk-test-123",
            model_id=providers["openrouter"].model_id,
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


def replace_provider_model(provider: ProviderConfig, model_id: str) -> ProviderConfig:
    from dataclasses import replace

    return replace(provider, model_id=model_id)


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


class TestModelIdValidation:
    """Model-ID namespaces differ per gateway (live-verified catalogs)."""

    def test_openrouter_model_without_slash_rejected(self, tmp_path):
        store = make_store(tmp_path)
        config = store.load()
        providers = dict(config.providers)
        providers["openrouter"] = replace_provider_model(
            providers["openrouter"], "glm-5.3-flash"  # bare: Go's namespace
        )
        bad = AppConfig(
            schema_version=config.schema_version,
            active_provider="openrouter",
            model_id="glm-5.3-flash",
            last_folder=config.last_folder,
            last_ratios=config.last_ratios,
            ratio_tolerance_pct=config.ratio_tolerance_pct,
            max_ratio_retries=config.max_ratio_retries,
            context_window_tokens=config.context_window_tokens,
            request_timeout_sec=config.request_timeout_sec,
            providers=providers,
        )
        with pytest.raises(ConfigError, match="vendor/model"):
            store.validate(bad)

    def test_opencode_model_with_slash_rejected(self, tmp_path):
        store = make_store(tmp_path)
        config = store.load()
        providers = dict(config.providers)
        providers["opencode_go"] = replace_provider_model(
            providers["opencode_go"], "z-ai/glm-5.3-flash"  # OpenRouter's namespace
        )
        bad = AppConfig(
            schema_version=config.schema_version,
            active_provider="opencode_go",
            model_id="z-ai/glm-5.3-flash",
            last_folder=config.last_folder,
            last_ratios=config.last_ratios,
            ratio_tolerance_pct=config.ratio_tolerance_pct,
            max_ratio_retries=config.max_ratio_retries,
            context_window_tokens=config.context_window_tokens,
            request_timeout_sec=config.request_timeout_sec,
            providers=providers,
        )
        with pytest.raises(ConfigError, match="bare"):
            store.validate(bad)

    def test_empty_provider_model_rejected(self, tmp_path):
        store = make_store(tmp_path)
        config = store.load()
        providers = dict(config.providers)
        providers["openrouter"] = replace_provider_model(providers["openrouter"], "   ")
        bad = AppConfig(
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
        with pytest.raises(ConfigError, match="non-empty"):
            store.validate(bad)


class TestLastYoutubeUrl:
    """YouTube source mode persists the last URL; older files load unchanged."""

    def test_load_ignores_missing_last_youtube_url(self, tmp_path):
        """A v2 file written before this feature must load with the default."""
        path = tmp_path / "config.json"
        path.write_text(json.dumps({
            "schema_version": 2,
            "active_provider": "openrouter",
            "model_id": "z-ai/glm-5.3-flash",
            "last_folder": "/mnt/books",
            "last_ratios": [10],
            "ratio_tolerance_pct": 15,
            "max_ratio_retries": 2,
            "context_window_tokens": 32000,
            "request_timeout_sec": 120,
            "providers": {
                "openrouter": {"label": "OpenRouter", "base_url": OPENROUTER_URL, "api_key": ""},
                "opencode_go": {"label": "OpenCode Go", "base_url": GO_URL, "api_key": ""},
            },
        }))
        config = ConfigStore(path).load()
        assert config.last_youtube_url == ""

    def test_roundtrip_persists_last_youtube_url(self, tmp_path):
        from dataclasses import replace

        store = make_store(tmp_path)
        config = store.load()
        store.save(replace(config, last_youtube_url="https://youtu.be/dQw4w9WgXcQ"))
        reloaded = ConfigStore(tmp_path / "config.json").load()
        assert reloaded.last_youtube_url == "https://youtu.be/dQw4w9WgXcQ"

    def test_non_string_last_youtube_url_rejected(self, tmp_path):
        store = make_store(tmp_path)
        store.load()
        path = tmp_path / "config.json"
        raw = json.loads(path.read_text())
        raw["last_youtube_url"] = 42
        path.write_text(json.dumps(raw))
        with pytest.raises(ConfigError):
            ConfigStore(path).load()


class TestLegacyMigration:
    """Config files written by older versions must load and self-correct."""

    def write_legacy(self, tmp_path, *, active="openrouter", model_id="z-ai/glm-5.3-flash",
                     go_url="https://api.opencode.ai/v1"):
        """A pre-per-provider-model v2 file: one top-level model_id, old URLs."""
        path = tmp_path / "config.json"
        path.write_text(json.dumps({
            "schema_version": 2,
            "active_provider": active,
            "model_id": model_id,
            "last_folder": "/mnt/books",
            "last_ratios": [10],
            "ratio_tolerance_pct": 15,
            "max_ratio_retries": 2,
            "context_window_tokens": 32000,
            "request_timeout_sec": 120,
            "providers": {
                "openrouter": {"label": "OpenRouter", "base_url": OPENROUTER_URL, "api_key": "sk-kept"},
                "opencode_go": {"label": "OpenCode Go", "base_url": go_url, "api_key": "oc-kept"},
            },
        }))
        return path

    def test_wrong_opencode_url_migrated(self, tmp_path):
        path = self.write_legacy(tmp_path)
        config = ConfigStore(path).load()
        assert config.providers["opencode_go"].base_url == GO_URL
        assert config.providers["openrouter"].api_key == "sk-kept"
        assert config.providers["opencode_go"].api_key == "oc-kept"

    def test_stale_zen_url_migrated_too(self, tmp_path):
        path = self.write_legacy(
            tmp_path, go_url="https://opencode.ai/zen/go/v1"
        )
        config = ConfigStore(path).load()
        assert config.providers["opencode_go"].base_url == GO_URL

    def test_custom_urls_left_alone(self, tmp_path):
        path = self.write_legacy(
            tmp_path, go_url="https://my-proxy.example.org/v1"
        )
        config = ConfigStore(path).load()
        assert config.providers["opencode_go"].base_url == "https://my-proxy.example.org/v1"

    def test_active_provider_inherits_matching_top_level_model(self, tmp_path):
        path = self.write_legacy(tmp_path, model_id="z-ai/glm-5.3")
        config = ConfigStore(path).load()
        assert config.providers["openrouter"].model_id == "z-ai/glm-5.3"
        assert config.model_id == "z-ai/glm-5.3"

    def test_wrong_namespace_top_level_model_falls_back_to_default(self, tmp_path):
        # Top-level bare ID with openrouter active → invalid there → default.
        path = self.write_legacy(tmp_path, model_id="glm-5.3-flash")
        config = ConfigStore(path).load()
        assert config.providers["openrouter"].model_id == "z-ai/glm-5.3-flash"
        assert config.model_id == "z-ai/glm-5.3-flash"

    def test_opencode_active_slashful_model_falls_back(self, tmp_path):
        path = self.write_legacy(
            tmp_path, active="opencode_go", model_id="z-ai/glm-5.3-flash"
        )
        config = ConfigStore(path).load()
        assert config.providers["opencode_go"].model_id == "glm-5.3-flash"
        assert config.model_id == "glm-5.3-flash"

    def test_opencode_active_bare_model_inherits(self, tmp_path):
        path = self.write_legacy(
            tmp_path, active="opencode_go", model_id="kimi-k3"
        )
        config = ConfigStore(path).load()
        assert config.providers["opencode_go"].model_id == "kimi-k3"
        assert config.providers["openrouter"].model_id == "z-ai/glm-5.3-flash"

    def test_migration_persists_on_save(self, tmp_path):
        path = self.write_legacy(tmp_path)
        config = ConfigStore(path).load()
        ConfigStore(path).save(config)
        raw = json.loads(path.read_text())
        assert raw["providers"]["opencode_go"]["base_url"] == GO_URL
        assert raw["providers"]["openrouter"]["model_id"] == "z-ai/glm-5.3-flash"
        assert raw["providers"]["opencode_go"]["model_id"] == "glm-5.3-flash"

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
                "openrouter": {"label": "OpenRouter", "base_url": OPENROUTER_URL, "api_key": "sk-kept"},
                "opencode_go": {"label": "OpenCode Go", "base_url": "https://api.opencode.ai/v1", "api_key": ""},
            },
        }))
        config = ConfigStore(path).load()
        assert config.last_ratios == [20]
        assert config.providers["openrouter"].api_key == "sk-kept"
        assert config.providers["opencode_go"].base_url == GO_URL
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
