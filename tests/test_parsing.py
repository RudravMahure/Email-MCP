"""Tests for email_mcp.utils.parsing.

Everything runs offline: sample emails are built as bytes inside this file,
so no mailbox, network or password is needed.

Run with:   uv run pytest -v
"""
import base64
import logging

import pytest
from email.message import EmailMessage as StdMessage

from email_mcp.models import EmailMessage, EmailSummary
from email_mcp.utils import parsing
from email_mcp.utils.parsing import (
    MAX_BODY_CHARS,
    NO_SUBJECT,
    TRUNCATION_MARK,
    UNKNOWN_SENDER,
    UNNAMED_ATTACHMENT,
    html_to_text,
    make_snippet,
    parse_addresses,
    parse_message,
    parse_summary,
)


# ---------------------------------------------------------------------------
# Helpers: build sample emails as raw bytes
# ---------------------------------------------------------------------------
def raw_email(headers: list[str], body: bytes = b"") -> bytes:
    """Join header lines and a body the way a mail server would (CRLF)."""
    head = b"\r\n".join(h.encode("ascii") for h in headers)
    return head + b"\r\n\r\n" + body


BASIC_HEADERS = [
    "From: Ravi Kumar <ravi@x.com>",
    "To: me@x.com",
    "Subject: Hello",
    "Message-ID: <abc@x.com>",
]


def html_email(html: str) -> bytes:
    return raw_email(
        ["From: a@x.com", "To: b@x.com", "Subject: Html", "MIME-Version: 1.0",
         "Content-Type: text/html; charset=utf-8"],
        html.encode("utf-8"),
    )


def email_with_attachment(filename: str | None = "report.pdf") -> bytes:
    msg = StdMessage()
    msg["From"] = "a@x.com"
    msg["To"] = "b@x.com"
    msg["Subject"] = "Report"
    msg.set_content("See attached")
    msg.add_attachment(
        b"%PDF-1.4 fake-content",
        maintype="application",
        subtype="pdf",
        **({"filename": filename} if filename else {}),
    )
    return msg.as_bytes()


# ---------------------------------------------------------------------------
# 1. Basics
# ---------------------------------------------------------------------------
def test_simple_plain_email():
    m = parse_message("101", "INBOX", raw_email(BASIC_HEADERS, b"Hi there\r\n"))
    assert isinstance(m, EmailMessage)
    assert m.uid == "101"
    assert m.folder == "INBOX"
    assert m.sender == "Ravi Kumar <ravi@x.com>"
    assert m.subject == "Hello"
    assert m.to == ["me@x.com"]
    assert m.message_id == "<abc@x.com>"
    assert m.body_text == "Hi there"
    assert m.attachments == []


def test_uid_is_always_a_string():
    m = parse_message(101, "INBOX", raw_email(BASIC_HEADERS, b"x"))
    assert m.uid == "101"
    assert isinstance(m.uid, str)


def test_folder_is_kept():
    s = parse_summary("5", "Sent", raw_email(BASIC_HEADERS, b"x"))
    assert s.folder == "Sent"


# ---------------------------------------------------------------------------
# 2. Header decoding (this is why policy.default matters)
# ---------------------------------------------------------------------------
def test_subject_base64_encoded_word_is_decoded():
    raw = raw_email(["From: a@x.com", "Subject: =?UTF-8?B?Q2Fmw6kgbWVudQ==?="], b"x")
    assert parse_message("1", "INBOX", raw).subject == "Café menu"


def test_subject_quoted_printable_encoded_word_is_decoded():
    raw = raw_email(["From: a@x.com", "Subject: =?UTF-8?Q?Caf=C3=A9_menu?="], b"x")
    assert parse_message("1", "INBOX", raw).subject == "Café menu"


def test_sender_display_name_encoded_word_is_decoded():
    raw = raw_email(["From: =?UTF-8?B?UmF2aSBLdW1hcg==?= <ravi@x.com>"], b"x")
    assert parse_message("1", "INBOX", raw).sender == "Ravi Kumar <ravi@x.com>"


def test_folded_multiline_subject_is_joined_into_one_line():
    raw = raw_email(["From: a@x.com", "Subject: A very long\r\n subject line"], b"x")
    assert parse_message("1", "INBOX", raw).subject == "A very long subject line"


