"""Data shapes for emails. Built by parsing.py, returned by imap_client.py,
exposed by the tools. Field descriptions are sent to the AI client."""
from datetime import datetime

from pydantic import BaseModel, Field


class Attachments(BaseModel):
    """Attachment info only. We never return the file contents."""

    filename: str = Field(
        description="File name, or '(unnamed)' if the sender gave none"
        )
    
    content_type: str = Field(
        description="MIME type, for example application/pdf"
        )
    
    size_bytes: int = Field(
        description="File size in bytes"
        )


class EmailSummary(BaseModel):
    """One line of the inbox: enough to decide whether to open it."""

    uid: str = Field(
        description="IMAP id. Pass it to get_email together with folder"
        )
    
    folder: str = Field(
        default="INBOX", 
        description="Mailbox folder the email is in"
        )
    
    sender: str = Field(
        description="Sender as 'Name <address>'"
        )
    
    subject: str = Field(
        description="Subject line, decoded"
        )
    
    date: datetime | None = Field(
        default=None, 
        description="When the email was sent, if known"
        )
    
    is_read: bool = Field(
        default=False, 
        description="True if the email has been read"
        )
    
    snippet: str = Field(
        default="", 
        description="Short preview of the body"
        )


class EmailMessage(EmailSummary):
    """A full email. Inherits every field of EmailSummary and adds more."""

    to: list[str] = Field(
        default_factory=list, 
        description="Recipients"
        )
    
    cc: list[str] = Field(
        default_factory=list, 
        description="Carbon-copy recipients"
        )
    
    reply_to: str | None = Field(
        default=None, 
        description="Address replies should go to, if set"
        )
    
    message_id: str | None = Field(
        default=None, 
        description="Message-ID header, used to thread replies"
        )
    
    in_reply_to: str | None = Field(
        default=None, 
        description="Message-ID this email replies to"
        )
    
    references: list[str] = Field(
        default_factory=list, 
        description="Message-IDs earlier in the thread"
        )
    
    body_text: str = Field(
        default="", 
        description="Readable body text, truncated if very long"
        )
    
    attachments: list[Attachments] = Field(
        default_factory=list, 
        description="Attachment metadata only"
        )