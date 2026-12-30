"""Tests for email_mcp.services.imap_client.

No network: IMAPClient is replaced by a fake that returns the same data shapes
as the real library (dict keyed by uid, values keyed by BYTES).

Run with:   uv run pytest tests/test_imap_client.py -v
"""
import imaplib
import logging
import socket
import ssl
from datetime import date

import pytest
from imapclient.exceptions import IMAPClientError, LoginError

from email_mcp.models import EmailMessage, EmailSummary
from email_mcp.services import imap_client
from email_mcp.services.imap_client import (
    MAX_LIMIT,
    MailError,
    build_search_criteria,
    get_message,
    list_folders,
    list_messages,
    search_messages,
)
from email_mcp.settings import settings


# ---------------------------------------------------------------------------
# A fake IMAPClient
# ---------------------------------------------------------------------------
def make_raw(subject="Hello", body="Hi there", sender="Ravi <ravi@x.com>"):
    return (
        f"From: {sender}\r\nTo: me@x.com\r\nSubject: {subject}\r\n"
        f"Message-ID: <m@x.com>\r\n\r\n{body}\r\n"
    ).encode()


class FakeIMAPClient:
    """Configured per test through class attributes (see the `fake` fixture)."""

    instances: list = []
    uids: list = []          # what search() returns (ascending, like a real server)
    messages: dict = {}      # uid -> raw bytes
    flags: dict = {}         # uid -> tuple of flags
    folders: list = []       # what list_folders() returns
    errors: dict = {}        # "connect" | "login" | "select" | "search" | "fetch" -> exception

    def __init__(self, host, port=None, use_uid=True, ssl=True, stream=False,
                 ssl_context=None, timeout=None):
        if self.errors.get("connect"):
            raise self.errors["connect"]
        self.host, self.port, self.ssl, self.timeout = host, port, ssl, timeout
        self.login_args = None
        self.select_calls, self.search_calls, self.fetch_calls = [], [], []
        self.logout_calls = 0
        self.shutdown_calls = 0
        type(self).instances.append(self)

    def login(self, username, password):
        self.login_args = (username, password)
        if self.errors.get("login"):
            raise self.errors["login"]

    def select_folder(self, folder, readonly=False):
        self.select_calls.append((folder, readonly))
        if self.errors.get("select"):
            raise self.errors["select"]

    def search(self, criteria="ALL", charset=None):
        self.search_calls.append((criteria, charset))
        if self.errors.get("search"):
            raise self.errors["search"]
        return list(self.uids)

    def fetch(self, messages, data):
        self.fetch_calls.append((list(messages), list(data)))
        if self.errors.get("fetch"):
            raise self.errors["fetch"]
        return {
            uid: {b"BODY[]": self.messages[uid], b"FLAGS": self.flags.get(uid, ())}
            for uid in messages
            if uid in self.messages
        }

    def list_folders(self):
        return list(self.folders)

    def logout(self):
        self.logout_calls += 1

    def shutdown(self):
        self.shutdown_calls += 1


@pytest.fixture
def fake(monkeypatch):
    """A fresh fake per test, so no state leaks between tests."""

    class Fake(FakeIMAPClient):
        instances = []
        uids = []
        messages = {}
        flags = {}
        folders = []
        errors = {}

        @classmethod
        def last(cls):
            return cls.instances[-1]

    monkeypatch.setattr(imap_client, "IMAPClient", Fake)
    return Fake


def stock(fake, count, **kwargs):
    """Put `count` emails (uids 1..count) on the fake server."""
    fake.uids = list(range(1, count + 1))
    fake.messages = {uid: make_raw(subject=f"Subject {uid}", **kwargs) for uid in fake.uids}


# ---------------------------------------------------------------------------
# 1. Connection behaviour
# ---------------------------------------------------------------------------
def test_connects_with_ssl_timeout_and_settings(fake):
    stock(fake, 1)
    list_messages("INBOX", 1)
    c = fake.last()
    assert c.host == settings.imap_host
    assert c.port == settings.imap_port
    assert c.ssl is True
    assert c.timeout == imap_client.CONNECT_TIMEOUT
    assert c.login_args == (settings.email_id, settings.email_password)


def test_folder_is_opened_read_only(fake):
    stock(fake, 1)
    list_messages("INBOX", 1)
    assert fake.last().select_calls == [("INBOX", True)]


def test_messages_are_fetched_with_peek_so_they_stay_unread(fake):
    stock(fake, 1)
    list_messages("INBOX", 1)
    _uids, items = fake.last().fetch_calls[0]
    assert "BODY.PEEK[]" in items
    assert "RFC822" not in items  # RFC822 would mark the email as read


def test_connection_is_closed_after_success(fake):
    stock(fake, 1)
    list_messages("INBOX", 1)
    assert fake.last().logout_calls == 1


