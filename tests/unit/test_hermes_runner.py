"""HermesRunner: spawn `hermes chat -q`, stream output, cancel kills the group.

Tests use stub executables written to tmp (no real Hermes, no network).
"""

import subprocess
import threading
import time

import pytest

from doccondenser.domain.errors import HermesRunError
from doccondenser.hermes.runner import HermesRunSpec, HermesRunner


def make_stub(tmp_path, name, script):
    stub = tmp_path / name
    stub.write_text("#!/usr/bin/env python3\n" + script, encoding="utf-8")
    stub.chmod(0o755)
    return stub


def ok_stub(tmp_path, report_path):
    return make_stub(
        tmp_path,
        "hermes-ok",
        "import sys\n"
        "sys.stdout.write('fetching evidence\\n')\n"
        "sys.stdout.flush()\n"
        "from pathlib import Path\n"
        f"Path(r'{report_path}').parent.mkdir(parents=True, exist_ok=True)\n"
        f"Path(r'{report_path}').write_text('# Report\\n\\n## Bottom line\\n\\nJudgment.\\n')\n"
        "print('done')\n",
    )


def make_spec(tmp_path, prompt="analyze this document"):
    return HermesRunSpec(
        prompt=prompt,
        slug="test-run",
        label="analysis: test",
        report_path=tmp_path / "RESEARCH" / "test-run" / "08_report" / "report.md",
    )


class TestResolve:
    def test_missing_binary_raises(self):
        with pytest.raises(HermesRunError, match="not found"):
            HermesRunner("/nonexistent/hermes-xyz").resolve()

    def test_missing_path_command_raises(self):
        with pytest.raises(HermesRunError):
            HermesRunner("/nonexistent/dir/hermes").resolve()

    def test_pathlike_command_resolved_directly(self, tmp_path):
        stub = make_stub(tmp_path, "hermes-stub", "pass\n")
        assert HermesRunner(str(stub)).resolve() == str(stub)

    def test_blank_command_raises(self):
        with pytest.raises(HermesRunError):
            HermesRunner("  ").resolve()


class TestRun:
    def test_success_streams_and_verifies_report(self, tmp_path):
        spec = make_spec(tmp_path)
        stub = ok_stub(tmp_path, spec.report_path)
        lines = []
        result = HermesRunner(str(stub)).run(spec, threading.Event(), lines.append)
        assert result.ok is True
        assert result.error == ""
        assert any("fetching evidence" in line for line in lines)
        assert spec.report_path.exists()

    def test_invocation_carries_exact_flags(self, tmp_path):
        stub = make_stub(
            tmp_path,
            "echo-args",
            "import sys; print('ARGS:' + ' '.join(sys.argv[1:]))\n",
        )
        spec = make_spec(tmp_path, prompt="UNIQUE PROMPT TEXT")
        lines = []
        HermesRunner(str(stub)).run(spec, threading.Event(), lines.append)
        joined = " ".join(lines)
        assert "chat" in joined and "-q" in joined
        assert "--quiet" in joined and "--yolo" in joined
        assert "--max-turns" in joined and "200" in joined
        assert "UNIQUE PROMPT TEXT" in joined

    def test_nonzero_exit_fails_with_tail(self, tmp_path):
        stub = make_stub(
            tmp_path, "fail-exit", "print('exploded badly')\nimport sys; sys.exit(3)\n"
        )
        result = HermesRunner(str(stub)).run(make_spec(tmp_path), threading.Event(), lambda line: None)
        assert result.ok is False
        assert "3" in result.error
        assert any("exploded badly" in line for line in result.tail)

    def test_missing_report_fails_with_sessions_hint(self, tmp_path):
        stub = make_stub(tmp_path, "no-report", "print('did things')\n")
        result = HermesRunner(str(stub)).run(make_spec(tmp_path), threading.Event(), lambda line: None)
        assert result.ok is False
        assert "sessions browse" in result.error
        assert not result.cancelled

    def test_cancel_kills_process_group_without_orphan(self, tmp_path):
        stub = make_stub(
            tmp_path,
            "slow-stub",
            "import time\nprint('started', flush=True)\ntime.sleep(60)\n",
        )
        cancel = threading.Event()
        holder = {}

        def run_it():
            holder["result"] = HermesRunner(str(stub)).run(
                make_spec(tmp_path), cancel, lambda line: None
            )

        thread = threading.Thread(target=run_it)
        thread.start()
        time.sleep(1.0)  # let the child start and print
        cancel.set()
        thread.join(timeout=20)
        result = holder["result"]
        assert result.ok is False
        assert result.cancelled is True
        # Review-focus: no orphaned child process survives the cancel.
        check = subprocess.run(["pgrep", "-f", str(stub)], capture_output=True)
        assert check.returncode != 0, "stub process still alive after cancel"

    def test_runner_reports_missing_command_without_spawning(self):
        runner = HermesRunner("/nonexistent/hermes-xyz")
        with pytest.raises(HermesRunError):
            runner.resolve()
