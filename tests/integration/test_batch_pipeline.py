"""End-to-end batch pipeline tests (spec §12.2, AC-02/03/08)."""

import json
import re
import threading

import docx as docx_module
import httpx
import pytest
import respx

from doccondenser.domain.models import BatchItemStatus, LengthTarget
from doccondenser.engine.summarizer import SummarizationEngine
from doccondenser.files.extractor import DocumentExtractor
from doccondenser.files.scanner import DirectoryScanner
from doccondenser.files.writer import OutputWriter
from doccondenser.llm.client import OpenAICompatClient
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.workers.runner import WorkerController

from tests.fixtures import build_epub_bytes, build_odt_bytes, build_pdf_bytes
from tests.unit.test_summarizer import make_config

API_URL = "https://openrouter.ai/api/v1/chat/completions"
TARGET_RE = re.compile(r"approximately (\d+) visible words")

SUPPORTED_SOURCES = {
    "notes.txt", "essay.md", "page.html", "report.pdf", "letter.docx",
    "agenda.odt", "memo.rtf", "novel.epub", "story.fb2",
}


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


def controller_recorder(controller: WorkerController):
    recorded = {"outcomes": [], "summaries": [], "fatal": []}
    controller.item_logged.connect(lambda outcome: recorded["outcomes"].append(outcome))
    controller.finished_batch.connect(lambda summary: recorded["summaries"].append(summary))
    controller.fatal_error.connect(lambda msg: recorded["fatal"].append(msg))
    return recorded


def llm_response(request: httpx.Request) -> httpx.Response:
    """Answer with exactly the target visible word count the prompt asks for."""
    match = TARGET_RE.search(request.content.decode("utf-8", "replace"))
    target = int(match.group(1)) if match else 10
    words = " ".join(f"w{i}" for i in range(max(1, target)))
    body = {"choices": [{"message": {"role": "assistant", "content": f"# Summary\n\n{words}"}}]}
    return httpx.Response(200, json=body)


def fixed_response(content: str) -> httpx.Response:
    body = {"choices": [{"message": {"role": "assistant", "content": content}}]}
    return httpx.Response(200, json=body)


def populate_docs_folder(folder):
    (folder / "notes.txt").write_text("Plain text with several visible words here.", "utf-8")
    (folder / "essay.md").write_text(
        "# Essay\n\nA **bold** essay with [a link](https://example.com) inside.", "utf-8"
    )
    (folder / "page.html").write_text(
        "<html><body><p>Html page with words.</p></body></html>", "utf-8"
    )
    (folder / "report.pdf").write_bytes(
        build_pdf_bytes(["Report opening paragraph words.", "Second report line."])
    )
    document = docx_module.Document()
    document.add_paragraph("Docx paragraph with words.")
    document.save(str(folder / "letter.docx"))
    (folder / "agenda.odt").write_bytes(build_odt_bytes())
    (folder / "memo.rtf").write_text(r"{\rtf1\ansi Memo body with words.}", "utf-8")
    (folder / "novel.epub").write_bytes(build_epub_bytes())
    (folder / "story.fb2").write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        "<body><p>Story body with words.</p></body></FictionBook>",
        "utf-8",
    )
    (folder / "data.csv").write_text("a,b\n1,2\n", "utf-8")
    (folder / "config.json").write_text(json.dumps({"k": 1}), "utf-8")
    sub = folder / "subdir"
    sub.mkdir()
    (sub / "nested.txt").write_text("nested words", "utf-8")


@pytest.fixture()
def config():
    return make_config()


@respx.mock
def test_batch_summarizes_all_formats_and_ignores_rest(qtbot, tmp_path, config):
    docs = tmp_path / "docs"
    docs.mkdir()
    populate_docs_folder(docs)
    respx.post(API_URL).mock(side_effect=llm_response)

    controller, _ = real_controller(config)
    recorder = controller_recorder(controller)
    controller.start_batch(docs, [LengthTarget.from_ratio(10)], config)
    qtbot.wait_until(lambda: bool(recorder["summaries"]), timeout=30000)

    for stem in ("notes", "essay", "page", "report", "letter", "agenda", "memo", "novel", "story"):
        output = docs / f"{stem}.10x.md"
        assert output.exists(), f"missing output {output.name}"
        assert output.read_text("utf-8").strip(), f"empty output {output.name}"

    # Structured data, config files and nested files are ignored (FR-02/03).
    assert (docs / "data.csv").read_text("utf-8") == "a,b\n1,2\n"
    assert (docs / "config.json").read_text("utf-8") == json.dumps({"k": 1})
    assert (docs / "subdir" / "nested.txt").read_text("utf-8") == "nested words"
    for name in ("data.10x.md", "config.10x.md", "nested.10x.md"):
        assert not (docs / name).exists()

    summary = recorder["summaries"][0]
    assert (summary.succeeded, summary.failed, summary.cancelled) == (9, 0, False)
    statuses = {o.source_name: o.status for o in recorder["outcomes"]}
    assert set(statuses) == SUPPORTED_SOURCES
    assert all(status == BatchItemStatus.SUCCEEDED for status in statuses.values())


