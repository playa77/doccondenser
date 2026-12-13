"""Settings dialog (tech spec §8.12; FR-11)."""

from typing import cast

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from doccondenser.config.store import ConfigStore
from doccondenser.domain.models import AppConfig, ProviderConfig, ProviderId

_PROVIDER_ORDER: tuple[ProviderId, ...] = ("openrouter", "opencode_go")


class SettingsDialog(QDialog):
    """Edits provider, URLs, API keys, model id and tuning knobs."""

    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DocCondenser — Settings")
        self._config = config
        self._updated: AppConfig | None = None

        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)

        self._provider_combo = QComboBox()
        self._provider_combo.setObjectName("provider_combo")
        for provider_id in _PROVIDER_ORDER:
            self._provider_combo.addItem(config.providers[provider_id].label, provider_id)
        self._provider_combo.setCurrentIndex(
            _PROVIDER_ORDER.index(config.active_provider)
        )
        form.addRow("Active provider:", self._provider_combo)

        self._base_urls: dict[str, QLineEdit] = {}
        self._api_keys: dict[str, QLineEdit] = {}
        for provider_id in _PROVIDER_ORDER:
            base_url = QLineEdit(config.providers[provider_id].base_url)
            base_url.setObjectName(f"base_url_{provider_id}")
            api_key = QLineEdit(config.providers[provider_id].api_key)
            api_key.setObjectName(f"api_key_{provider_id}")
            api_key.setEchoMode(QLineEdit.EchoMode.Password)
            self._base_urls[provider_id] = base_url
            self._api_keys[provider_id] = api_key
            form.addRow(f"{config.providers[provider_id].label} base URL:", base_url)
            form.addRow(f"{config.providers[provider_id].label} API key:", api_key)

        self._show_keys = QCheckBox("Show API keys")
        self._show_keys.toggled.connect(self._toggle_key_visibility)
        form.addRow("", self._show_keys)

        # Model IDs are per-provider (the gateways do not share a namespace):
        # the field follows the active provider and is written back to it.
        active = config.providers[config.active_provider]
        self._model_id = QLineEdit(active.model_id or config.model_id)
        self._model_id.setObjectName("model_id")
        form.addRow("Model ID:", self._model_id)
        self._provider_combo.currentIndexChanged.connect(self._on_provider_changed)

        self._context_tokens = QSpinBox()
        self._context_tokens.setObjectName("context_window_tokens")
        self._context_tokens.setRange(4096, 1_000_000)
        self._context_tokens.setValue(config.context_window_tokens)
        form.addRow("Context window (tokens):", self._context_tokens)

        self._tolerance = QSpinBox()
        self._tolerance.setObjectName("ratio_tolerance_pct")
        self._tolerance.setRange(5, 50)
        self._tolerance.setValue(config.ratio_tolerance_pct)
        form.addRow("Ratio tolerance (%):", self._tolerance)

        self._retries = QSpinBox()
        self._retries.setObjectName("max_ratio_retries")
        self._retries.setRange(0, 5)
        self._retries.setValue(config.max_ratio_retries)
        form.addRow("Max ratio retries:", self._retries)

        self._timeout = QSpinBox()
        self._timeout.setObjectName("request_timeout_sec")
        self._timeout.setRange(10, 600)
        self._timeout.setValue(config.request_timeout_sec)
        form.addRow("Request timeout (s):", self._timeout)

        self._exa_key = QLineEdit(config.exa_api_key)
        self._exa_key.setObjectName("exa_api_key")
        self._exa_key.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Exa API key (web retrieval):", self._exa_key)

        self._hermes_command = QLineEdit(config.hermes_command or "hermes")
        self._hermes_command.setObjectName("hermes_command")
        form.addRow("Hermes CLI command (analysis/research):", self._hermes_command)

        self._warning = QLabel("")
        self._warning.setWordWrap(True)
        self._warning.setStyleSheet("color: #b06000;")
        self._warning.hide()
        layout.addWidget(self._warning)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_updated_config(self) -> AppConfig | None:
        """Collect, validate and return the new config — None if invalid."""
        provider_id = cast(ProviderId, self._provider_combo.currentData())
        active_model = self._model_id.text().strip()
        providers: dict[ProviderId, ProviderConfig] = {}
        for pid in _PROVIDER_ORDER:
            original = self._config.providers[pid]
            providers[pid] = ProviderConfig(
                id=pid,
                label=original.label,
                base_url=self._base_urls[pid].text().strip(),
                api_key=self._api_keys[pid].text(),
                # Only the ACTIVE provider's model is edited here; the other
                # provider keeps its own ID (namespaces differ per gateway).
                model_id=active_model if pid == provider_id else original.model_id,
            )
        current_exa = self._exa_key.text().strip()
        candidate = AppConfig(
            schema_version=self._config.schema_version,
            active_provider=provider_id,
            model_id=active_model,  # mirror of the active provider's model
            last_folder=self._config.last_folder,
            last_ratios=self._config.last_ratios,
            ratio_tolerance_pct=self._tolerance.value(),
            max_ratio_retries=self._retries.value(),
            context_window_tokens=self._context_tokens.value(),
            request_timeout_sec=self._timeout.value(),
            providers=providers,
            # Fields this dialog does not edit are passed through unchanged
            # (saving Settings must never reset them).
            last_youtube_url=self._config.last_youtube_url,
            last_words_target=self._config.last_words_target,
            last_web_url=self._config.last_web_url,
            exa_api_key=current_exa,
            hermes_command=self._hermes_command.text().strip() or "hermes",
        )
        try:
            ConfigStore().validate(candidate)
        except Exception as exc:  # ConfigError from validation rules
            self._warning.setText(str(exc))
            self._warning.show()
            return None
        return candidate

    # -- internals -----------------------------------------------------------

    def _on_provider_changed(self, index: int) -> None:
        provider_id = self._provider_combo.itemData(index)
        provider = self._config.providers.get(provider_id)
        if provider is not None:
            self._model_id.setText(provider.model_id)

    # -- internals -----------------------------------------------------------

    def _on_accept(self) -> None:
        updated = self.get_updated_config()
        if updated is None:
            return  # stay open with the warning visible
        self._updated = updated
        self.accept()

    def _toggle_key_visibility(self, shown: bool) -> None:
        mode = (
            QLineEdit.EchoMode.Normal
            if shown
            else QLineEdit.EchoMode.Password
        )
        for field in self._api_keys.values():
            field.setEchoMode(mode)
        self._exa_key.setEchoMode(mode)
