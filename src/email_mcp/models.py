# import all the required libraries
from datetime import datetime
from pydantic import BaseModel, Field

# to get the basic information about the attachment
class Attachements(BaseModel):
    """Attachment info only. We never return the file content"""
    filename : str
    content_type : str
    size_bytes : int

#  to get metadata/summary for all the asked emails
class EmailSummary(BaseModel):
    """One line of the indox: enough to decide weather it's open or not"""
    uid : int                               # IMAP id, used to fetch this email
    
    folder : str = "INBOX"   
    
    sender_mail : str = Field(
        description="Mail id of sender"
    )
    mail_receive_date : datetime | None = None
    
    subject : str = Field(
        description="Subject of the mail"
    )
    
    is_read : bool = False
    
    snippet : str = Field(
        description="First 150 characters of the mail"
    )

# to get detail information about a particular emails
class EmailMessage(BaseModel):
    to : list[str] = Field(
        default_factory=list,
        description="Emails of all the people who received this mail"
    )
    cc : list[str] = Field(
        default_factory=list,
        description="Email of all the people who are in cc"
    )
    reply_to : str | None = None
    message_id : int    | None = None                # the Message-ID header (for replies)
    in_reply_to : str | None = None
    references : list[str] = Field(
        default_factory=list
    )
    sender_mail : str = Field(
        description = "Mail id of sender"
    )
    subject : str = Field(
        descripiton = "Subject of the mail"
    )
    body : str = Field(
        description="Body of the mail"
    )
    attachements : list[Attachements] = Field(
        default_factory=list
    )
    
    