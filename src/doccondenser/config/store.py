"""ConfigStore: JSON load/save/chmod with validation (tech spec §4, §8.3)."""

import json
import os
import threading
from pathlib import Path

from doccondenser.domain.errors import ConfigError
from doccondenser.domain.models import (
    AppConfig,
    ProviderConfig,
    ProviderId,
    is_local_http,
)

DEFAULT_CONFIG_DIR = Path.home() / ".config" / "doccondenser"
DEFAULT_CONFIG_PATH = DEFAULT_CONFIG_DIR / "config.json"

# Defaults verified against the live catalogs on 2026-12-01:
# - OpenRouter GET /api/v1/models  → "z-ai/glm-5.3-flash" (vendor/model slug).
# - OpenCode Go GET /inference/go/v1/models → "glm-5.3-flash" (bare ID).
# Go endpoint per https://opencode.ai/docs/console/harnesses ("Base URLs"):
# Go plans are served from https://opencode.ai/inference/go + /openai/v1.
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENCODE_GO_BASE_URL = "https://opencode.ai/inference/go/openai/v1"

_DEFAULT_MODEL_IDS: dict[ProviderId, str] = {
    "openrouter": "z-ai/glm-5.3-flash",
    "opencode_go": "glm-5.3-flash",
}
DEFAULT_MODEL_ID = _DEFAULT_MODEL_IDS["openrouter"]

# Known-bad OpenCode Go URLs shipped by earlier versions (design §330 marked
# the first one as [ASSUMPTION]); migrated on load so existing configs heal.
_STALE_OPENCODE_GO_URLS = {
    "https://api.opencode.ai/v1",
    "https://opencode.ai/zen/go/v1",
}

_PROVIDER_IDS: tuple[ProviderId, ...] = ("openrouter", "opencode_go")

_FIELD_RANGES: dict[str, tuple[int, int]] = {
    "ratio_tolerance_pct": (5, 50),
    "max_ratio_retries": (0, 5),
    "context_window_tokens": (4096, 1_000_000),
    "request_timeout_sec": (10, 600),
}


def _default_provider(provider_id: ProviderId) -> ProviderConfig:
    presets: dict[ProviderId, tuple[str, str]] = {
        "openrouter": ("OpenRouter", OPENROUTER_BASE_URL),
        "opencode_go": ("OpenCode Go", OPENCODE_GO_BASE_URL),
    }
    label, base_url = presets[provider_id]
    return ProviderConfig(
        id=provider_id,
        label=label,
        base_url=base_url,
        api_key="",
        model_id=_DEFAULT_MODEL_IDS[provider_id],
    )


def _model_id_shape_ok(provider_id: ProviderId, model_id: str) -> bool:
    """The two gateways use disjoint model-ID namespaces (live-verified).

    OpenRouter slugs are always ``vendor/model``; OpenCode Go IDs are bare
    (all 35 Go models on 2026-12-01 were slash-free).
    """
    if provider_id == "openrouter":
        return "/" in model_id
    return "/" not in model_id


def _is_valid_base_url(url: str) -> bool:
    return url.startswith("https://") or is_local_http(url)


