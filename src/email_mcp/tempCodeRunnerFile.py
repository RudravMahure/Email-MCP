import os
from dataclasses import dataclass
from dotenv import load_dotenv

# load all the enviornment variable
load_dotenv()

def requrie(name: str) -> str:
    """Retrieve the values of hosting"""
    
    # Get value from the environmental variables
    value = os.getenv(name)
       
    if value:
        return value
    else:
        raise RuntimeError(f"Environment variable does not have value."+"\n"+"Environment variable name:{name}")

@dataclass(forzen=False)
class Settings:
    imap_host : str
    imap_port : int
    smtp_host : str
    smtp_port : int
    email_id  : str
    email_password : str

Settings = Settings(
    imap_host = requrie("IMAP_HOST"),
    imap_port = int(os.getenv("IMAP_PORT","993")),
    smtp_host = requrie("SMTP_HOST"),
    smtp_port = int(os.getenv("SMTP_PORT"),"587"),
    email_id = requrie("EMAIL_ID"),
    email_address = requrie("EMAIL_ADDRESS")
)

print(Settings())