def test_connection_is_closed_even_if_fetch_blows_up(fake):
    stock(fake, 3)
    fake.errors = {"fetch": RuntimeError("boom")}
    with pytest.raises(RuntimeError):
        list_messages("INBOX", 3)
    assert fake.last().logout_calls == 1


# ---------------------------------------------------------------------------
# 2. list_messages
# ---------------------------------------------------------------------------
def test_newest_messages_come_first_and_limit_is_respected(fake):
    stock(fake, 20)
    result = list_messages("INBOX", 5)
    assert [m.uid for m in result] == ["20", "19", "18", "17", "16"]
    assert all(isinstance(m, EmailSummary) and not isinstance(m, EmailMessage) for m in result)


def test_summaries_are_parsed(fake):
    stock(fake, 1)
    fake.flags = {1: (b"\\Seen",)}
    m = list_messages("INBOX", 1)[0]
    assert m.folder == "INBOX"
    assert m.subject == "Subject 1"
    assert m.sender == "Ravi <ravi@x.com>"
    assert m.snippet == "Hi there"
    assert m.is_read is True


def test_unread_only_searches_unseen(fake):
    stock(fake, 2)
    list_messages("INBOX", 5, unread_only=True)
    assert fake.last().search_calls == [(["UNSEEN"], None)]


def test_default_search_is_all(fake):
    stock(fake, 2)
    list_messages("INBOX", 5)
    assert fake.last().search_calls == [(["ALL"], None)]


def test_limit_is_capped(fake):
    stock(fake, 100)
    assert len(list_messages("INBOX", 1000)) == MAX_LIMIT


def test_limit_below_one_becomes_one(fake):
    stock(fake, 5)
    assert len(list_messages("INBOX", 0)) == 1
    assert len(list_messages("INBOX", -7)) == 1


def test_limit_must_be_a_number(fake):
    with pytest.raises(MailError):
        list_messages("INBOX", "abc")  # type: ignore[arg-type]  # wrong type on purpose


def test_empty_mailbox_returns_empty_list_without_fetching(fake):
    fake.uids = []
    assert list_messages("INBOX", 5) == []
    assert fake.last().fetch_calls == []


def test_uid_missing_from_server_reply_is_skipped(fake):
    fake.uids = [1, 2, 3]
    fake.messages = {1: make_raw(), 3: make_raw()}  # uid 2 vanished
    assert [m.uid for m in list_messages("INBOX", 5)] == ["3", "1"]


def test_one_corrupt_email_does_not_break_the_listing(fake):
    fake.uids = [1, 2]
    fake.messages = {1: make_raw(), 2: b"\xff\xfe\x00 garbage"}
    result = list_messages("INBOX", 5)
    assert [m.uid for m in result] == ["2", "1"]
    assert result[0].subject == "(no subject)"


# ---------------------------------------------------------------------------
# 3. get_message
# ---------------------------------------------------------------------------
def test_get_message_returns_full_email(fake):
    fake.messages = {7: make_raw(body="Full body text")}
    fake.flags = {7: (b"\\Seen",)}
    m = get_message("INBOX", 7)
    assert isinstance(m, EmailMessage)
    assert (m.uid, m.folder) == ("7", "INBOX")
    assert m.body_text == "Full body text"
    assert m.message_id == "<m@x.com>"
    assert m.is_read is True
    assert fake.last().fetch_calls[0][0] == [7]


def test_get_message_accepts_uid_as_string_with_spaces(fake):
    fake.messages = {7: make_raw()}
    assert get_message("INBOX", " 7 ").uid == "7"


def test_get_message_unknown_uid_raises(fake):
    fake.messages = {}
    with pytest.raises(MailError, match="No email with uid 99"):
        get_message("INBOX", 99)
    assert fake.last().logout_calls == 1


@pytest.mark.parametrize("bad", ["abc", "-5", "0", "", "1; DELETE", None])
def test_get_message_rejects_bad_uids_before_connecting(fake, bad):
    with pytest.raises(MailError):
        get_message("INBOX", bad)
    assert fake.instances == []  # never even connected


# ---------------------------------------------------------------------------
# 4. Search
# ---------------------------------------------------------------------------
D1, D2 = date(2026, 12, 1), date(2026, 12, 20)


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({}, ["ALL"]),
        ({"unread_only": True}, ["UNSEEN"]),
        ({"from_addr": "ravi"}, ["FROM", "ravi"]),
        ({"subject": "invoice"}, ["SUBJECT", "invoice"]),
        ({"text": "refund"}, ["TEXT", "refund"]),
        ({"since": D1}, ["SINCE", D1]),
        ({"from_addr": "   "}, ["ALL"]),  # blank filters are ignored
        (
            {"unread_only": True, "from_addr": "a", "subject": "b", "text": "c",
             "since": D1, "before": D2},
            ["UNSEEN", "FROM", "a", "SUBJECT", "b", "TEXT", "c", "SINCE", D1, "BEFORE", D2],
        ),
    ],
)
def test_build_search_criteria(kwargs, expected):
    assert build_search_criteria(**kwargs) == expected


