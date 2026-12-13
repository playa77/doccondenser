"""Main window (tech spec §8.12; design §9)."""

from dataclasses import replace
from pathlib import Path
import urllib.parse

from PySide6.QtCore import QTime
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from doccondenser.config.store import ConfigStore
from doccondenser.domain.errors import HermesRunError, TranscriptFetchError
from doccondenser.hermes.runner import HermesRunner
from doccondenser.ui.research_panel import ResearchPanel
from doccondenser.ui.settings_dialog import SettingsDialog
from doccondenser.domain.models import (
    AppConfig,
    BatchItemStatus,
    LengthTarget,
)
from doccondenser.youtube.fetcher import video_id_from
from doccondenser.workers.runner import WorkerController

_RATIOS: dict[str, LengthTarget] = {
    "5": LengthTarget.from_ratio(5),
    "10": LengthTarget.from_ratio(10),
    "20": LengthTarget.from_ratio(20),
}


class MainWindow(QMainWindow):
    def __init__(
        self,
        config_store: ConfigStore,
        controller: WorkerController,
        initial_config: AppConfig,
        on_config_changed=None,
    ) -> None:
        super().__init__()
        self.setWindowTitle("DocCondenser")
        self.resize(860, 620)
        self._store = config_store
        self._controller = controller
        self._config = initial_config
        self._on_config_changed = on_config_changed
        self._pending_transform = ""

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        self._banner = QLabel()
        self._banner.setObjectName("banner")
        self._banner.setWordWrap(True)
        self._banner.setStyleSheet(
            "background: #4a3a10; color: #ffd98a; padding: 8px; border-radius: 4px;"
        )
        self._banner.setText(
            "No API key configured for the active provider — open Settings to add one."
        )
        layout.addWidget(self._banner)

        folder_row = QHBoxLayout()
        self._folder_display = QLineEdit()
        self._folder_display.setObjectName("folder_display")
        self._folder_display.setReadOnly(True)
        self._folder_display.setPlaceholderText("Choose a folder to summarize…")
        self._folder_display.setText(self._config.last_folder)
        self._browse = QPushButton("Browse…")
        self._browse.setObjectName("btn_browse")
        folder_row.addWidget(self._folder_display, stretch=1)
        folder_row.addWidget(self._browse)
        layout.addLayout(folder_row)

        ratio_row = QHBoxLayout()
        ratio_row.addWidget(QLabel("Compression ratios (any combination):"))
        self._ratio_checkboxes = {}
        for value in ("5", "10", "20"):
            checkbox = QCheckBox(f"{value}x")
            checkbox.setObjectName(f"ratio_{value}")
            checkbox.toggled.connect(self._make_ratio_toggle(value))
            self._ratio_checkboxes[value] = checkbox
            ratio_row.addWidget(checkbox)
        checked = {str(v) for v in self._config.last_ratios}
        for value, checkbox in self._ratio_checkboxes.items():
            # Block signals: restoring state during __init__ must not fire
            # save/callback side effects on a half-built widget tree.
            checkbox.blockSignals(True)
            checkbox.setChecked(value in checked)
            checkbox.blockSignals(False)
        self._words_check = QCheckBox("Target words:")
        self._words_check.setObjectName("chk_words")
        self._words_spin = QSpinBox()
        self._words_spin.setObjectName("spin_words")
        self._words_spin.setRange(20, 10000)
        saved_words = self._config.last_words_target
        # Block signals for the same half-built-tree reason as the ratios.
        self._words_check.blockSignals(True)
        self._words_spin.blockSignals(True)
        self._words_check.setChecked(saved_words > 0)
        self._words_spin.setValue(saved_words if saved_words > 0 else 300)
        self._words_check.blockSignals(False)
        self._words_spin.blockSignals(False)
        ratio_row.addWidget(self._words_check)
        ratio_row.addWidget(self._words_spin)
        self._analysis_check = QCheckBox("Intelligence analysis")
        self._analysis_check.setObjectName("chk_analysis")
        ratio_row.addWidget(self._analysis_check)
        ratio_row.addStretch(1)
        layout.addLayout(ratio_row)

        actions_row = QHBoxLayout()
        self._start = QPushButton("Summarize Folder")
        self._start.setObjectName("btn_start")
        self._cancel = QPushButton("Cancel")
        self._cancel.setObjectName("btn_cancel")
        self._cancel.setEnabled(False)
        self._settings = QPushButton("Settings")
        self._settings.setObjectName("btn_settings")
        actions_row.addWidget(self._start)
        actions_row.addWidget(self._cancel)
        actions_row.addStretch(1)
        actions_row.addWidget(self._settings)
        layout.addLayout(actions_row)

        paste_group = QGroupBox("Summarize pasted text")
        paste_layout = QVBoxLayout(paste_group)
        self._paste_area = QPlainTextEdit()
        self._paste_area.setObjectName("paste_area")
        self._paste_area.setPlaceholderText("Paste text to condense…")
        self._paste_button = QPushButton("Summarize Paste")
        self._paste_button.setObjectName("btn_paste")
        paste_layout.addWidget(self._paste_area)
        paste_layout.addWidget(self._paste_button)
        transform_row = QHBoxLayout()
        self._translate_button = QPushButton("Translate DE ⇄ EN")
        self._translate_button.setObjectName("btn_translate")
        self._polish_button = QPushButton("Fix Spelling & Grammar")
        self._polish_button.setObjectName("btn_polish")
        transform_row.addWidget(self._translate_button)
        transform_row.addWidget(self._polish_button)
        transform_row.addStretch(1)
        paste_layout.addLayout(transform_row)
        layout.addWidget(paste_group, stretch=1)

        youtube_group = QGroupBox("Summarize a YouTube video")
        youtube_layout = QVBoxLayout(youtube_group)
        youtube_row = QHBoxLayout()
        self._youtube_url = QLineEdit()
        self._youtube_url.setObjectName("youtube_url")
        self._youtube_url.setPlaceholderText(
            "https://youtube.com/watch?v=… or youtu.be/…"
        )
        self._youtube_url.setText(self._config.last_youtube_url)
        self._youtube_button = QPushButton("Fetch & Summarize")
        self._youtube_button.setObjectName("btn_youtube")
        youtube_row.addWidget(self._youtube_url, stretch=1)
        youtube_row.addWidget(self._youtube_button)
        youtube_layout.addLayout(youtube_row)
        layout.addWidget(youtube_group)

        web_group = QGroupBox("Summarize a web page")
        web_layout = QVBoxLayout(web_group)
        web_row = QHBoxLayout()
        self._web_url = QLineEdit()
        self._web_url.setObjectName("url_edit")
        self._web_url.setPlaceholderText("https://example.com/article…")
        self._web_url.setText(self._config.last_web_url)
        self._web_button = QPushButton("Fetch & Summarize")
        self._web_button.setObjectName("btn_url")
        web_row.addWidget(self._web_url, stretch=1)
        web_row.addWidget(self._web_button)
        web_layout.addLayout(web_row)
        layout.addWidget(web_group)

        self._research_panel = ResearchPanel()
        self._research_panel.setObjectName("research_panel")
        layout.addWidget(self._research_panel)

        self._progress = QProgressBar()
        self._progress.setObjectName("progress")
        layout.addWidget(self._progress)

        self._log = QPlainTextEdit()
        self._log.setObjectName("log")
        self._log.setReadOnly(True)
        layout.addWidget(self._log, stretch=2)

        self._browse.clicked.connect(self._on_browse)
        self._start.clicked.connect(self._on_start_folder)
        self._cancel.clicked.connect(self._controller.cancel_active)
        self._settings.clicked.connect(self._on_open_settings)
        self._paste_button.clicked.connect(self._on_start_paste)
        self._youtube_button.clicked.connect(self._on_start_youtube)
        self._youtube_url.editingFinished.connect(self._on_youtube_url_changed)
        self._web_button.clicked.connect(self._on_start_url)
        self._web_url.editingFinished.connect(self._on_web_url_changed)
        self._words_check.toggled.connect(self._on_words_toggled)
        self._words_spin.valueChanged.connect(self._on_words_changed)
        self._translate_button.clicked.connect(
            lambda: self._on_start_transform("translate")
        )
        self._polish_button.clicked.connect(
            lambda: self._on_start_transform("polish")
        )

        self._controller.stage.connect(self._log_line)
        self._controller.item_logged.connect(self._on_item_logged)
        self._controller.progress.connect(self._on_progress)
        self._controller.finished_batch.connect(self._on_batch_finished)
        self._controller.fatal_error.connect(self._on_fatal_error)
        self._controller.transform_succeeded.connect(self._on_transform_succeeded)
        self._controller.transform_failed.connect(self._on_transform_failed)
        self._controller.transform_cancelled.connect(self._on_transform_cancelled)
        self._controller.suggest_succeeded.connect(self._on_suggest_succeeded)
        self._controller.suggest_failed.connect(self._on_suggest_failed)
        self._controller.suggest_cancelled.connect(self._on_suggest_cancelled)
        self._controller.research_stage.connect(self._log_line)
        self._controller.research_succeeded.connect(self._on_research_succeeded)
        self._controller.research_failed.connect(self._on_research_failed)
        self._controller.research_cancelled.connect(self._on_research_cancelled)
        self._research_panel.suggest_requested.connect(self._on_suggest_requested)
        self._research_panel.run_requested.connect(self._on_run_requested)

        self._refresh_banner()
        self._set_running(False)

    # -- helpers -------------------------------------------------------------

    def _make_ratio_toggle(self, value: str):
        def on_toggle(checked: bool) -> None:
            ratios = self._selected_ratios()
            self._apply_config(replace(self._config, last_ratios=ratios))

        return on_toggle

    def _current_folder(self) -> Path | None:
        text = self._folder_display.text().strip()
        if not text:
            return None
        path = Path(text)
        return path if path.is_dir() else None

    def _selected_ratios(self) -> list[int]:
        return [
            int(value)
            for value, checkbox in self._ratio_checkboxes.items()
            if checkbox.isChecked()
        ]

    def _selected_targets(self) -> list[LengthTarget]:
        targets = [_RATIOS[str(v)] for v in self._selected_ratios()]
        if self._words_check.isChecked():
            targets.append(LengthTarget.from_words(self._words_spin.value()))
        return targets

    def _analysis_requested(self) -> bool:
        return self._analysis_check.isChecked()

    def _check_run_preconditions(
        self, targets: list[LengthTarget], analysis: bool
    ) -> bool:
        """Shared validation for every summarize run. Logs the error itself."""
        if not targets and not analysis:
            self._log_line(
                "ERROR — select at least one length target "
                "(ratio or word count) or enable Intelligence analysis."
            )
            return False
        if targets and not self._config.active_provider_config().api_key.strip():
            self._log_line("ERROR — no API key configured. Open Settings.")
            return False
        if analysis:
            self._log_line(
                "Analysis enabled: each source runs one Hermes session "
                "(minutes per source). Cancel is available."
            )
        return True

    def _on_words_toggled(self, checked: bool) -> None:
        self._persist_words_target()

    def _on_words_changed(self, value: int) -> None:
        if self._words_check.isChecked():
            self._persist_words_target()

    def _persist_words_target(self) -> None:
        value = self._words_spin.value() if self._words_check.isChecked() else 0
        self._apply_config(replace(self._config, last_words_target=value))

    def _apply_config(self, config: AppConfig) -> None:
        """Persist a new config and notify the app-level secrets provider."""
        self._config = config
        self._store.save(config)
        if self._on_config_changed is not None:
            self._on_config_changed(config)
        self._refresh_banner()

    def _save_config(self) -> None:
        self._apply_config(self._config)

    def _refresh_banner(self) -> None:
        has_key = bool(self._config.active_provider_config().api_key.strip())
        self._banner.setVisible(not has_key)

    def _log_line(self, line: str) -> None:
        self._log.appendPlainText(f"[{QTime.currentTime().toString('HH:mm:ss')}] {line}")

    def _set_running(self, running: bool) -> None:
        self._start.setEnabled(not running)
        self._paste_button.setEnabled(not running)
        self._youtube_url.setEnabled(not running)
        self._youtube_button.setEnabled(not running)
        self._web_url.setEnabled(not running)
        self._web_button.setEnabled(not running)
        self._browse.setEnabled(not running)
        self._settings.setEnabled(not running)
        for checkbox in self._ratio_checkboxes.values():
            checkbox.setEnabled(not running)
        self._cancel.setEnabled(running)
        self._words_check.setEnabled(not running)
        self._words_spin.setEnabled(not running)
        self._analysis_check.setEnabled(not running)
        self._translate_button.setEnabled(not running)
        self._polish_button.setEnabled(not running)
        self._research_panel.set_buttons_enabled(not running)

    # -- slots ---------------------------------------------------------------

    def _on_browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select folder to summarize")
        if not chosen:
            return
        self._folder_display.setText(chosen)
        self._config = replace(self._config, last_folder=chosen)
        self._save_config()

    def _on_start_folder(self) -> None:
        folder = self._current_folder()
        if folder is None:
            self._log_line("ERROR — select a valid folder first.")
            return
        targets = self._selected_targets()
        analysis = self._analysis_requested()
        if not self._check_run_preconditions(targets, analysis):
            return
        self._set_running(True)
        self._progress.setValue(0)
        self._controller.start_batch(folder, targets, self._config, analysis=analysis)

    def _on_start_paste(self) -> None:
        folder = self._current_folder()
        if folder is None:
            self._log_line("ERROR — select a valid folder first.")
            return
        if not self._config.active_provider_config().api_key.strip():
            self._log_line("ERROR — no API key configured. Open Settings.")
            return
        text = self._paste_area.toPlainText()
        if not text.strip():
            self._log_line("ERROR — paste area is empty.")
            return
        targets = self._selected_targets()
        analysis = self._analysis_requested()
        if not self._check_run_preconditions(targets, analysis):
            return
        self._set_running(True)
        self._controller.start_paste(folder, text, targets, self._config, analysis=analysis)

    def _on_item_logged(self, outcome) -> None:
        status_word = {
            BatchItemStatus.SUCCEEDED: "OK",
            BatchItemStatus.SKIPPED: "SKIPPED",
            BatchItemStatus.FAILED: "ERROR",
            BatchItemStatus.CANCELLED: "CANCELLED",
        }[outcome.status]
        tag_suffix = f" @{outcome.tag}" if outcome.tag else ""
        self._log_line(f"{outcome.source_name}{tag_suffix}: {status_word} — {outcome.message}")

    def _on_progress(self, done: int, total: int) -> None:
        self._progress.setMaximum(max(1, total))
        self._progress.setValue(done)

    def _on_batch_finished(self, summary) -> None:
        self._log_line(
            f"Batch finished — {summary.succeeded} ok, {summary.skipped} skipped, "
            f"{summary.failed} failed"
            + (" (cancelled)" if summary.cancelled else "")
        )
        self._set_running(False)

    def _on_fatal_error(self, message: str) -> None:
        self._log_line(f"FATAL — {message}")
        self._set_running(False)

    def _on_start_youtube(self) -> None:
        folder = self._current_folder()
        if folder is None:
            self._log_line("ERROR — select a valid folder first.")
            return
        if not self._config.active_provider_config().api_key.strip():
            self._log_line("ERROR — no API key configured. Open Settings.")
            return
        url = self._youtube_url.text().strip()
        try:
            video_id_from(url)  # validate before any network work
        except TranscriptFetchError as exc:
            self._log_line(f"ERROR — {exc}")
            return
        targets = self._selected_targets()
        analysis = self._analysis_requested()
        if not self._check_run_preconditions(targets, analysis):
            return
        self._apply_config(replace(self._config, last_youtube_url=url))
        self._set_running(True)
        self._controller.start_youtube(folder, url, targets, self._config, analysis=analysis)

    def _on_youtube_url_changed(self) -> None:
        url = self._youtube_url.text().strip()
        if url != self._config.last_youtube_url:
            self._apply_config(replace(self._config, last_youtube_url=url))

    def _on_start_url(self) -> None:
        folder = self._current_folder()
        if folder is None:
            self._log_line("ERROR — select a valid folder first.")
            return
        if not self._config.active_provider_config().api_key.strip():
            self._log_line("ERROR — no API key configured. Open Settings.")
            return
        url = self._web_url.text().strip()
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            self._log_line("ERROR — enter a full http(s) URL.")
            return
        targets = self._selected_targets()
        analysis = self._analysis_requested()
        if not self._check_run_preconditions(targets, analysis):
            return
        self._apply_config(replace(self._config, last_web_url=url))
        self._set_running(True)
        self._controller.start_url(folder, url, targets, self._config, analysis=analysis)

    def _on_web_url_changed(self) -> None:
        url = self._web_url.text().strip()
        if url != self._config.last_web_url:
            self._apply_config(replace(self._config, last_web_url=url))

    # -- paste transforms ------------------------------------------------------

    def _on_start_transform(self, kind: str) -> None:
        if not self._config.active_provider_config().api_key.strip():
            self._log_line("ERROR — no API key configured. Open Settings.")
            return
        text = self._paste_area.toPlainText()
        if not text.strip():
            self._log_line("ERROR — paste area is empty.")
            return
        self._pending_transform = kind
        self._set_running(True)
        self._controller.start_transform(kind, text, self._config)

    def _on_transform_succeeded(self, result) -> None:
        self._paste_area.setPlainText(result.text)
        if self._pending_transform == "translate":
            self._log_line(
                f"Translated — {result.note} "
                f"({result.words_in}w → {result.words_out}w)"
            )
        else:
            self._log_line(
                f"Proofread ({result.words_in}w → {result.words_out}w)"
            )
        self._pending_transform = ""
        self._set_running(False)

    def _on_transform_failed(self, message: str) -> None:
        self._log_line(f"ERROR — {message}")
        self._set_running(False)

    def _on_transform_cancelled(self) -> None:
        self._log_line("CANCELLED — transform aborted")
        self._set_running(False)

    # -- deep research ---------------------------------------------------------

    def _on_suggest_cancelled(self) -> None:
        self._log_line("CANCELLED — suggestions aborted")
        self._set_running(False)

    def _on_research_cancelled(self) -> None:
        self._log_line("CANCELLED — research aborted")
        self._set_running(False)

    def _on_suggest_requested(self, kind: str, value: str) -> None:
        if not self._config.active_provider_config().api_key.strip():
            self._log_line("ERROR — no API key configured. Open Settings.")
            return
        resolved = self._resolve_research_source(kind, value)
        if resolved is None:
            return  # the error was logged
        self._log_line("Suggesting research topics…")
        self._set_running(True)
        self._controller.start_suggest_for(kind, resolved, self._config)

    def _on_suggest_succeeded(self, questions: list) -> None:
        self._research_panel.show_suggestions(questions)
        self._log_line(
            "Topics suggested — pick one, refine the instructions, then "
            "Run Deep Research."
        )
        self._set_running(False)

    def _on_suggest_failed(self, message: str) -> None:
        self._log_line(f"ERROR — {message}")
        self._set_running(False)

    def _on_run_requested(self, kind: str, value: str, instructions: str) -> None:
        folder = self._current_folder()
        if folder is None:
            self._log_line("ERROR — select a valid folder first.")
            return
        if not instructions:
            self._log_line("ERROR — enter your research instructions first.")
            return
        try:
            HermesRunner(self._config.hermes_command).resolve()
        except HermesRunError as exc:
            self._log_line(f"ERROR — {exc}")
            return
        resolved = self._resolve_research_source(kind, value)
        if resolved is None:
            return  # the error was logged
        self._set_running(True)
        self._controller.start_research(
            kind, resolved, instructions, folder, self._config
        )

    def _on_research_succeeded(self, report_path: str, copy_path: str) -> None:
        self._log_line(f"Research complete — report tree: {report_path}")
        self._log_line(f"Report copy: {copy_path}")
        self._set_running(False)

    def _on_research_failed(self, message: str) -> None:
        self._log_line(f"ERROR — {message}")
        self._set_running(False)

    def _resolve_research_source(self, kind: str, value: str) -> str | None:
        """Validate the research source for ``kind``; log errors, return text.

        For "paste" the value comes from the paste area, not the panel field.
        """
        if kind == "paste":
            text = self._paste_area.toPlainText()
            if not text.strip():
                self._log_line("ERROR — paste area is empty.")
                return None
            return text
        if kind == "file":
            if not value or not Path(value).is_file():
                self._log_line("ERROR — choose an existing document file first.")
                return None
            return value
        parsed = urllib.parse.urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            self._log_line("ERROR — enter a full http(s) URL.")
            return None
        return value

    def _on_open_settings(self) -> None:
        dialog = SettingsDialog(self._config, self)
        dialog.exec()
        updated = dialog.get_updated_config()
        if updated is None:
            return
        self._apply_config(updated)
        self._log_line("Settings saved.")
