"""ResearchWorker: materialize a source, run deep research, collect the tree."""

from pathlib import Path

import pytest

from doccondenser.files.extractor import DocumentExtractor
from doccondenser.workers.research_worker import ResearchRequest, ResearchWorker
from doccondenser.files.writer import OutputWriter
from doccondenser.text.word_counter import VisibleWordCounter

from tests.unit.test_runner import FakeHermesRunner
from tests.unit.test_summarizer import make_config


@pytest.fixture()
def config():
    return make_config()


def make_worker(tmp_path, config, runner, kind, value, instructions, folder=None):
    return ResearchWorker(
        ResearchRequest(
            kind=kind,
            value=value,
            instructions=instructions,
            folder=Path(folder or tmp_path),
        ),
        config,
        word_counter=VisibleWordCounter(),
        writer=OutputWriter(),
        extractor=DocumentExtractor(VisibleWordCounter()),
        hermes_runner_factory=lambda command: runner,
    )


def record(worker):
    out = {"stages": [], "results": [], "failures": [], "cancelled": []}
    worker.stage.connect(out["stages"].append)
    worker.succeeded.connect(lambda report, copy: out["results"].append((report, copy)))
    worker.failed.connect(out["failures"].append)
    worker.cancelled.connect(lambda: out["cancelled"].append(True))
    return out


class TestResearchWorker:
    def test_paste_kind_saves_txt_and_copies_report(self, tmp_path, config):
        runner = FakeHermesRunner("ok")
        worker = make_worker(
            tmp_path, config, runner, "paste",
            "pasted research text words", "Research the topic deeply here",
        )
        out = record(worker)
        worker.run()

        assert out["failures"] == []
        report_path, copy_path = out["results"][0]
        assert report_path.endswith("08_report/report.md")
        assert copy_path == str(tmp_path / "research-the-topic-deeply-here.research.md")
        assert (tmp_path / "research-the-topic-deeply-here.research.md").exists()
        # Pasted text materialized: raw .txt capture + intermediate source file.
        assert any(p.suffix == ".txt" for p in tmp_path.iterdir())
        assert any(p.name.endswith(".source.md") for p in tmp_path.iterdir())
        assert "Research the topic deeply here" in runner.runs[0].prompt
        assert runner.runs[0].slug == "research-the-topic-deeply-here"
        assert "deep-research skill" in runner.runs[0].prompt

    def test_file_kind_briefs_child_with_intermediate(self, tmp_path, config):
        (tmp_path / "notes.txt").write_text("document words", encoding="utf-8")
        runner = FakeHermesRunner("ok")
        worker = make_worker(
            tmp_path, config, runner, "file", str(tmp_path / "notes.txt"),
            "Investigate the claims",
        )
        out = record(worker)
        worker.run()

        assert out["failures"] == []
        assert "notes.source.md" in runner.runs[0].prompt
        header = (tmp_path / "notes.source.md").read_text(encoding="utf-8")
        assert "source_kind: file" in header
        assert f"origin: {tmp_path / 'notes.txt'}" in header

    def test_file_kind_missing_file_fails(self, tmp_path, config):
        runner = FakeHermesRunner("ok")
        worker = make_worker(
            tmp_path, config, runner, "file", str(tmp_path / "nope.txt"), "instructions"
        )
        out = record(worker)
        worker.run()

        assert runner.runs == []
        assert out["failures"] and "nope.txt" in out["failures"][0]

    def test_runner_failure_emits_failed_no_copy(self, tmp_path, config):
        runner = FakeHermesRunner("fail")
        worker = make_worker(
            tmp_path, config, runner, "paste", "words", "Research instructions"
        )
        out = record(worker)
        worker.run()

        assert out["results"] == []
        assert "Hermes exited" in out["failures"][0]
        assert not (tmp_path / "research-instructions.research.md").exists()

    def test_runner_cancel_emits_cancelled(self, tmp_path, config):
        runner = FakeHermesRunner("cancel")
        worker = make_worker(
            tmp_path, config, runner, "paste", "words", "Research instructions"
        )
        out = record(worker)
        worker.run()

        assert out["cancelled"] == [True]
        assert out["results"] == []

    def test_missing_cli_emits_failed(self, tmp_path, config):
        runner = FakeHermesRunner("missing")
        worker = make_worker(
            tmp_path, config, runner, "paste", "words", "Research instructions"
        )
        out = record(worker)
        worker.run()

        assert out["failures"] and "not found" in out["failures"][0]

    def test_unknown_kind_rejected(self, tmp_path, config):
        runner = FakeHermesRunner("ok")
        worker = make_worker(tmp_path, config, runner, "carrier-pigeon", "x", "inst")
        out = record(worker)
        worker.run()

        assert out["failures"] and "carrier-pigeon" in out["failures"][0]
        assert runner.runs == []


class TestControllerResearch:
    def test_start_research_runs_to_completion(self, tmp_path, config, qtbot):
        from doccondenser.workers.runner import WorkerController
        from tests.unit.test_runner import FakeExtractor, FakeScanner, FakeSummarizer, FakeWriter

        controller = WorkerController(
            scanner=FakeScanner(["a.txt"]),
            extractor=FakeExtractor(),
            word_counter=VisibleWordCounter(),
            summarizer=FakeSummarizer(),
            writer=FakeWriter(),
            hermes_runner_factory=lambda command: FakeHermesRunner("ok"),
        )
        stages, results, failures = [], [], []
        controller.research_stage.connect(stages.append)
        controller.research_succeeded.connect(lambda r, c: results.append((r, c)))
        controller.research_failed.connect(failures.append)

        controller.start_research(
            "paste", "pasted words here", "Research this now", tmp_path, config
        )
        qtbot.wait_until(lambda: not controller.is_running(), timeout=5000)

        assert failures == []
        assert results and results[0][1] == str(tmp_path / "research-this-now.research.md")
        assert any("Hermes session" in s for s in stages)
