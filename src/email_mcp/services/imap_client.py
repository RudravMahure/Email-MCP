"""Read-only IMAP access: connect, list folders, list / get / search messages.

Design rules
- One short-lived connection per call (connect -> work -> log out).
- Folders are opened read-only and messages are fetched with BODY.PEEK[], so
  reading an email never marks it as read and nothing is ever changed.
- Raw bytes go to utils/parsing.py; this module returns EmailSummary / EmailMessage.
- Errors become MailError with short, safe messages (never the password).
- Never use print() (stdout is the MCP channel) and never log email content.
"""
import imaplib
import ssl
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date

from imapclient import IMAPClient
from imapclient.exceptions import LoginError

from email_mcp.models import EmailMessage, EmailSummary
from email_mcp.settings import settings
from email_mcp.utils.log_config import get_logger
from email_mcp.utils.parsing import parse_message, parse_summary

log = get_logger(__name__)

DEFAULT_LIMIT = 10
MAX_LIMIT = 50  # the AI pays for every email we return
CONNECT_TIMEOUT = 30  # seconds; without it a bad network hangs the server
MAX_QUERY_CHARS = 200
MAX_FOLDER_CHARS = 100

# BODY.PEEK[] = the whole message WITHOUT setting the \Seen flag.
FETCH_ITEMS = ["BODY.PEEK[]", "FLAGS"]

_Row = tuple[int, bytes, tuple]  # (uid, raw message bytes, flags)


class MailError(Exception): #MailError inherits the Exception class. we have our own custom error handling class
    """A mailbox problem, worded so it is safe to show to the AI."""


# --- error translation ------------------------------------------------------
@contextmanager
def _translate_errors() -> Generator[None]:
    """Turn library and network errors into MailError (never leaking secrets)."""
    try:
        yield
    except MailError:
        raise
    except LoginError as exc:
        log.exception("IMAP login failed")
        raise MailError(
            "IMAP login failed. Check EMAIL_ID and EMAIL_PASSWORD in .env "
            "(Gmail needs an App Password, not your normal password)."
        ) from exc
    except imaplib.IMAP4.abort as exc:  # must come before IMAP4.error (its parent)
        log.exception("IMAP connection aborted")
        raise MailError("The connection to the mail server was lost. Try again.") from exc
    except TimeoutError as exc:  # must come before OSError (its parent)
        log.exception("IMAP timeout")
        raise MailError("The mail server did not respond in time. Try again.") from exc
    except ssl.SSLError as exc:  # must come before OSError (its parent)
        log.exception("IMAP TLS error")
        raise MailError("The secure connection to the mail server failed.") from exc
    except OSError as exc:
        log.exception("IMAP network error")
        raise MailError(
            "Could not reach the mail server. Check IMAP_HOST, IMAP_PORT "
            "and your internet connection."
        ) from exc
    except imaplib.IMAP4.error as exc:
        log.exception("IMAP error")
        raise MailError("The mail server reported an error. See the server logs.") from exc


# --- connection -------------------------------------------------------------
def _safe_logout(client: IMAPClient) -> None:
    """Close a connection, never raising (it may already be broken)."""
    try:
        client.logout()
    except Exception:
        try:
            client.shutdown()
        except Exception:
            pass


def connect() -> IMAPClient:
    """Open an SSL connection and log in. The caller must close it.

    Prefer open_folder() / list_folders(), which always close the connection.
    """
    with _translate_errors():
        log.info("Connecting to IMAP %s:%s", settings.imap_host, settings.imap_port)
        client = IMAPClient(
            settings.imap_host,
            port=settings.imap_port,
            ssl=True,
            timeout=CONNECT_TIMEOUT,
        )
        try:
            client.login(settings.email_id, settings.email_password)
        except BaseException:
            _safe_logout(client)  # don't leave a half-open connection behind
            raise
        log.info("IMAP login successful")
        return client


@contextmanager
def _session() -> Generator[IMAPClient]:
    """Logged-in connection that is ALWAYS closed afterwards."""
    client = connect()
    try:
        with _translate_errors():
            yield client
    finally:
        _safe_logout(client)


@contextmanager
def open_folder(folder: str = "INBOX") -> Generator[IMAPClient]:
    """Logged-in connection with `folder` selected READ-ONLY."""
    folder = _check_folder(folder)
    with _session() as client:
        try:
            client.select_folder(folder, readonly=True)
        except imaplib.IMAP4.abort:
            raise  # a dropped connection is not "folder not found"
        except imaplib.IMAP4.error as exc:
            log.warning("Could not select folder %r (%s)", folder, type(exc).__name__)
            raise MailError(
                f"Folder {folder!r} could not be opened. "
                "Use list_folders to see the valid names."
            ) from exc
        yield client


# --- input checks -----------------------------------------------------------
def _check_folder(folder: str) -> str:
    name = folder.strip() if isinstance(folder, str) else ""
    if not name:
        raise MailError("folder must not be empty.")
    if len(name) > MAX_FOLDER_CHARS or any(ord(ch) < 32 for ch in name):
        raise MailError("folder name is not valid.")
    return name


def _to_uid(uid: int | str) -> int:
    try:
        value = int(str(uid).strip())
    except ValueError:
        raise MailError("uid must be a whole number, as returned by list_emails.") from None
    if value < 1:
        raise MailError("uid must be a positive whole number.")
    return value


