"""Application settings, loaded once from environment variables (.env).

Fails fast with a clear message if something required is missing or invalid.
Never log or print the password.
"""
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

from email_mcp.utils.log_config import get_logger

load_dotenv()  # reads .env into os.environ (does not override real env vars)

log = get_logger(__name__)


def _require(name: str) -> str:
    """Return a required environment variable, or raise a clear error."""
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(
            f"Missing required environment variable: {name}. Add it to your .env file."
        )
    return value


def _port(name: str, default: int) -> int:
    """Return a port number from the environment, with a default."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        port = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be a number, but got {raw!r}.") from None
    if not 1 <= port <= 65535:
        raise RuntimeError(f"{name} must be between 1 and 65535, but got {port}.")
    return port


@dataclass(frozen=True)
class Settings:
    imap_host: str
    imap_port: int
    smtp_host: str
    smtp_port: int
    email_id: str
    email_password: str = field(repr=False)  # keeps the password out of print(settings)


def _load_settings() -> Settings:
    try:
        return Settings(
            imap_host=_require("IMAP_HOST"),
            imap_port=_port("IMAP_PORT", 993),
            smtp_host=_require("SMTP_HOST"),
            smtp_port=_port("SMTP_PORT", 587),
            email_id=_require("EMAIL_ID"),
            email_password=_require("EMAIL_PASSWORD"),
        )
    except RuntimeError as exc:
        log.error("Invalid configuration: %s", exc)
        raise  # stop here: the server must not run half-configured


settings = _load_settings()