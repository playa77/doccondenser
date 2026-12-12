"""End-to-end paste pipeline tests (spec §12.2, AC-06)."""

from datetime import date

import httpx
import pytest
import respx

from doccondenser.domain.models import LengthTarget
from doccondenser.engine.summarizer import SummarizationEngine
from doccondenser.files.extractor import DocumentExtractor
from doccondenser.files.scanner import DirectoryScanner
from doccondenser.files.writer import OutputWriter
from doccondenser.llm.client import OpenAICompatClient
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.workers.runner import WorkerController

from tests.unit.test_summarizer import make_config

API_URL = "https://openrouter.ai/api/v1/chat/completions"


def real_controller(config):
    word_counter = VisibleWordCounter()
    controller = WorkerController(
        scanner=DirectoryScanner(),
        extractor=DocumentExtractor(word_counter),
        word_counter=word_counter,
        summarizer=SummarizationEngine(OpenAICompatClient(), word_counter),
        writer=OutputWriter(),
    )
    return controller, word_counter


def llm_response(request: httpx.Request) -> httpx.Response:
    body = {"choices": [{"message": {"role": "assistant", "content": "# Paste Summary\n\ncondensed paste words"}}]}
    return httpx.Response(200, json=body)


@pytest.fixture()
def config():
    return make_config()


@respx.mock
def test_paste_writes_sequential_daily_files(qtbot, tmp_path, config):
    docs = tmp_path / "docs"
    docs.mkdir()
    respx.post(API_URL).mock(side_effect=llm_response)

    controller, _ = real_controller(config)
    results = []
    controller.paste_succeeded.connect(lambda path, result: results.append(path))
    controller.paste_failed.connect(lambda msg: pytest.fail(f"paste failed: {msg}"))

    today = date.today().isoformat()  # paste paths use the real current date

    controller.start_paste(
        docs, "first pasted text with words " * 10, [LengthTarget.from_ratio(10)], config
    )
    qtbot.wait_until(lambda: bool(results), timeout=30000)
    first = docs / f"{today}-001.md"
    assert first.exists()
    assert "condensed paste words" in first.read_text("utf-8")

    controller.start_paste(
        docs, "second pasted text with words " * 10, [LengthTarget.from_ratio(10)], config
    )
    qtbot.wait_until(lambda: len(results) == 2, timeout=30000)
    second = docs / f"{today}-002.md"
    assert second.exists()
    assert "condensed paste words" in second.read_text("utf-8")

    # No dedup: identical paste still produces the next file.
    controller.start_paste(
        docs, "first pasted text with words " * 10, [LengthTarget.from_ratio(10)], config
    )
    qtbot.wait_until(lambda: len(results) == 3, timeout=30000)
    assert (docs / f"{today}-003.md").exists()
