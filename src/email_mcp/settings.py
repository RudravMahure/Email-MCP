import os
from dataclasses import dataclass
from dotenv import load_dotenv
from email_mcp.config import ERROR_JSON
import json

# load all the enviornment variable
load_dotenv()

def requrie(name: str) -> str:
    """Retrieve the values of hosting"""
    
    # Get value from the environmental variables
    value = os.getenv(name)
       
    if value:
        return value
    else:
        raise RuntimeError(f"Environment variable does not have value."+"\n"+f"Environment variable name:{name}")

@dataclass(frozen=True)
class Settings:
    imap_host : str
    imap_port : int
    smtp_host : str
    smtp_port : int
    email_id  : str
    email_password : str
try:
    settings = Settings(
        imap_host = requrie("IMAP_HOST"),
        imap_port = int(os.getenv("IMAP_PORT","993")),
        smtp_host = requrie("SMTP_HOST"),
        smtp_port = int(os.getenv("SMTP_PORT","587")),
        email_id = requrie("EMAIL_ID"),
        email_password = requrie("EMAIL_PASSWORD")
    )
    
except Exception as e:
    
    with open(ERROR_JSON,"r") as file:
        error_id = len(file) + 1
        
    error_json = {
        "error_id" : error_id,
        "error_message" : e
    }
    
    with open(ERROR_JSON,"a") as file:
        json.dump(error_json,file,indent=4)



