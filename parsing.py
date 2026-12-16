"""Turn the raw IMAP bytes into  EmailSummary and EmailMessage objects.

Pure functions: no network, no internet, no file access. That keeps them easy to test offline.
Never use print() here (MCP is stdout channel)
"""

import html as html_lib
import re
from collections.abc import Iterable
from datetime import datetime
from email import message_from_bytes, policy
from email.message import EmailMessage as PyEmailMessage
from email.utils import getaddresses, parsedate_to_datetime

from bs4 import BeautifulStoneSoup, Comment

from email_mcp.models import EmailMessage, EmailSummary, Attachments
from email_mcp.utils.log_config import get_logger

log = get_logger(__name__)


MAX_BODY_CHARS = 10_000
MAX_HTML_CHARS = 500_000  # don't feed huge HTML to the parser
SNIPPET_CHARS = 150
NO_SUBJECT = "(no subject)"
UNKNOWN_SENDER = "(unknown sender)"
UNNAMED_ATTACHMENT = "(unnamed)"
TRUNCATION_MARK = "\n\n[truncated]"

# --- html_to_text configuration ---------------------------------------------
# Tags whose content is never readable text.
_REMOVE_TAGS = [
    "script", "style", "head", "noscript", "template",
    "svg", "iframe", "object", "embed",
]

# Tags that should start/end a new line in the output.
_BLOCK_TAGS = [
    "p", "div", "tr", "li", "ul", "ol", "dl", "dt", "dd", "table",
    "h1", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "pre", "hr", "section", "article", "header", "footer",
]

# Inline styles that hide text from the human reader (preheaders, tricks).
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none"
    r"|visibility\s*:\s*hidden"
    r"|mso-hide\s*:\s*all"
    r"|(?:font-size|opacity)\s*:\s*0(?:\.0+)?(?:px|pt|em|rem|%)?\s*(?:;|!|$)",
    re.I,
)

# Invisible characters that marketing emails use as padding.
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad\u034f"))

# Whitespace cleanup (used by both the bs4 path and the fallback).
_INLINE_SPACE = re.compile(r"[ \t\r\f\v]+")
_BLANK_LINES = re.compile(r"\n{3,}")

# Used only by the regex fallback.
_COMMENTS = re.compile(r"<!--.*?-->", re.S)
_SCRIPT_STYLE = re.compile(r"<(script|style)\b.*?</\1\s*>", re.I | re.S)
_BLOCK_BREAKS = re.compile(r"<\s*(?:br|/p|/div|/tr|/li|/h[1-6])\b[^>]*>", re.I)
_TAGS = re.compile(r"<[^>]+>")

# Name	            Pattern	                                        Matches	                                                Why
# _COMMENTS	        <!--.*?-->	                                    HTML comments	                                        Not visible text
# _SCRIPT_STYLE	    <(script|style)\b.*?</\1\s*>	                A whole <script>…</script> or <style>…</style> block	The code inside isn't readable text, and scripts could carry hostile content
# _BLOCK_BREAKS	    <\s*(?:br|/p|/div|/tr|/li|/h[1-6])\b[^>]*>	    <br>, </p>, </div>, and so on	                        Where a visual line break happens
# _TAGS	            <[^>]+>	                                        Any remaining tag	                                    Removed
# _INLINE_SPACE	    [ \t\r\f\v]+	                                Runs of spaces and tabs	                                Collapsed to one space
# _BLANK_LINES	    \n{3,}	                                        Three or more newlines	                                Collapsed to two

# Details:
# .*? means "any characters, as few as possible", so it stops at the first closing marker instead of swallowing the rest of the email.
# re.S lets . match newlines too, so a script spanning many lines is removed completely.
# re.I ignores case, so <SCRIPT> is caught.
# \1 means "the same word that matched in the brackets", so <script> is closed by </script>, not </style>.

# --- low-level helpers ------------------------------------------------------

# Raw data from IMAP is convert into message so get_body() or iter_attachments() can be used further 
def _load(raw: bytes) -> PyEmailMessage:
    """Parse raw bytes. policy.default is REQUIRED: it decodes headers and
    provides get_body() / iter_attachments(). Never raises on garbage input."""
    return message_from_bytes(raw or b"",policy=policy.default)

def _header(msg: PyEmailMessage, name: str) -> str:
    """Returns a header as clean string or ' ' if missing or unreadable"""
    try:
        value = msg.get(name)
        if value is not None:
            return str(value).strip()
        else:
            return ""
    except Exception as exec:
        log.warning("Could not read header %s (%s)",name,type(exec).__name__)
        return ""

def _is_read(flags: Iterable[bytes | str] | None) -> bool:
    """IMAP reports 'read' as the \\Seen flag (IMAPClient gives bytes)."""
    for flag in flags or ():
        if isinstance(flag,bytes):
            value = flag.decode("ascii","ignore")
        else:
            value = str(flag)
        
        if value.lower() == "\\seen":
            return True
    return False