class ConfigStore:
    def __init__(self, config_path: Path | None = None) -> None:
        if config_path is not None:
            self._path = Path(config_path)
        else:
            env_path = os.environ.get("DOCCONDENSER_CONFIG_PATH")
            self._path = Path(env_path) if env_path else DEFAULT_CONFIG_PATH
        self._lock = threading.Lock()

    @property
    def config_path(self) -> Path:
        return self._path

    def default_config(self) -> AppConfig:
        return AppConfig(
            schema_version=2,
            active_provider="openrouter",
            model_id=DEFAULT_MODEL_ID,
            last_folder="",
            last_ratios=[10],
            ratio_tolerance_pct=15,
            max_ratio_retries=2,
            context_window_tokens=32000,
            # Large summaries on a loaded gateway can outlast 120 s (live
            # 2026-12-29: OpenCode Go took 105-161 s per call for an 80 KB
            # transcript, and one timed out at 120 s). 300 s is the default.
            request_timeout_sec=300,
            providers={pid: _default_provider(pid) for pid in _PROVIDER_IDS},
            last_youtube_url="",
            last_words_target=0,
            last_web_url="",
            exa_api_key="",
            hermes_command="hermes",
        )

    def load(self) -> AppConfig:
        with self._lock:
            if not self._path.exists():
                config = self.default_config()
                self._write(config)
                return config
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ConfigError(
                    f"Could not read config file {self._path}: {exc}. "
                    "Fix or delete the file, or reset to defaults."
                ) from exc
            return self._parse(raw)

    def save(self, config: AppConfig) -> None:
        self._check(config)
        with self._lock:
            self._write(config)

    def validate(self, config: AppConfig) -> None:
        """Raise :class:`ConfigError` if ``config`` violates the schema."""
        self._check(config)

    # -- internals ---------------------------------------------------------

    def _write(self, config: AppConfig) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self._path.parent, 0o700)
        tmp_path = self._path.with_name(self._path.name + ".tmp")
        # Create 0600 from the start: the file holds plaintext API keys, and a
        # crash between create and chmod must never leave it group-readable.
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(self._to_json(config), indent=2))
        os.replace(tmp_path, self._path)
        os.chmod(self._path, 0o600)

    def _to_json(self, config: AppConfig) -> dict:
        providers_json: dict[str, dict[str, str]] = {}
        for pid, provider in config.providers.items():
            providers_json[pid] = {
                "label": provider.label,
                "base_url": self._migrate_base_url(pid, provider.base_url),
                "api_key": provider.api_key,
                "model_id": provider.model_id.strip(),
            }
        active_model = providers_json[config.active_provider]["model_id"]
        return {
            "schema_version": 2,  # always write current schema
            "active_provider": config.active_provider,
            "model_id": active_model,  # mirror of the active provider's model
            "last_folder": config.last_folder,
            "last_ratios": list(config.last_ratios),
            "ratio_tolerance_pct": config.ratio_tolerance_pct,
            "max_ratio_retries": config.max_ratio_retries,
            "context_window_tokens": config.context_window_tokens,
            "request_timeout_sec": config.request_timeout_sec,
            "last_youtube_url": config.last_youtube_url,
            "last_words_target": config.last_words_target,
            "last_web_url": config.last_web_url,
            "exa_api_key": config.exa_api_key,
            "hermes_command": config.hermes_command,
            "providers": providers_json,
        }

    @staticmethod
    def _migrate_base_url(provider_id: ProviderId, base_url: str) -> str:
        """Replace only the KNOWN-bad shipped defaults; keep custom URLs."""
        if provider_id == "opencode_go" and base_url.strip() in _STALE_OPENCODE_GO_URLS:
            return OPENCODE_GO_BASE_URL
        return base_url

    def _parse(self, raw: object) -> AppConfig:
        if not isinstance(raw, dict):
            raise ConfigError(f"Config file {self._path} must contain a JSON object.")
        try:
            schema_version = raw["schema_version"]
            active_provider = raw["active_provider"]
            last_folder = raw["last_folder"]
            providers_raw = raw["providers"]
            extra: dict[str, int] = {key: raw[key] for key in _FIELD_RANGES}
        except KeyError as exc:
            raise ConfigError(f"Config file {self._path} is missing field {exc}.") from exc

        if schema_version not in (1, 2):
            raise ConfigError(
                f"Unsupported schema_version {schema_version!r} in {self._path} "
                "(expected 1 or 2)."
            )
        # v2: last_ratios (list). v1: last_ratio (int) — migrate on read.
        if "last_ratios" in raw:
            last_ratios = raw["last_ratios"]
        elif "last_ratio" in raw:
            last_ratios = [raw["last_ratio"]]
        else:
            raise ConfigError(f"Config file {self._path} is missing field 'last_ratios'.")
        if not isinstance(last_ratios, list) or any(
            isinstance(v, bool) or not isinstance(v, int) for v in last_ratios
        ):
            raise ConfigError("last_ratios must be a list of integers.")
        if any(v not in (5, 10, 20) for v in last_ratios):
            raise ConfigError(
                f"last_ratios entries must be one of 5, 10, 20 (got {last_ratios!r})."
            )
        # Legacy single model_id: pre-per-provider files only; the per-provider
        # values (present in current files) take precedence.
        legacy_model_id = raw.get("model_id")
        if not isinstance(last_folder, str):
            raise ConfigError("last_folder must be a string.")
        # v2 additive field: files written before the YouTube source mode
        # carry no last_youtube_url key and load with the empty default.
        last_youtube_url = raw.get("last_youtube_url", "")
        if not isinstance(last_youtube_url, str):
            raise ConfigError("last_youtube_url must be a string.")
        # v1.2 additive fields: files written before v1.2 carry none of these
        # keys and load with defaults.
        last_words_target = raw.get("last_words_target", 0)
        if isinstance(last_words_target, bool) or not isinstance(last_words_target, int):
            raise ConfigError("last_words_target must be an integer.")
        if last_words_target != 0 and not 20 <= last_words_target <= 10_000:
            raise ConfigError(
                "last_words_target must be 0 (off) or between 20 and 10000 "
                f"(got {last_words_target!r})."
            )
        last_web_url = raw.get("last_web_url", "")
        if not isinstance(last_web_url, str):
            raise ConfigError("last_web_url must be a string.")
        exa_api_key = raw.get("exa_api_key", "")
        if not isinstance(exa_api_key, str):
            raise ConfigError("exa_api_key must be a string.")
        hermes_command = raw.get("hermes_command", "hermes")
        if not isinstance(hermes_command, str) or not hermes_command.strip():
            raise ConfigError("hermes_command must be a non-empty string.")
        if not isinstance(providers_raw, dict):
            raise ConfigError("providers must be a JSON object.")

        for name, (low, high) in _FIELD_RANGES.items():
            value = extra[name]
            if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
                raise ConfigError(f"{name} must be an integer in [{low}, {high}] (got {value!r}).")

        providers: dict[ProviderId, ProviderConfig] = {}
        for pid in _PROVIDER_IDS:
            entry = providers_raw.get(pid)
            if not isinstance(entry, dict):
                raise ConfigError(f"providers.{pid} is missing from {self._path}.")
            base_url = entry.get("base_url")
            if not isinstance(base_url, str) or not _is_valid_base_url(base_url):
                raise ConfigError(
                    f"providers.{pid}.base_url must start with https:// "
                    f"(or http://localhost / http://127.0.0.1); got {base_url!r}."
                )
            providers[pid] = ProviderConfig(
                id=pid,
                label=str(entry.get("label", pid)),
                base_url=self._migrate_base_url(pid, base_url),
                api_key=str(entry.get("api_key", "")),
                model_id=self._resolve_model_id(
                    pid, entry.get("model_id"), active_provider, legacy_model_id
                ),
            )

        if active_provider not in _PROVIDER_IDS:
            raise ConfigError(
                f"active_provider must be one of {_PROVIDER_IDS} (got {active_provider!r})."
            )

        return AppConfig(
            schema_version=2,
            active_provider=active_provider,
            model_id=providers[active_provider].model_id,  # mirror of active provider
            last_folder=last_folder,
            last_ratios=list(last_ratios),
            ratio_tolerance_pct=extra["ratio_tolerance_pct"],
            max_ratio_retries=extra["max_ratio_retries"],
            context_window_tokens=extra["context_window_tokens"],
            request_timeout_sec=extra["request_timeout_sec"],
            providers=providers,
            last_youtube_url=last_youtube_url,
            last_words_target=last_words_target,
            last_web_url=last_web_url,
            exa_api_key=exa_api_key,
            hermes_command=hermes_command,
        )

    @staticmethod
    def _resolve_model_id(
        provider_id: ProviderId,
        entry_value: object,
        active_provider: object,
        legacy_value: object,
    ) -> str:
        """Resolve a provider's model ID, migrating legacy single-model files.

        Priority: the provider's own ``model_id`` → for the *active* provider
        of a legacy file, the top-level ``model_id`` if it fits this
        provider's namespace → the provider's verified default.
        """
        if isinstance(entry_value, str) and entry_value.strip():
            model = entry_value.strip()
        elif (
            provider_id == active_provider
            and isinstance(legacy_value, str)
            and legacy_value.strip()
            and _model_id_shape_ok(provider_id, legacy_value.strip())
        ):
            model = legacy_value.strip()
        else:
            model = _DEFAULT_MODEL_IDS[provider_id]

        if not _model_id_shape_ok(provider_id, model):
            expected = (
                "a vendor-prefixed OpenRouter ID (vendor/model)"
                if provider_id == "openrouter"
                else "a bare OpenCode Go model ID (no vendor prefix)"
            )
            raise ConfigError(
                f"providers.{provider_id}.model_id {model!r} is invalid for this "
                f"provider: expected {expected}."
            )
        return model

    def _check(self, config: AppConfig) -> None:
        # Save-time gate: every provider must carry an explicit, correctly
        # shaped model ID (loading legacy files may instead heal them).
        for pid, provider in config.providers.items():
            model = provider.model_id.strip()
            if not model:
                raise ConfigError(
                    f"Refusing to save invalid config: providers.{pid}.model_id "
                    "must be a non-empty model ID."
                )
            if not _model_id_shape_ok(pid, model):
                expected = (
                    "a vendor-prefixed OpenRouter ID (vendor/model)"
                    if pid == "openrouter"
                    else "a bare OpenCode Go model ID (no vendor prefix)"
                )
                raise ConfigError(
                    f"Refusing to save invalid config: providers.{pid}.model_id "
                    f"{model!r} is invalid for this provider: expected {expected}."
                )
        try:
            self._parse(self._to_json(config))
        except ConfigError as exc:
            raise ConfigError(f"Refusing to save invalid config: {exc}") from exc