def _clamp_limit(limit: int) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        raise MailError("limit must be a whole number.") from None
    return max(1, min(value, MAX_LIMIT))


def _clean(value: str | None, name: str) -> str | None:
    """Strip a search text; empty -> None; absurdly long -> error."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > MAX_QUERY_CHARS:
        raise MailError(f"{name} is too long (max {MAX_QUERY_CHARS} characters).")
    return text


# --- fetching ---------------------------------------------------------------
def _raw_bytes(data: dict) -> bytes:
    """The raw message from a fetch result. Servers answer BODY.PEEK[] as BODY[]."""
    for key in (b"BODY[]", b"RFC822"):
        if key in data:
            return data[key]
    return b""


def _fetch_rows(client: IMAPClient, uids: list[int], limit: int) -> list[_Row]:
    """Fetch the newest `limit` messages, newest first."""
    newest = sorted(uids, reverse=True)[:limit]
    if not newest:
        return []
    fetched = client.fetch(newest, FETCH_ITEMS)
    rows: list[_Row] = []
    for uid in newest:
        data = fetched.get(uid)
        if not data:
            log.warning("Server returned nothing for uid=%s", uid)
            continue
        rows.append((uid, _raw_bytes(data), tuple(data.get(b"FLAGS", ()))))
    return rows


# --- public API -------------------------------------------------------------
def list_folders() -> list[str]:
    """Names of the folders (Gmail: labels) that can be opened, sorted."""
    with _session() as client:
        folders = client.list_folders()
    names = [
        name
        for flags, _delimiter, name in folders
        if b"\\noselect" not in [f.lower() for f in flags]
    ]
    log.info("Found %d folders", len(names))
    return sorted(names)


def list_messages(
    folder: str = "INBOX",
    limit: int = DEFAULT_LIMIT,
    unread_only: bool = False,
) -> list[EmailSummary]:
    """The newest `limit` emails in `folder`, newest first."""
    folder = _check_folder(folder)
    limit = _clamp_limit(limit)
    with open_folder(folder) as client:
        uids = client.search(["UNSEEN"] if unread_only else ["ALL"])
        log.info("Found %d matching messages in %s", len(uids), folder)
        rows = _fetch_rows(client, uids, limit)
    # Parse after the connection is closed: it keeps the connection short.
    return [parse_summary(uid, folder, raw, flags) for uid, raw, flags in rows]


def get_message(folder: str, uid: int | str) -> EmailMessage:
    """One full email. Raises MailError if the uid does not exist."""
    folder = _check_folder(folder)
    uid_int = _to_uid(uid)
    with open_folder(folder) as client:
        rows = _fetch_rows(client, [uid_int], 1)
    if not rows:
        raise MailError(f"No email with uid {uid_int} in folder {folder!r}.")
    _uid, raw, flags = rows[0]
    return parse_message(uid_int, folder, raw, flags)


def build_search_criteria(
    *,
    from_addr: str | None = None,
    subject: str | None = None,
    text: str | None = None,
    since: date | None = None,
    before: date | None = None,
    unread_only: bool = False,
) -> list[str | date]:
    """IMAP search criteria as a LIST (IMAPClient then quotes every value).

    Never build one combined string from user or AI input: IMAPClient does not
    quote a single string, which would allow search-command injection.
    """
    for label, value in (("since", since), ("before", before)):
        if value is not None and not isinstance(value, date):
            raise MailError(f"{label} must be a date.")

    criteria: list[str | date] = []
    if unread_only:
        criteria.append("UNSEEN")
    for keyword, label, value in (
        ("FROM", "from_addr", from_addr),
        ("SUBJECT", "subject", subject),
        ("TEXT", "text", text),
    ):
        cleaned = _clean(value, label)
        if cleaned:
            criteria += [keyword, cleaned]
    if since:
        criteria += ["SINCE", since]
    if before:
        criteria += ["BEFORE", before]
    return criteria or ["ALL"]


def search_messages(
    folder: str = "INBOX",
    *,
    from_addr: str | None = None,
    subject: str | None = None,
    text: str | None = None,
    since: date | None = None,
    before: date | None = None,
    unread_only: bool = False,
    limit: int = DEFAULT_LIMIT,
) -> list[EmailSummary]:
    """Emails matching ALL the given filters, newest first."""
    folder = _check_folder(folder)
    limit = _clamp_limit(limit)
    criteria = build_search_criteria(
        from_addr=from_addr, subject=subject, text=text,
        since=since, before=before, unread_only=unread_only,
    )
    # Non-ASCII search text (names, other languages) needs an explicit charset.
    charset = "UTF-8" if any(isinstance(c, str) and not c.isascii() for c in criteria) else None
    used = [
        name for name, value in (
            ("from", from_addr), ("subject", subject), ("text", text),
            ("since", since), ("before", before), ("unread", unread_only),
        ) if value
    ]
    log.info("Searching %s (filters: %s)", folder, ", ".join(used) or "none")  # names only, no values

    with open_folder(folder) as client:
        uids = client.search(criteria, charset=charset)
        log.info("Search matched %d messages", len(uids))
        rows = _fetch_rows(client, uids, limit)
    return [parse_summary(uid, folder, raw, flags) for uid, raw, flags in rows]
