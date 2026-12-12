"""Deep research panel: pick a source, suggest topics, await instructions.

Goal 5's two-stage interaction: "Suggest topics" lists 3-5 questions in the
box below and NOTHING runs until the user writes instructions and clicks
"Run Deep Research".
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QLineEdit,
    QVBoxLayout,
)
from PySide6.QtCore import Signal

_SOURCE_KINDS = (
    ("Document file…", "file"),
    ("Pasted text", "paste"),
    ("Web URL", "url"),
    ("YouTube URL", "youtube"),
)


class ResearchPanel(QGroupBox):
    """Source picker + topic suggestions + instructions + Run button."""

    suggest_requested = Signal(str, str)  # kind, value
    run_requested = Signal(str, str, str)  # kind, value, instructions

    def __init__(self, parent=None) -> None:
        super().__init__("Deep research", parent)
        layout = QVBoxLayout(self)

        source_row = QHBoxLayout()
        self._source = QComboBox()
        self._source.setObjectName("research_source")
        for label, kind in _SOURCE_KINDS:
            self._source.addItem(label, kind)
        self._value = QLineEdit()
        self._value.setObjectName("research_value")
        self._value.setPlaceholderText("File path or URL (pasted text uses the paste area)…")
        self._browse = QPushButton("Browse…")
        self._browse.setObjectName("research_browse")
        source_row.addWidget(self._source)
        source_row.addWidget(self._value, stretch=1)
        source_row.addWidget(self._browse)
        layout.addLayout(source_row)

        suggest_row = QHBoxLayout()
        self._suggest_button = QPushButton("Suggest topics")
        self._suggest_button.setObjectName("btn_suggest")
        self._suggestions = QPlainTextEdit()
        self._suggestions.setObjectName("suggestions_box")
        self._suggestions.setReadOnly(True)
        self._suggestions.setPlaceholderText(
            "Suggested research questions appear here — pick one, write your "
            "instructions below, then Run Deep Research."
        )
        suggest_row.addWidget(self._suggest_button)
        suggest_row.addWidget(self._suggestions, stretch=1)
        layout.addLayout(suggest_row)

        run_row = QHBoxLayout()
        self._instructions = QLineEdit()
        self._instructions.setObjectName("research_instructions")
        self._instructions.setPlaceholderText(
            "Your instructions for the research run (topic, focus, scope)…"
        )
        self._run_button = QPushButton("Run Deep Research")
        self._run_button.setObjectName("btn_research")
        run_row.addWidget(self._instructions, stretch=1)
        run_row.addWidget(self._run_button)
        layout.addLayout(run_row)

        self._browse.clicked.connect(self._on_browse)
        self._suggest_button.clicked.connect(self._emit_suggest)
        self._run_button.clicked.connect(self._emit_run)

    # -- public ---------------------------------------------------------------

    def show_suggestions(self, questions: list[str]) -> None:
        self._suggestions.setPlainText(
            "\n".join(f"{i}. {question}" for i, question in enumerate(questions, 1))
        )

    def set_buttons_enabled(self, enabled: bool) -> None:
        for button in (self._browse, self._suggest_button, self._run_button):
            button.setEnabled(enabled)

    # -- internals -------------------------------------------------------------

    def _kind(self) -> str:
        return str(self._source.currentData())

    def _on_browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose a document to research")
        if path:
            self._value.setText(path)

    def _emit_suggest(self) -> None:
        self.suggest_requested.emit(self._kind(), self._value.text().strip())

    def _emit_run(self) -> None:
        self.run_requested.emit(
            self._kind(), self._value.text().strip(), self._instructions.text().strip()
        )