def test_missing_subject_gets_placeholder():
    raw = raw_email(["From: a@x.com", "To: b@x.com"], b"x")
    assert parse_message("1", "INBOX", raw).subject == NO_SUBJECT


def test_missing_sender_gets_placeholder():
    raw = raw_email(["To: b@x.com", "Subject: Hi"], b"x")
    assert parse_message("1", "INBOX", raw).sender == UNKNOWN_SENDER


def test_sender_without_display_name_is_just_the_address():
    raw = raw_email(["From: ravi@x.com", "Subject: Hi"], b"x")
    assert parse_message("1", "INBOX", raw).sender == "ravi@x.com"


# ---------------------------------------------------------------------------
# 3. Dates
# ---------------------------------------------------------------------------
def test_valid_date_is_parsed_with_timezone():
    raw = raw_email(BASIC_HEADERS + ["Date: Tue, 15 Dec 2026 10:00:00 +0530"], b"x")
    d = parse_message("1", "INBOX", raw).date
    assert d is not None
    assert (d.year, d.month, d.day, d.hour) == (2026, 12, 15, 10)
    assert d.utcoffset().total_seconds() == 5.5 * 3600


def test_missing_date_is_none():
    assert parse_message("1", "INBOX", raw_email(BASIC_HEADERS, b"x")).date is None


@pytest.mark.parametrize("bad", ["not a date", "32 Foo 9999 99:99:99", ""])
def test_invalid_date_is_none_and_does_not_crash(bad):
    raw = raw_email(BASIC_HEADERS + [f"Date: {bad}"], b"x")
    assert parse_message("1", "INBOX", raw).date is None


# ---------------------------------------------------------------------------
# 4. Addresses
# ---------------------------------------------------------------------------
def test_parse_addresses_empty():
    assert parse_addresses("") == []


def test_parse_addresses_plain_and_named():
    assert parse_addresses("a@x.com, Bob <bob@x.com>") == ["a@x.com", "Bob <bob@x.com>"]


def test_parse_addresses_comma_inside_display_name():
    assert parse_addresses('"Doe, Jane" <jane@x.com>, b@y.com') == [
        '"Doe, Jane" <jane@x.com>',
        "b@y.com",
    ]


def test_parse_addresses_skips_entries_without_an_address():
    assert parse_addresses("undisclosed-recipients:;") == []


def test_to_and_cc_with_several_recipients():
    raw = raw_email(
        BASIC_HEADERS[:1]
        + ['To: a@x.com, "Doe, Jane" <jane@x.com>', "Cc: c@x.com, Dan <dan@x.com>"],
        b"x",
    )
    m = parse_message("1", "INBOX", raw)
    assert m.to == ["a@x.com", '"Doe, Jane" <jane@x.com>']
    assert m.cc == ["c@x.com", "Dan <dan@x.com>"]


def test_reply_to_present_and_absent():
    with_rt = raw_email(BASIC_HEADERS + ["Reply-To: Support <support@x.com>"], b"x")
    assert parse_message("1", "INBOX", with_rt).reply_to == "Support <support@x.com>"
    assert parse_message("1", "INBOX", raw_email(BASIC_HEADERS, b"x")).reply_to is None


# ---------------------------------------------------------------------------
# 5. Threading headers (needed by reply_to_email)
# ---------------------------------------------------------------------------
def test_threading_headers_are_extracted():
    raw = raw_email(
        BASIC_HEADERS
        + ["In-Reply-To: <p2@x.com>", "References: <p1@x.com> <p2@x.com>"],
        b"x",
    )
    m = parse_message("1", "INBOX", raw)
    assert m.message_id == "<abc@x.com>"
    assert m.in_reply_to == "<p2@x.com>"
    assert m.references == ["<p1@x.com>", "<p2@x.com>"]


def test_references_folded_over_two_lines():
    raw = raw_email(BASIC_HEADERS + ["References: <p1@x.com>\r\n <p2@x.com>"], b"x")
    assert parse_message("1", "INBOX", raw).references == ["<p1@x.com>", "<p2@x.com>"]


