"""Turn raw IMAP message bytes into EmailSummary / EmailMessage objects.

Pure functions: no network, no settings, no file access. That keeps them
easy to test offline. Never use print() here (stdout is the MCP channel).
"""
import html as html_lib
import re
from collections.abc import Iterable
from datetime import datetime
from email import message_from_bytes, policy
from email.message import EmailMessage as PyEmailMessage  # stdlib type, aliased
from email.utils import getaddresses, parsedate_to_datetime

from email_mcp.models import Attachment, EmailMessage, EmailSummary
from email_mcp.utils.log_config import get_logger

log = get_logger(__name__)

MAX_BODY_CHARS = 10_000
SNIPPET_CHARS = 150
NO_SUBJECT = "(no subject)"
UNKNOWN_SENDER = "(unknown sender)"
UNNAMED_ATTACHMENT = "(unnamed)"
TRUNCATION_MARK = "\n\n[truncated]"

# --- regexes used by html_to_text -------------------------------------------
_COMMENTS = re.compile(r"<!--.*?-->", re.S)
_SCRIPT_STYLE = re.compile(r"<(script|style)\b.*?</\1\s*>", re.I | re.S)
_BLOCK_BREAKS = re.compile(r"<\s*(?:br|/p|/div|/tr|/li|/h[1-6])\b[^>]*>", re.I)
_TAGS = re.compile(r"<[^>]+>")
_INLINE_SPACE = re.compile(r"[ \t\r\f\v]+")
_BLANK_LINES = re.compile(r"\n{3,}")


# --- low-level helpers ------------------------------------------------------
def _load(raw: bytes) -> PyEmailMessage:
    """Parse raw bytes. policy.default is REQUIRED: it decodes headers and
    provides get_body() / iter_attachments(). Never raises on garbage input."""
    return message_from_bytes(raw or b"", policy=policy.default)


def _header(msg: PyEmailMessage, name: str) -> str:
    """Return a header as a clean string, or '' if missing or unreadable."""
    try:
        value = msg.get(name)
        if value is not None:
            return str(value).strip()
        else:
            return NO_SUBJECT
    except Exception as exc:
        log.warning("Could not read header %s (%s)", name, type(exc).__name__)
        return ""


def _is_read(flags: Iterable[bytes | str] | None) -> bool:
    """IMAP reports 'read' as the \\Seen flag (IMAPClient gives bytes)."""
    for flag in flags or ():
        name = flag.decode("ascii", "ignore") if isinstance(flag, bytes) else str(flag)
        if name.lower() == "\\seen":
            return True
    return False


def _part_text(part: PyEmailMessage) -> str:
    """Decode a text part, falling back to a lenient decode if that fails."""
    try:
        return part.get_content()
    except Exception as exc:
        log.warning(
            "get_content failed for %s (%s); using fallback decode",
            part.get_content_type(),
            type(exc).__name__,
        )
        payload = part.get_payload(decode=True) or b""
        try:
            return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        except LookupError:  # unknown charset name
            return payload.decode("utf-8", errors="replace")


# --- public building blocks -------------------------------------------------
def parse_date(msg: PyEmailMessage) -> datetime | None:
    """Parse the Date header. Missing or malformed dates return None."""
    raw = _header(msg, "Date")
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        log.warning("Unparseable Date header")
        return None


def parse_addresses(value: str) -> list[str]:
    """'A <a@x>, "Doe, Jane" <j@x>, b@y' -> ['A <a@x>', '"Doe, Jane" <j@x>', 'b@y']"""
    if not value:
        return []
    result: list[str] = []
    for name, addr in getaddresses([value]):
        if not addr:
            continue
        if name:
            if "," in name:
                name = f'"{name}"'
            result.append(f"{name} <{addr}>")
        else:
            result.append(addr)
    return result


def html_to_text(html: str) -> str:
    """Crude but safe HTML -> text. Drops scripts, styles, comments and tags."""
    if not html:
        return ""
    text = _COMMENTS.sub(" ", html)
    text = _SCRIPT_STYLE.sub(" ", text)
    text = _BLOCK_BREAKS.sub("\n", text)
    text = _TAGS.sub(" ", text)
    text = html_lib.unescape(text).replace("\xa0", " ")
    text = _INLINE_SPACE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    return _BLANK_LINES.sub("\n\n", text).strip()


