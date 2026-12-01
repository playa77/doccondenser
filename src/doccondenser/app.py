"""Composition root — the ONLY module that constructs infrastructure
(tech spec §8.13, §15.1)."""

from PySide6.QtWidgets import QApplication, QMessageBox

from doccondenser.config.store import ConfigStore
from doccondenser.domain.errors import ConfigError
from doccondenser.engine.summarizer import SummarizationEngine
from doccondenser.files.extractor import DocumentExtractor
from doccondenser.files.scanner import DirectoryScanner
from doccondenser.files.writer import OutputWriter
from doccondenser.llm.client import OpenAICompatClient
from doccondenser.observability.logging_setup import configure_logging
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.ui.main_window import MainWindow
from doccondenser.workers.runner import WorkerController


def _secrets_provider(config):
    def secrets() -> list[str]:
        return [provider.api_key for provider in config.providers.values()]

    return secrets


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

    logger = configure_logging(_secrets_provider(config))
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
    )
    window = MainWindow(store, controller, config)
    window.show()
    logger.info("MainWindow shown")
    return app.exec()