def test_missing_threading_headers_give_none_and_empty_list():
    raw = raw_email(["From: a@x.com", "Subject: Hi"], b"x")
    m = parse_message("1", "INBOX", raw)
    assert m.message_id is None
    assert m.in_reply_to is None
    assert m.references == []


# ---------------------------------------------------------------------------
# 6. Body extraction
# ---------------------------------------------------------------------------
def test_multipart_alternative_prefers_plain_text():
    raw = (
        b"From: a@x.com\r\nTo: b@x.com\r\nSubject: Alt\r\nMIME-Version: 1.0\r\n"
        b"Content-Type: multipart/alternative; boundary=XX\r\n\r\n"
        b"--XX\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nPLAIN VERSION\r\n"
        b"--XX\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p>HTML VERSION</p>\r\n"
        b"--XX--\r\n"
    )
    body = parse_message("1", "INBOX", raw).body_text
    assert "PLAIN VERSION" in body
    assert "HTML VERSION" not in body


def test_html_only_email_is_converted_to_text():
    m = parse_message("1", "INBOX", html_email("<p>Hello <b>World</b></p>"))
    assert m.body_text == "Hello World"
    assert "<" not in m.body_text


def test_html_only_email_drops_scripts_and_styles():
    html = "<style>p{color:red}</style><script>evil()</script><p>Safe text</p>"
    body = parse_message("1", "INBOX", html_email(html)).body_text
    assert body == "Safe text"


def test_quoted_printable_utf8_body_is_decoded():
    raw = raw_email(
        ["From: a@x.com", "Content-Type: text/plain; charset=utf-8",
         "Content-Transfer-Encoding: quoted-printable"],
        b"Caf=C3=A9 au lait",
    )
    assert parse_message("1", "INBOX", raw).body_text == "Café au lait"


def test_base64_utf8_body_is_decoded():
    payload = base64.b64encode("Hello wörld".encode("utf-8"))
    raw = raw_email(
        ["From: a@x.com", "Content-Type: text/plain; charset=utf-8",
         "Content-Transfer-Encoding: base64"],
        payload,
    )
    assert parse_message("1", "INBOX", raw).body_text == "Hello wörld"


def test_latin1_body_does_not_crash():
    raw = (
        b"From: a@x.com\r\nContent-Type: text/plain; charset=iso-8859-1\r\n"
        b"Content-Transfer-Encoding: 8bit\r\n\r\nCaf\xe9 au lait"
    )
    assert parse_message("1", "INBOX", raw).body_text == "Café au lait"


def test_unknown_charset_falls_back_instead_of_crashing():
    raw = (
        b"From: a@x.com\r\nContent-Type: text/plain; charset=x-made-up\r\n\r\n"
        b"Plain ascii still readable"
    )
    assert "Plain ascii still readable" in parse_message("1", "INBOX", raw).body_text


def test_windows_line_endings_are_normalised():
    body = parse_message("1", "INBOX", raw_email(BASIC_HEADERS, b"one\r\ntwo\r\n")).body_text
    assert body == "one\ntwo"
    assert "\r" not in body


def test_very_long_body_is_truncated_with_marker():
    raw = raw_email(BASIC_HEADERS, b"a" * (MAX_BODY_CHARS * 2))
    body = parse_message("1", "INBOX", raw).body_text
    assert body.endswith("[truncated]")
    assert len(body) <= MAX_BODY_CHARS + len(TRUNCATION_MARK)


def test_body_exactly_at_the_limit_is_not_truncated():
    raw = raw_email(BASIC_HEADERS, b"a" * MAX_BODY_CHARS)
    body = parse_message("1", "INBOX", raw).body_text
    assert "[truncated]" not in body
    assert len(body) == MAX_BODY_CHARS


def test_email_with_no_body_has_empty_text():
    assert parse_message("1", "INBOX", raw_email(BASIC_HEADERS, b"")).body_text == ""


# ---------------------------------------------------------------------------
# 7. Attachments (metadata only)
# ---------------------------------------------------------------------------
def test_attachment_metadata_is_returned_and_body_still_extracted():
    m = parse_message("1", "INBOX", email_with_attachment())
    assert m.body_text == "See attached"
    assert len(m.attachments) == 1
    att = m.attachments[0]
    assert att.filename == "report.pdf"
    assert att.content_type == "application/pdf"
    assert att.size_bytes == len(b"%PDF-1.4 fake-content")


