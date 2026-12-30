"""Manual check of services/imap_client.py against your REAL mailbox.

Read-only: it never changes, moves or deletes anything.
Run from the project root:   uv run python try_imap.py
Delete this file when you are done (it prints sender names and subjects).
"""
from email_mcp.services.imap_client import (
    MailError,
    get_message,
    list_folders,
    list_messages,
)


def describe(m) -> str:
    when = m.date.strftime("%Y-%m-%d %H:%M") if m.date else "no date"
    state = "read  " if m.is_read else "UNREAD"
    return f"  uid={m.uid:<7} {state} {when} | {m.sender[:35]:<35} | {m.subject[:50]}"


def main() -> None:
    print("1) Folders (login works if you see this list)")
    for name in list_folders():
        print("  ", name)

    print("\n2) Latest 5 emails in INBOX")
    latest = list_messages("INBOX", 5)
    for m in latest:
        print(describe(m))
    if not latest:
        print("  (INBOX is empty, nothing more to check)")
        return

    print("\n3) Newest email in full (first 300 characters of the body)")
    full = get_message("INBOX", latest[0].uid)
    print("  from:       ", full.sender)
    print("  to:         ", full.to)
    print("  message_id: ", full.message_id)
    print("  attachments:", [a.filename for a in full.attachments])
    print("  body:       ", full.body_text[:300].replace("\n", "\n              "))

    print("\n4) Does reading leave an UNREAD email unread?")
    unread = list_messages("INBOX", 1, unread_only=True)
    if not unread:
        print("  SKIPPED: you have no unread emails. Mark one as unread in Gmail and rerun.")
        return
    target = unread[0].uid
    get_message("INBOX", target)  # read it through the server
    still_unread = [m.uid for m in list_messages("INBOX", 50, unread_only=True)]
    if target in still_unread:
        print(f"  PASS: uid {target} is still unread after being read through the server.")
    else:
        print(f"  FAIL: uid {target} became READ. Reading must use BODY.PEEK[] and a read-only folder.")


if __name__ == "__main__":
    try:
        main()
    except MailError as exc:
        print("\nERROR:", exc)
        raise SystemExit(1)