@respx.mock
def test_multi_ratio_batch_writes_every_selected_ratio(qtbot, tmp_path, config):
    """All three ratios selected: each source gets .5x, .10x and .20x outputs."""
    docs = tmp_path / "docs"
    docs.mkdir()
    populate_docs_folder(docs)
    respx.post(API_URL).mock(side_effect=llm_response)

    controller, _ = real_controller(config)
    recorder = controller_recorder(controller)
    controller.start_batch(
        docs,
        [LengthTarget.from_ratio(5), LengthTarget.from_ratio(10), LengthTarget.from_ratio(20)],
        config,
    )
    qtbot.wait_until(lambda: bool(recorder["summaries"]), timeout=60000)

    summary = recorder["summaries"][0]
    assert summary.cancelled is False
    # 9 sources × 3 ratios = 27 outputs, all succeeded.
    assert (summary.succeeded, summary.failed) == (27, 0)
    for stem in ("notes", "essay", "page", "report", "letter", "agenda", "memo", "novel", "story"):
        for ratio in (5, 10, 20):
            output = docs / f"{stem}.{ratio}x.md"
            assert output.exists(), f"missing {output.name}"
    # Second run at all three ratios: everything already exists → all skipped.
    second = controller_recorder(controller)
    controller.start_batch(
        docs,
        [LengthTarget.from_ratio(5), LengthTarget.from_ratio(10), LengthTarget.from_ratio(20)],
        config,
    )
    qtbot.wait_until(lambda: bool(second["summaries"]), timeout=60000)
    assert second["summaries"][0].skipped == 27
    assert second["summaries"][0].succeeded == 0


@respx.mock
def test_batch_idempotent_second_run_skips_everything(qtbot, tmp_path, config):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "one.txt").write_text("some words for one", "utf-8")
    (docs / "two.md").write_text("# Two\n\nmarkdown words", "utf-8")
    respx.post(API_URL).mock(side_effect=lambda req: fixed_response("# Summary\n\nfirst run words"))

    controller, _ = real_controller(config)
    first = controller_recorder(controller)
    controller.start_batch(docs, [LengthTarget.from_ratio(10)], config)
    qtbot.wait_until(lambda: bool(first["summaries"]), timeout=30000)
    assert first["summaries"][0].succeeded == 2

    second = controller_recorder(controller)
    controller.start_batch(docs, [LengthTarget.from_ratio(10)], config)
    qtbot.wait_until(lambda: bool(second["summaries"]), timeout=30000)

    summary = second["summaries"][0]
    assert summary.skipped == 2
    assert summary.succeeded == 0
    assert [o.status for o in second["outcomes"]] == [BatchItemStatus.SKIPPED, BatchItemStatus.SKIPPED]
    # First-run outputs untouched by the second run (FR-05: existence only).
    assert (docs / "one.10x.md").read_text("utf-8") == "# Summary\n\nfirst run words"


@respx.mock
def test_stem_collision_skips_second_format(qtbot, tmp_path, config):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "book.epub").write_bytes(build_epub_bytes())
    (docs / "book.pdf").write_bytes(build_pdf_bytes(["Book pdf words here."]))
    (docs / "zulu.txt").write_text("other words entirely", "utf-8")
    respx.post(API_URL).mock(side_effect=lambda req: fixed_response("# Summary\n\nbook summary words"))

    controller, _ = real_controller(config)
    recorder = controller_recorder(controller)
    controller.start_batch(docs, [LengthTarget.from_ratio(10)], config)
    qtbot.wait_until(lambda: bool(recorder["summaries"]), timeout=30000)

    # book.epub sorts before book.pdf; exactly one book.10x.md may exist.
    assert (docs / "book.10x.md").exists()
    book_outcomes = [o for o in recorder["outcomes"] if o.source_name.startswith("book.")]
    processed = [o for o in book_outcomes if o.status == BatchItemStatus.SUCCEEDED]
    skipped = [o for o in book_outcomes if o.status == BatchItemStatus.SKIPPED]
    assert len(processed) == 1 and len(skipped) == 1
    assert processed[0].source_name == "book.epub"
    assert skipped[0].source_name == "book.pdf"
    assert recorder["summaries"][0].succeeded == 2  # book.epub + zulu.txt


@respx.mock
def test_cancel_mid_batch_preserves_written_summaries(qtbot, tmp_path, config):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "aa.txt").write_text("first file words", "utf-8")
    (docs / "bb.txt").write_text("second file words", "utf-8")

    second_request_seen = threading.Event()
    release = threading.Event()
    calls = 0

    def blocking_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 2:  # block while the SECOND file is being summarized
            second_request_seen.set()
            release.wait(timeout=15)
        # 11 visible words — inside ±15% of every tiny source's target of 10,
        # so each file needs exactly one LLM call.
        return fixed_response("# Summary\n\nsome summary words here now with enough total words present")

    respx.post(API_URL).mock(side_effect=blocking_handler)

    controller, _ = real_controller(config)
    recorder = controller_recorder(controller)
    controller.start_batch(docs, [LengthTarget.from_ratio(10)], config)

    qtbot.wait_until(second_request_seen.is_set, timeout=15000)
    assert (docs / "aa.10x.md").exists()  # file 1 fully written before cancel
    controller.cancel_active()
    release.set()
    qtbot.wait_until(lambda: bool(recorder["summaries"]), timeout=30000)

    summary = recorder["summaries"][0]
    assert summary.cancelled is True
    assert (docs / "aa.10x.md").exists()  # already-written summary preserved
    assert not (docs / "bb.10x.md").exists()  # in-flight file discarded, pending never started