def test_unnamed_attachment_gets_placeholder_name():
    m = parse_message("1", "INBOX", email_with_attachment(filename=None))
    assert m.attachments[0].filename == UNNAMED_ATTACHMENT


def test_attachment_contents_are_never_in_the_output():
    m = parse_message("1", "INBOX", email_with_attachment())
    assert "fake-content" not in m.model_dump_json()


def test_attached_email_is_listed_with_a_size():
    inner = StdMessage()
    inner["Subject"] = "Inner"
    inner.set_content("inner body")
    outer = StdMessage()
    outer["From"] = "a@x.com"
    outer["Subject"] = "Fwd"
    outer.set_content("see forwarded")
    outer.add_attachment(inner)

    m = parse_message("1", "INBOX", outer.as_bytes())
    assert len(m.attachments) == 1
    assert m.attachments[0].content_type == "message/rfc822"
    assert m.attachments[0].size_bytes > 0


# ---------------------------------------------------------------------------
# 8. is_read flag
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "flags, expected",
    [
        ([b"\\Seen"], True),
        (["\\Seen"], True),
        ([b"\\SEEN"], True),
        ((b"\\Flagged", b"\\Seen"), True),
        ([b"\\Flagged"], False),
        ([], False),
        (None, False),
    ],
)
def test_is_read_comes_from_the_seen_flag(flags, expected):
    raw = raw_email(BASIC_HEADERS, b"x")
    assert parse_summary("1", "INBOX", raw, flags).is_read is expected
    assert parse_message("1", "INBOX", raw, flags).is_read is expected


# ---------------------------------------------------------------------------
# 9. Summary vs full message
# ---------------------------------------------------------------------------
def test_summary_has_snippet_but_no_body_or_threading_fields():
    s = parse_summary("1", "INBOX", raw_email(BASIC_HEADERS, b"Short body"))
    assert isinstance(s, EmailSummary)
    assert not isinstance(s, EmailMessage)
    assert s.snippet == "Short body"
    assert not hasattr(s, "body_text")


def test_summary_snippet_is_one_clean_line_and_capped():
    body = (b"word  \r\n\r\n" * 200)
    s = parse_summary("1", "INBOX", raw_email(BASIC_HEADERS, body))
    assert "\n" not in s.snippet
    assert len(s.snippet) <= parsing.SNIPPET_CHARS + 3
    assert s.snippet.endswith("...")


def test_summary_of_html_email_has_plain_snippet():
    s = parse_summary("1", "INBOX", html_email("<p>Hello <b>World</b></p>"))
    assert s.snippet == "Hello World"


# ---------------------------------------------------------------------------
# 10. Garbage input never raises
# ---------------------------------------------------------------------------
GARBAGE = [b"", b"\r\n\r\n", b"\xff\xfe\x00 definitely not an email", None]


@pytest.mark.parametrize("raw", GARBAGE)
def test_garbage_input_gives_placeholder_not_an_exception(raw):
    m = parse_message("9", "INBOX", raw)
    s = parse_summary("9", "INBOX", raw)
    for result in (m, s):
        assert result.uid == "9"
        assert result.sender == UNKNOWN_SENDER
        assert result.subject == NO_SUBJECT


def test_internal_failure_returns_placeholder(monkeypatch):
    def boom(_raw):
        raise RuntimeError("boom")

    monkeypatch.setattr(parsing, "_load", boom)
    m = parse_message("7", "Sent", b"anything")
    assert (m.uid, m.folder, m.sender, m.subject) == ("7", "Sent", UNKNOWN_SENDER, NO_SUBJECT)
    s = parse_summary("7", "Sent", b"anything")
    assert (s.uid, s.folder, s.sender, s.subject) == ("7", "Sent", UNKNOWN_SENDER, NO_SUBJECT)


