"""Logging setup with API-key redaction (tech spec §8.4, §7)."""

import logging
import os
import re
from pathlib import Path
from typing import Callable

from logging.handlers import RotatingFileHandler

StateDir = Path.home() / ".local" / "state" / "doccondenser"
DefaultLogPath = StateDir / "app.log"

_BEARER_RE = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_REDACTED = "[REDACTED]"


class SecretRedactionFilter(logging.Filter):
    """Scrubs configured secrets and ``Bearer <token>`` spans from records."""

    def __init__(self, secrets: Callable[[], list[str]]) -> None:
        super().__init__()
        self._secrets = secrets

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        for secret in self._secrets():
            if secret:
                message = message.replace(secret, _REDACTED)
        message = _BEARER_RE.sub(f"Bearer {_REDACTED}", message)
        record.msg = message
        record.args = None
        return True


def configure_logging(
    secrets_provider: Callable[[], list[str]],
    logger_name: str = "doccondenser",
) -> logging.Logger:
    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.DEBUG if os.environ.get("DOCCONDENSER_DEBUG") else logging.INFO)
    logger.handlers.clear()
    logger.propagate = False

    log_path = Path(os.environ.get("DOCCONDENSER_LOG_PATH", DefaultLogPath))
    handlers: list[logging.Handler] = []
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(log_path.parent, 0o700)
        except OSError:
            # Best-effort only: the log holds no secrets (redaction filter),
            # and DOCCONDENSER_LOG_PATH may point into a dir we don't own.
            pass
        handlers.append(
            RotatingFileHandler(
                log_path, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
            )
        )
    except OSError:
        # Optional log: a bad DOCCONDENSER_LOG_PATH must not crash startup.
        pass
    handlers.append(logging.StreamHandler())

    redaction = SecretRedactionFilter(secrets_provider)
    for handler in handlers:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        handler.addFilter(redaction)
        logger.addHandler(handler)

    # Guard against records reaching other loggers' handlers unredacted.
    logger.addFilter(redaction)
    return logger