def extract_body_text(msg: PyEmailMessage, max_chars: int = MAX_BODY_CHARS) -> str:
    """Best readable body: prefers text/plain, falls back to text/html."""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
    except Exception as exc:
        log.warning("get_body failed (%s)", type(exc).__name__)
        part = None

    text = ""
    if part is not None:
        text = _part_text(part)
        if part.get_content_type() == "text/html":
            text = html_to_text(text)

    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + TRUNCATION_MARK
    return text


def extract_attachments(msg: PyEmailMessage) -> list[Attachment]:
    """Attachment metadata only (name, type, size). Never the file contents."""
    try:
        parts = list(msg.iter_attachments())
    except Exception as exc:
        log.warning("iter_attachments failed (%s)", type(exc).__name__)
        return []

    attachments: list[Attachment] = []
    for part in parts:
        try:
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                size = len(payload)
            else:  # e.g. an attached .eml (message/rfc822)
                size = len(part.as_bytes())
            attachments.append(
                Attachment(
                    filename=part.get_filename() or UNNAMED_ATTACHMENT,
                    content_type=part.get_content_type(),
                    size_bytes=size,
                )
            )
        except Exception as exc:
            log.warning("Skipping unreadable attachment (%s)", type(exc).__name__)
    return attachments


def make_snippet(text: str, limit: int = SNIPPET_CHARS) -> str:
    """One-line preview: whitespace collapsed, cut at `limit` characters."""
    flat = " ".join((text or "").split())
    if len(flat) <= limit:
        return flat
    return flat[:limit].rstrip() + "..."


# --- the two functions the rest of the project calls ------------------------
def _sender(msg: PyEmailMessage) -> str:
    raw = _header(msg, "From")
    parsed = parse_addresses(raw)
    return parsed[0] if parsed else (raw or UNKNOWN_SENDER)


def _subject(msg: PyEmailMessage) -> str:
    return " ".join(_header(msg, "Subject").split())


def parse_summary(
    uid: int | str,
    folder: str,
    raw: bytes,
    flags: Iterable[bytes | str] | None = None,
) -> EmailSummary:
    """Light version for list/search. Never raises: a bad email gets a placeholder."""
    try:
        msg = _load(raw)
        body = extract_body_text(msg, max_chars=SNIPPET_CHARS * 4)
        return EmailSummary(
            uid=str(uid),
            folder=folder,
            sender=_sender(msg),
            subject=_subject(msg),
            date=parse_date(msg),
            is_read=_is_read(flags),
            snippet=make_snippet(body),
        )
    except Exception as exc:
        log.warning("Could not parse summary for uid=%s (%s)", uid, type(exc).__name__)
        return EmailSummary(
            uid=str(uid), folder=folder, sender=UNKNOWN_SENDER, subject=NO_SUBJECT
        )


def parse_message(
    uid: int | str,
    folder: str,
    raw: bytes,
    flags: Iterable[bytes | str] | None = None,
) -> EmailMessage:
    """Full version for get_email / reply. Never raises."""
    try:
        msg = _load(raw)
        body = extract_body_text(msg)
        return EmailMessage(
            uid=str(uid),
            folder=folder,
            sender=_sender(msg),
            subject=_subject(msg),
            date=parse_date(msg),
            is_read=_is_read(flags),
            snippet=make_snippet(body),
            to=parse_addresses(_header(msg, "To")),
            cc=parse_addresses(_header(msg, "Cc")),
            reply_to=", ".join(parse_addresses(_header(msg, "Reply-To"))) or None,
            message_id=_header(msg, "Message-ID") or None,
            in_reply_to=_header(msg, "In-Reply-To") or None,
            references=_header(msg, "References").split(),
            body_text=body,
            attachments=extract_attachments(msg),
        )
    except Exception as exc:
        log.warning("Could not parse message uid=%s (%s)", uid, type(exc).__name__)
        return EmailMessage(
            uid=str(uid), folder=folder, sender=UNKNOWN_SENDER, subject=NO_SUBJECT
        )