def test_warnings_never_contain_email_content(monkeypatch, caplog):
    def boom(*_args, **_kwargs):
        raise ValueError("SECRET BODY TEXT")

    monkeypatch.setattr(parsing, "extract_body_text", boom)
    with caplog.at_level(logging.WARNING):
        parse_message("1", "INBOX", raw_email(BASIC_HEADERS, b"x"))
    assert caplog.records  # something was logged...
    assert "SECRET BODY TEXT" not in caplog.text  # ...but only the error type


# ---------------------------------------------------------------------------
# 11. html_to_text
# ---------------------------------------------------------------------------
def test_html_empty_input():
    assert html_to_text("") == ""


def test_html_inline_tags_do_not_split_words():
    assert html_to_text("<p>Hel<b>lo</b> world!</p>") == "Hello world!"


def test_html_attribute_containing_greater_than_sign():
    assert html_to_text('<div title="a > b">Hi</div>') == "Hi"


def test_html_display_none_text_is_removed():
    assert html_to_text('<span style="display:none">SECRET</span>Visible') == "Visible"


def test_html_hidden_attribute_text_is_removed():
    assert html_to_text("<p hidden>SECRET</p><p>Visible</p>") == "Visible"


def test_html_zero_font_size_preheader_is_removed():
    out = html_to_text('<div style="font-size:0px;">PREHEADER</div><p>Body</p>')
    assert out == "Body"


def test_html_script_style_and_head_are_removed():
    html = (
        "<html><head><title>TITLE</title><style>p{}</style></head>"
        "<body><script>evil()</script>Body</body></html>"
    )
    assert html_to_text(html) == "Body"


def test_html_comments_and_outlook_conditionals_are_removed():
    html = "<!-- note --><!--[if mso]><p>OUTLOOK ONLY</p><![endif]--><p>Hi</p>"
    assert html_to_text(html) == "Hi"


def test_html_entities_are_decoded_once():
    assert html_to_text("<p>Tom &amp; Jerry &lt;3</p>") == "Tom & Jerry <3"
    assert html_to_text("<p>&amp;lt;</p>") == "&lt;"  # not decoded twice


def test_html_nbsp_becomes_normal_space():
    assert html_to_text("<p>a&nbsp;b</p>") == "a b"


def test_html_zero_width_padding_is_removed():
    assert html_to_text("<p>Hi\u200b\u200c\u00ad there</p>") == "Hi there"


def test_html_paragraphs_end_up_on_separate_lines():
    out = html_to_text("<p>One</p><p>Two</p>")
    assert [line for line in out.splitlines() if line] == ["One", "Two"]


def test_html_br_becomes_a_newline():
    assert html_to_text("Line1<br>Line2") == "Line1\nLine2"


def test_html_list_items_are_on_separate_lines():
    out = html_to_text("<ul><li>A</li><li>B</li></ul>")
    assert [line for line in out.splitlines() if line] == ["A", "B"]


def test_html_table_cells_are_not_glued_together():
    assert html_to_text("<table><tr><td>Name</td><td>Ravi</td></tr></table>") == "Name Ravi"


def test_html_blank_lines_are_limited_to_one():
    out = html_to_text("<p>A</p><br><br><br><br><p>B</p>")
    assert "\n\n\n" not in out


def test_html_huge_input_is_capped():
    out = html_to_text("<p>" + "a" * (parsing.MAX_HTML_CHARS * 2))
    assert len(out) <= parsing.MAX_HTML_CHARS


def test_html_falls_back_to_regex_when_beautifulsoup_fails(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("parser exploded")

    monkeypatch.setattr(parsing, "BeautifulSoup", boom)
    out = html_to_text("<p>Hello</p><script>evil()</script><p>World</p>")
    assert "Hello" in out and "World" in out
    assert "evil()" not in out


# ---------------------------------------------------------------------------
# 12. make_snippet
# ---------------------------------------------------------------------------
def test_snippet_collapses_whitespace_and_newlines():
    assert make_snippet("a   b\n\n c\t d") == "a b c d"


def test_snippet_short_text_is_unchanged():
    assert make_snippet("short") == "short"


def test_snippet_long_text_is_cut_with_ellipsis():
    out = make_snippet("x" * 500, limit=50)
    assert out == "x" * 50 + "..."


@pytest.mark.parametrize("empty", ["", None])
def test_snippet_empty_input(empty):
    assert make_snippet(empty) == ""