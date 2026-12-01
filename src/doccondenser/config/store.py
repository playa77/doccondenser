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

DEFAULT_MODEL_ID = "z-ai/glm-5.3-flash"
_PROVIDER_IDS: tuple[ProviderId, ...] = ("openrouter", "opencode_go")

_FIELD_RANGES: dict[str, tuple[int, int]] = {
    "ratio_tolerance_pct": (5, 50),
    "max_ratio_retries": (0, 5),
    "context_window_tokens": (4096, 1_000_000),
    "request_timeout_sec": (10, 600),
}


def _default_provider(provider_id: ProviderId) -> ProviderConfig:
    presets: dict[ProviderId, tuple[str, str]] = {
        "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1"),
        "opencode_go": ("OpenCode Go", "https://api.opencode.ai/v1"),
    }
    label, base_url = presets[provider_id]
    return ProviderConfig(id=provider_id, label=label, base_url=base_url, api_key="")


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
            request_timeout_sec=120,
            providers={pid: _default_provider(pid) for pid in _PROVIDER_IDS},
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
        return {
            "schema_version": 2,  # always write current schema
            "active_provider": config.active_provider,
            "model_id": config.model_id,
            "last_folder": config.last_folder,
            "last_ratios": list(config.last_ratios),
            "ratio_tolerance_pct": config.ratio_tolerance_pct,
            "max_ratio_retries": config.max_ratio_retries,
            "context_window_tokens": config.context_window_tokens,
            "request_timeout_sec": config.request_timeout_sec,
            "providers": {
                pid: {
                    "label": provider.label,
                    "base_url": provider.base_url,
                    "api_key": provider.api_key,
                }
                for pid, provider in config.providers.items()
            },
        }

    def _parse(self, raw: object) -> AppConfig:
        if not isinstance(raw, dict):
            raise ConfigError(f"Config file {self._path} must contain a JSON object.")
        try:
            schema_version = raw["schema_version"]
            active_provider = raw["active_provider"]
            model_id = raw["model_id"]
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
        if not isinstance(model_id, str) or not model_id.strip():
            raise ConfigError("model_id must be a non-empty string.")
        if not isinstance(last_folder, str):
            raise ConfigError("last_folder must be a string.")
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
                base_url=base_url,
                api_key=str(entry.get("api_key", "")),
            )

        if active_provider not in _PROVIDER_IDS:
            raise ConfigError(
                f"active_provider must be one of {_PROVIDER_IDS} (got {active_provider!r})."
            )

        return AppConfig(
            schema_version=2,
            active_provider=active_provider,
            model_id=model_id.strip(),
            last_folder=last_folder,
            last_ratios=list(last_ratios),
            ratio_tolerance_pct=extra["ratio_tolerance_pct"],
            max_ratio_retries=extra["max_ratio_retries"],
            context_window_tokens=extra["context_window_tokens"],
            request_timeout_sec=extra["request_timeout_sec"],
            providers=providers,
        )

    def _check(self, config: AppConfig) -> None:
        try:
            self._parse(self._to_json(config))
        except ConfigError as exc:
            raise ConfigError(f"Refusing to save invalid config: {exc}") from exc
