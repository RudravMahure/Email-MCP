"""Tests for email_mcp.tools.read and the way server.py registers it.

No network and no mailbox: imap_client's functions are replaced by recorders, so
these tests check only the TOOL layer:
  - arguments reach imap_client unchanged,
  - errors become short, safe ToolErrors,
  - the AI-facing text (names, descriptions, read-only hint) is what we intend.
(imap_client itself is covered by tests/test_imap_client.py.)

Run with:   uv run pytest tests/test_read_tools.py -v
"""
import asyncio
import logging
from datetime import date

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult

from email_mcp.models import EmailMessage, EmailSummary
from email_mcp.services import imap_client
from email_mcp.services.imap_client import MailError
from email_mcp.tools import read

READ_TOOLS = ["list_emails", "get_email", "search_emails", "list_folders"]


def summary(uid="3", subject="Hello"):
    return EmailSummary(uid=uid, sender="Ravi <ravi@x.com>", subject=subject)


@pytest.fixture
def calls(monkeypatch):
    """Replace imap_client's four public functions with recorders."""
    log: dict[str, list] = {"list": [], "get": [], "search": [], "folders": []}

    def fake_list(folder, limit, unread_only):
        log["list"].append((folder, limit, unread_only))
        return [summary("3"), summary("2")]

    def fake_get(folder, uid):
        log["get"].append((folder, uid))
        return EmailMessage(uid=str(uid), sender="Ravi <ravi@x.com>", subject="Hello", body_text="Hi")

    def fake_search(folder, **kwargs):
        log["search"].append((folder, kwargs))
        return [summary("5")]

    def fake_folders():
        log["folders"].append(True)
        return ["INBOX", "[Gmail]/Sent Mail"]

    monkeypatch.setattr(imap_client, "list_messages", fake_list)
    monkeypatch.setattr(imap_client, "get_message", fake_get)
    monkeypatch.setattr(imap_client, "search_messages", fake_search)
    monkeypatch.setattr(imap_client, "list_folders", fake_folders)
    return log


def server() -> MCPServer:
    """The real server object (imported lazily: importing it sets up logging)."""
    from email_mcp.server import mcp

    return mcp


# ---------------------------------------------------------------------------
# 1. Arguments are passed through
# ---------------------------------------------------------------------------
def test_list_emails_defaults(calls):
    result = read.list_emails()
    assert calls["list"] == [("INBOX", imap_client.DEFAULT_LIMIT, False)]
    assert [m.uid for m in result] == ["3", "2"]


def test_list_emails_passes_arguments(calls):
    read.list_emails(folder="[Gmail]/Sent Mail", limit=5, unread_only=True)
    assert calls["list"] == [("[Gmail]/Sent Mail", 5, True)]


def test_get_email_passes_uid_and_folder(calls):
    result = read.get_email("42", folder="[Gmail]/Sent Mail")
    assert calls["get"] == [("[Gmail]/Sent Mail", "42")]
    assert result.uid == "42"
    assert result.body_text == "Hi"


def test_get_email_default_folder_is_inbox(calls):
    read.get_email("7")
    assert calls["get"] == [("INBOX", "7")]


def test_search_emails_passes_every_filter(calls):
    read.search_emails(
        folder="INBOX",
        from_addr="ravi",
        subject="invoice",
        text="payment",
        since=date(2026, 12, 1),
        before=date(2026, 12, 31),
        unread_only=True,
        limit=3,
    )
    folder, kwargs = calls["search"][0]
    assert folder == "INBOX"
    assert kwargs == {
        "from_addr": "ravi",
        "subject": "invoice",
        "text": "payment",
        "since": date(2026, 12, 1),
        "before": date(2026, 12, 31),
        "unread_only": True,
        "limit": 3,
    }


def test_search_emails_defaults_have_no_filters(calls):
    read.search_emails()
    _folder, kwargs = calls["search"][0]
    assert kwargs["from_addr"] is None
    assert kwargs["subject"] is None
    assert kwargs["text"] is None
    assert kwargs["since"] is None
    assert kwargs["before"] is None
    assert kwargs["unread_only"] is False


def test_list_folders(calls):
    assert read.list_folders() == ["INBOX", "[Gmail]/Sent Mail"]


# ---------------------------------------------------------------------------
# 2. Errors become short, safe ToolErrors
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "call",
    [
        lambda: read.list_emails(),
        lambda: read.get_email("1"),
        lambda: read.search_emails(subject="x"),
        lambda: read.list_folders(),
    ],
    ids=READ_TOOLS,
)
def test_mail_error_becomes_tool_error_with_same_message(monkeypatch, call):
    def boom(*_a, **_k):
        raise MailError("IMAP login failed. Check EMAIL_ID and EMAIL_PASSWORD in .env.")

    for name in ("list_messages", "get_message", "search_messages", "list_folders"):
        monkeypatch.setattr(imap_client, name, boom)
    with pytest.raises(ToolError, match="IMAP login failed"):
        call()