def _part_text(part: PyEmailMessage) -> str:
    """Decode a text part, falling back to a lenient decode if that fails."""
    
    try:
        return part.get_content()
    except Exception as exec:
        log.warning(
            "get_content failed for %s (%s); using fallback decode",
            part.get_content_type(),
            type(exec).__name__,
        )
    
    payload = part.get_payload(decode=True) or b""
    try:
        return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    except LookupError: #unknown charset name
        return payload.decode("utf-8", errors="replace")
     
# --- HTML -> text -----------------------------------------------------------
def _tidy(text: str) -> str:
    """Shared whitespace cleanup for both HTML paths."""
    text = text.translate(_ZERO_WIDTH).replace("\xa0", " ")
    text = _INLINE_SPACE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    return _BLANK_LINES.sub("\n\n", text).strip()

    # Line	                            What it does
    # text.translate(_ZERO_WIDTH)	    Deletes every invisible character listed in the table
    # .replace("\xa0", " ")	            Turns a non-breaking space (the &nbsp; character) into a normal space
    # _INLINE_SPACE.sub(" ", text)	    Replaces any run of spaces or tabs with one space
    # text.split("\n")	                Cuts the text into a list of lines
    # line.strip()	                    Removes spaces from both ends of a line
    # "\n".join(...)	                Glues the cleaned lines back together
    # _BLANK_LINES.sub("\n\n", text)	Shrinks 3 or more newlines to 2 (so at most one blank line)
    # .strip()	                        Trims the whole text


def _html_to_text_regex(html: str) -> str:
    """Old regex-based converter. Kept only as a fallback if BeautifulSoup fails."""
    text = _COMMENTS.sub(" ", html)      # 1. remove comments
    text = _SCRIPT_STYLE.sub(" ", text)  # 2. remove scripts and styles (with their content)
    text = _BLOCK_BREAKS.sub("\n", text) # 3. <br>, </p>... become line breaks
    text = _TAGS.sub(" ", text)          # 4. remove all other tags
    return _tidy(html_lib.unescape(text))  

def html_to_text(html: str) -> str:
    """HTML -> readable text using a real HTML parser.

    Drops scripts/styles/comments and text hidden from the reader,
    keeps inline words together, and turns block tags into line breaks.
    """
    # if variable html doesn't have any value
    if not html:
        return ""
    
    # only get to the maximum characters define the variable
    html = html[:MAX_HTML_CHARS]
    
    try:
        soup = BeautifulStoneSoup(html,"html.parser")
        
        # 1. Remove non-text tags (with everything inside them.)
        for tags in soup.find_all(_REMOVE_TAGS):
            if not tags.decomposed:
                tags.decompose()
        
        # 2.Remove comments (eg. <!-- Outlook -->)
        for comments in soup.find_all(string=lambda s: isinstance(s, Comment)):
            comments.extract()
        
        # 3. Remove text that is hidden from the human reader.
        hidden = [
            *soup.find_all(attrs={"hidden":True}),
            *soup.find_all(style=_HIDDEN_STYLE),
        ]
        for tag in hidden:
            if not tag.decomposed:
                tag.decompose()
        
        # 4. Mark line break. Inline tags (<b>, <a>, <span>) get none,
        # so "Hel<b>lo<b> stays "Hello".
        for br in soup.find_all("br"):
            br.replace_with("\n")
        for tag in soup.find_all(_BLOCK_TAGS):
            tag.insert_before("\n")
            tag.insert_after("\n")
        for cell in soup.find_all(["td","th"]):
            cell.insert_after(" ")
        
        return _tidy(soup.get_text())
    
    except Exception as exc:  # e.g. RecursionError on absurdly nested HTML
        log.warning("BeautifulSoup failed (%s); using regex fallback", type(exc).__name__)
        return _html_to_text_regex(html)
    
# --- public building blocks -------------------------------------------------
def parse_date(msg: PyEmailMessage) -> datetime | None:
    """Parse the Date header. Missing or malformed dates return None."""
    raw = _header(msg,"Date")
    
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw)
    except (TypeError,ValueError,IndexError):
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

def extract_body_text(msg: PyEmailMessage, max_chars: int = MAX_BODY_CHARS) -> str:
    """Best readable body: prefers text/plain, falls back to text/html."""
    try:
        part = msg.get_body(preferencelist=("plain","html"))
    except Exception as exec:
        log.warning("get_body failed (%s)",type(exec).__name__)
        part = None
    
    text = ""
    if part is not None:
        text = _part_text(part)
        if part.get_content_type() == "text/html":
            text = html_to_text(text)
    
    text = text.replace("\r\n","\n").replace("\r","\n").strip()
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + TRUNCATION_MARK
    return text

def extract_attachments(msg: PyEmailMessage) -> list[Attachments]:
    """Attachment metadata only (name, type, size). Never the file contents."""
    try:
        parts = list(msg.iter_attachments())
    except Exception as exc:
        log.warning("iter_attachments failed (%s)", type(exc).__name__)
        return []

    attachments: list[Attachments] = []
    for part in parts:
        try:
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                size = len(payload)
            else:  # e.g. an attached .eml (message/rfc822)
                size = len(part.as_bytes())
            attachments.append(
                Attachments(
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
    return " ".join(_header(msg, "Subject").split()) or NO_SUBJECT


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