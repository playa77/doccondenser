"""Tests for SecretRedactionFilter and configure_logging."""

import logging
import os

from doccondenser.observability.logging_setup import (
    SecretRedactionFilter,
    configure_logging,
)

from tests.unit.test_summarizer import _BASE_CONFIG


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records: list[str] = []

    def emit(self, record):
        self.records.append(record.getMessage())


def make_logger():
    logger = logging.getLogger("test.redaction")
    logger.handlers.clear()
    logger.propagate = False
    cap = Capture()
    logger.addHandler(cap)
    logger.setLevel(logging.DEBUG)
    return logger, cap


def redactor_filter():
    return SecretRedactionFilter(secrets=lambda: ["sk-test-abc123"])


class TestSecretRedactionFilter:
    def test_bearer_token_redacted(self):
        logger, cap = make_logger()
        f = redactor_filter()
        logger.addFilter(f)
        logger.warning("Request failed with Authorization: Bearer sk-live-999")
        assert "sk-live-999" not in cap.records[0]
        assert "[REDACTED]" in cap.records[0]

    def test_configured_key_redacted_anywhere(self):
        logger, cap = make_logger()
        logger.addFilter(redactor_filter())
        logger.warning("using key sk-test-abc123 for provider")
        assert "sk-test-abc123" not in cap.records[0]
        assert "[REDACTED]" in cap.records[0]

    def test_clean_record_untouched(self):
        logger, cap = make_logger()
        logger.addFilter(redactor_filter())
        logger.warning("summarized book.epub: 512 / 1024 words")
        assert cap.records[0] == "summarized book.epub: 512 / 1024 words"


    def test_survives_unusable_log_path(self, tmp_path, monkeypatch):
        """A bad DOCCONDENSER_LOG_PATH must not crash startup (#review-8)."""
        blocker = tmp_path / "blocker"
        blocker.write_text("x")  # a FILE: mkdir/handler under it cannot work
        monkeypatch.setenv("DOCCONDENSER_LOG_PATH", str(blocker / "sub" / "app.log"))
        logger = configure_logging(secrets_provider=lambda: [])
        logger.warning("stderr only")  # must not raise
        assert logger.handlers  # still usable


class TestSecretRegistry:
    """app.py's secrets provider must track keys added after launch (#review-3)."""

    def test_tracks_config_updates(self):
        from dataclasses import replace as data_replace

        from doccondenser.app import SecretRegistry

        registry = SecretRegistry(_BASE_CONFIG)
        assert registry() == ["", "", ""]  # two provider keys + empty Exa key

        keyed = data_replace(
            _BASE_CONFIG,
            providers=dict(
                _BASE_CONFIG.providers
                | {
                    "openrouter": data_replace(
                        _BASE_CONFIG.providers["openrouter"], api_key="sk-later"
                    )
                }
            ),
        )
        registry.update(keyed)
        assert registry() == ["sk-later", "", ""]


class TestConfigureLogging:
    def test_returns_logger_writing_to_file(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DOCCONDENSER_LOG_PATH", str(tmp_path / "app.log"))
        logger = configure_logging(secrets_provider=lambda: ["sk-test-abc123"])
        logger.warning("hello log with Bearer sk-test-abc123")
        for handler in logger.handlers:
            handler.flush()
        content = (tmp_path / "app.log").read_text()
        assert "hello log" in content
        assert "sk-test-abc123" not in content
        assert "[REDACTED]" in content

    def test_survives_unchmoddable_log_dir(self, tmp_path, monkeypatch):
        """Log dir chmod is best-effort: e.g. DOCCONDENSER_LOG_PATH in /tmp."""
        monkeypatch.setenv("DOCCONDENSER_LOG_PATH", str(tmp_path / "app.log"))
        real_chmod = os.chmod

        def denying_chmod(path, mode, *args, **kwargs):
            real_chmod(path, mode, *args, **kwargs)  # chmod succeeds
            raise PermissionError(1, "Operation not permitted", str(path))

        monkeypatch.setattr(
            "doccondenser.observability.logging_setup.os.chmod", denying_chmod
        )
        logger = configure_logging(secrets_provider=lambda: [])
        logger.warning("still logs")
        for handler in logger.handlers:
            handler.flush()
        assert "still logs" in (tmp_path / "app.log").read_text()