def test_search_text_stays_one_criteria_item_even_if_it_looks_like_a_command():
    nasty = 'x" OR ALL ('
    assert build_search_criteria(from_addr=nasty) == ["FROM", nasty]


def test_overlong_search_text_is_rejected():
    with pytest.raises(MailError, match="too long"):
        build_search_criteria(text="a" * 500)


def test_since_must_be_a_date_not_a_string():
    with pytest.raises(MailError):
        build_search_criteria(since="2026-12-01")  # type: ignore[arg-type]  # wrong type on purpose


def test_search_messages_uses_filters_and_returns_newest_first(fake):
    stock(fake, 5)
    result = search_messages("INBOX", from_addr="ravi", unread_only=True, limit=2)
    assert fake.last().search_calls == [(["UNSEEN", "FROM", "ravi"], None)]
    assert [m.uid for m in result] == ["5", "4"]


def test_ascii_search_uses_no_charset_and_non_ascii_uses_utf8(fake):
    stock(fake, 1)
    search_messages("INBOX", from_addr="ravi")
    search_messages("INBOX", from_addr="रवि")
    assert fake.instances[0].search_calls[0][1] is None
    assert fake.instances[1].search_calls[0][1] == "UTF-8"


def test_search_with_no_matches_returns_empty_list(fake):
    fake.uids = []
    assert search_messages("INBOX", subject="nothing") == []


# ---------------------------------------------------------------------------
# 5. Folders
# ---------------------------------------------------------------------------
def test_list_folders_hides_noselect_and_sorts(fake):
    fake.folders = [
        ((b"\\HasChildren", b"\\Noselect"), b"/", "[Gmail]"),
        ((b"\\HasNoChildren", b"\\Sent"), b"/", "[Gmail]/Sent Mail"),
        ((b"\\HasNoChildren",), b"/", "INBOX"),
    ]
    assert list_folders() == ["INBOX", "[Gmail]/Sent Mail"]
    assert fake.last().logout_calls == 1


@pytest.mark.parametrize("bad", ["", "   ", "IN\nBOX", "x" * 500])
def test_bad_folder_names_are_rejected_before_connecting(fake, bad):
    with pytest.raises(MailError):
        list_messages(bad)
    assert fake.instances == []


def test_missing_folder_gives_a_helpful_error(fake):
    fake.errors = {"select": IMAPClientError("select failed: [NONEXISTENT] Unknown Mailbox")}
    with pytest.raises(MailError, match="list_folders"):
        list_messages("Nope")
    assert fake.last().logout_calls == 1


# ---------------------------------------------------------------------------
# 6. Errors become safe MailErrors
# ---------------------------------------------------------------------------
def test_login_failure_is_friendly_hides_password_and_closes_connection(fake):
    fake.errors = {"login": LoginError("[AUTHENTICATIONFAILED] Invalid credentials")}
    with pytest.raises(MailError) as exc:
        list_messages("INBOX")
    assert "App Password" in str(exc.value)
    assert settings.email_password not in str(exc.value)
    assert fake.last().logout_calls == 1  # half-open connection was closed


@pytest.mark.parametrize(
    "error, expected",
    [
        (TimeoutError("timed out"), "did not respond"),
        (socket.gaierror("Name or service not known"), "Could not reach"),
        (ConnectionRefusedError("refused"), "Could not reach"),
        (ssl.SSLError("handshake failed"), "secure connection"),
    ],
)
def test_network_errors_during_connect(fake, error, expected):
    fake.errors = {"connect": error}
    with pytest.raises(MailError, match=expected):
        list_messages("INBOX")


def test_dropped_connection_during_fetch(fake):
    stock(fake, 2)
    fake.errors = {"fetch": imaplib.IMAP4.abort("socket error: EOF")}
    with pytest.raises(MailError, match="lost"):
        list_messages("INBOX")
    assert fake.last().logout_calls == 1


def test_other_server_errors(fake):
    stock(fake, 1)
    fake.errors = {"search": imaplib.IMAP4.error("SEARCH failed")}
    with pytest.raises(MailError, match="server reported an error"):
        list_messages("INBOX")


# ---------------------------------------------------------------------------
# 7. Logging never contains email content
# ---------------------------------------------------------------------------
def test_logs_never_contain_email_content_or_password(fake, caplog):
    fake.uids = [1]
    fake.messages = {1: make_raw(subject="TOP-SECRET-SUBJECT", body="TOP-SECRET-BODY")}
    with caplog.at_level(logging.DEBUG):
        list_messages("INBOX", 1)
        get_message("INBOX", 1)
        search_messages("INBOX", text="TOP-SECRET-SEARCH")
    assert caplog.records
    assert "TOP-SECRET-SUBJECT" not in caplog.text
    assert "TOP-SECRET-BODY" not in caplog.text
    assert "TOP-SECRET-SEARCH" not in caplog.text  # filter NAMES are logged, not values
    assert settings.email_password not in caplog.text
