"""Composition root — the ONLY module that constructs infrastructure
(tech spec §8.13, §15.1)."""

from PySide6.QtWidgets import QApplication, QMessageBox

from doccondenser.config.store import ConfigStore
from doccondenser.domain.errors import ConfigError
from doccondenser.domain.models import AppConfig
from doccondenser.engine.summarizer import SummarizationEngine
from doccondenser.engine.suggest import SuggestEngine
from doccondenser.engine.transformer import TransformEngine
from doccondenser.files.extractor import DocumentExtractor
from doccondenser.files.scanner import DirectoryScanner
from doccondenser.files.writer import OutputWriter
from doccondenser.llm.client import OpenAICompatClient
from doccondenser.observability.logging_setup import configure_logging
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.ui.main_window import MainWindow
from doccondenser.workers.runner import WorkerController
from doccondenser.youtube.fetcher import fetch_transcript


class SecretRegistry:
    """Mutable provider-key source for the log redaction filter.

    The UI calls :meth:`update` whenever settings change, so keys added or
    rotated after launch are redacted too (spec §7 guarantees redaction of
    the *active/configured* keys, not a startup snapshot).
    """

    def __init__(self, config: AppConfig) -> None:
        self._keys = [provider.api_key for provider in config.providers.values()]
        self._keys.append(config.exa_api_key)

    def update(self, config: AppConfig) -> None:
        self._keys = [provider.api_key for provider in config.providers.values()]
        self._keys.append(config.exa_api_key)

    def __call__(self) -> list[str]:
        return list(self._keys)


def run_application(argv: list[str]) -> int:
    app = QApplication(argv)

    store = ConfigStore()
    try:
        config = store.load()
    except ConfigError as exc:
        box = QMessageBox()
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle("DocCondenser — configuration error")
        box.setText(f"{exc}\n\nReset the configuration to defaults?")
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QMessageBox.StandardButton.Yes)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return 1
        config = store.default_config()
        store.save(config)

    registry = SecretRegistry(config)
    logger = configure_logging(registry)
    logger.info("DocCondenser starting (model=%s, provider=%s)",
                config.model_id, config.active_provider)

    word_counter = VisibleWordCounter()
    controller = WorkerController(
        scanner=DirectoryScanner(),
        extractor=DocumentExtractor(word_counter),
        word_counter=word_counter,
        summarizer=SummarizationEngine(OpenAICompatClient(), word_counter),
        writer=OutputWriter(),
        config_store=store,
        youtube_fetcher=fetch_transcript,
        transformer=TransformEngine(OpenAICompatClient(), word_counter),
        suggester=SuggestEngine(OpenAICompatClient()),
    )
    window = MainWindow(store, controller, config, on_config_changed=registry.update)
    window.show()
    logger.info("MainWindow shown")
    return app.exec()