def test_unexpected_error_is_hidden_from_the_ai_but_logged(monkeypatch, caplog):
    def boom(*_a, **_k):
        raise RuntimeError("internal detail: /srv/app/secret.py line 12")

    monkeypatch.setattr(imap_client, "list_messages", boom)
    with caplog.at_level(logging.ERROR):
        with pytest.raises(ToolError) as info:
            read.list_emails()

    shown_to_ai = str(info.value)
    assert "internal detail" not in shown_to_ai
    assert "secret.py" not in shown_to_ai
    assert "server log" in shown_to_ai
    # ... but the full traceback is in the log for the developer.
    logged = " ".join(f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records)
    assert "Unexpected error in a read tool" in logged


def test_tool_error_keeps_the_original_exception_as_cause(monkeypatch):
    def boom(*_a, **_k):
        raise MailError("No email with uid 9 in folder 'INBOX'.")

    monkeypatch.setattr(imap_client, "get_message", boom)
    with pytest.raises(ToolError) as info:
        read.get_email("9")
    assert isinstance(info.value.__cause__, MailError)


# ---------------------------------------------------------------------------
# 3. Registration: what the AI is told
# ---------------------------------------------------------------------------
def test_register_adds_the_read_tools_in_order():
    fresh = MCPServer("test")
    read.register(fresh)
    names = [t.name for t in asyncio.run(fresh.list_tools())]
    assert names == READ_TOOLS


def test_server_exposes_ping_and_all_read_tools():
    names = [t.name for t in asyncio.run(server().list_tools())]
    assert names[0] == "ping"
    assert names[1:] == READ_TOOLS


def test_every_read_tool_is_marked_read_only():
    tools = {t.name: t for t in asyncio.run(server().list_tools())}
    for name in READ_TOOLS:
        annotations = tools[name].annotations
        assert annotations is not None, name
        assert annotations.read_only_hint is True, name


def test_every_read_tool_and_parameter_has_a_description():
    tools = {t.name: t for t in asyncio.run(server().list_tools())}
    for name in READ_TOOLS:
        tool = tools[name]
        assert tool.description and len(tool.description) > 20, name
        for param, schema in tool.input_schema.get("properties", {}).items():
            assert schema.get("description"), f"{name}.{param} has no description"


def test_get_email_warns_that_email_text_is_untrusted():
    tools = {t.name: t for t in asyncio.run(server().list_tools())}
    assert "untrusted" in (tools["get_email"].description or "").lower()


def test_get_email_requires_uid_and_search_requires_nothing():
    tools = {t.name: t for t in asyncio.run(server().list_tools())}
    assert tools["get_email"].input_schema["required"] == ["uid"]
    assert not tools["search_emails"].input_schema.get("required")
    assert not tools["list_emails"].input_schema.get("required")


def test_server_instructions_mention_untrusted_content():
    instructions = server().instructions or ""
    assert "untrusted" in instructions.lower()


# ---------------------------------------------------------------------------
# 4. Calls through the MCP SDK (argument validation + result shape)
# ---------------------------------------------------------------------------
def call_tool(name: str, arguments: dict) -> CallToolResult:
    """Call a tool the way an MCP client would (the SDK validates the arguments)."""
    result = asyncio.run(server().call_tool(name, arguments))
    assert isinstance(result, CallToolResult)
    return result


def test_sdk_call_list_emails_returns_structured_summaries(calls):
    result = call_tool("list_emails", {"limit": 2})
    assert result.is_error is False
    assert result.structured_content is not None
    uids = [item["uid"] for item in result.structured_content["result"]]
    assert uids == ["3", "2"]
    assert calls["list"] == [("INBOX", 2, False)]


def test_sdk_call_get_email_accepts_uid_as_string_or_number(calls):
    for value in ("2", 2):
        result = call_tool("get_email", {"uid": value})
        assert result.structured_content is not None
        assert result.structured_content["uid"] == "2"
    assert calls["get"] == [("INBOX", "2"), ("INBOX", 2)]


def test_sdk_call_search_parses_iso_dates(calls):
    asyncio.run(server().call_tool("search_emails", {"since": "2026-12-01", "before": "2026-12-31"}))
    _folder, kwargs = calls["search"][0]
    assert kwargs["since"] == date(2026, 12, 1)
    assert kwargs["before"] == date(2026, 12, 31)


def test_sdk_rejects_a_bad_date_before_touching_the_mailbox(calls):
    with pytest.raises(ToolError):
        asyncio.run(server().call_tool("search_emails", {"since": "yesterday-ish"}))
    assert calls["search"] == []


def test_sdk_rejects_unknown_arguments_and_missing_uid(calls):
    with pytest.raises(ToolError):
        asyncio.run(server().call_tool("get_email", {}))
    assert calls["get"] == []


def test_sdk_call_surfaces_mail_error_text(monkeypatch):
    def boom(*_a, **_k):
        raise MailError("No email with uid 99 in folder 'INBOX'.")

    monkeypatch.setattr(imap_client, "get_message", boom)
    with pytest.raises(ToolError, match="No email with uid 99"):
        asyncio.run(server().call_tool("get_email", {"uid": "99"}))


def test_tools_run_off_the_main_thread(monkeypatch):
    """Blocking IMAP work must not run on the event-loop thread."""
    import threading

    seen = {}

    def spy(folder, limit, unread_only):
        seen["thread"] = threading.current_thread()
        return []

    monkeypatch.setattr(imap_client, "list_messages", spy)
    asyncio.run(server().call_tool("list_emails", {}))
    assert seen["thread"] is not threading.main_thread()
