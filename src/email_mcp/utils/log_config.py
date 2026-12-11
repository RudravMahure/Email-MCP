"""Central logging setup for the email MCP server.

IMPORTANT: with the stdio transport, stdout is the MCP protocol channel.
Everything in this module writes to stderr. Never use print() in this project.
"""
from __future__ import annotations

import logging
import os
import sys

from dotenv import load_dotenv

# Make LOG_LEVEL (and the secrets we redact below) visible via os.getenv.
# Does not override variables already set by VS Code's envFile.
load_dotenv()

_LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_VALID_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}

# Libraries that can log raw protocol traffic (including login commands)
# when the root level is DEBUG. We keep them quiet no matter what.
_NOISY_LOGGERS = ("imapclient", "asyncio", "httpx", "httpcore")

# Env vars whose values must never appear in a log line.
_SECRET_ENV_VARS = ("EMAIL_PASSWORD", "GEMINI_API_KEY")

_configured = False


def _collect_secrets() -> list[str]:
    """Gather secret values from the environment (longest first)."""
    secrets: set[str] = set()
    for name in _SECRET_ENV_VARS:
        value = os.getenv(name, "").strip()
        if len(value) >= 6:  # ignore empty or placeholder-short values
            secrets.add(value)
            secrets.add(value.replace(" ", ""))  # Gmail shows app passwords with spaces
    return sorted(secrets, key=len, reverse=True)


class _RedactingFormatter(logging.Formatter):
    """Formats records normally, then masks any known secret in the output."""

    def __init__(self, *args, secrets: list[str], **kwargs):
        super().__init__(*args, **kwargs)
        self._secrets = secrets

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)  # includes tracebacks
        for secret in self._secrets:
            text = text.replace(secret, "***REDACTED***")
        return text


def setup_logging() -> None:
    """Configure logging once for the whole process. Safe to call repeatedly."""
    global _configured
    if _configured:
        return

    requested = os.getenv("LOG_LEVEL", "INFO").strip().upper()
    level_name = requested if requested in _VALID_LEVELS else "INFO"

    handler = logging.StreamHandler(sys.stderr)  # <- never stdout
    handler.setFormatter(
        _RedactingFormatter(_LOG_FORMAT, _DATE_FORMAT, secrets=_collect_secrets())
    )

    root = logging.getLogger()
    root.setLevel(level_name)
    root.addHandler(handler)

    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    _configured = True

    if requested != level_name:
        logging.getLogger(__name__).warning(
            "Invalid LOG_LEVEL=%r, falling back to INFO", requested
        )


def get_logger(name: str) -> logging.Logger:
    """Return a logger for a module. Usage: log = get_logger(__name__)"""
    setup_logging()
    return logging.getLogger(name)