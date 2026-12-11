from pathlib import Path
#this path takes to the parent folder (no. of .parent means number of upper folder hop)
PROJECT_ROOT = Path(__file__).resolve().parent.parent

JSON_FOLDER = PROJECT_ROOT / "json"

CHECK_HOSTING_JSON = JSON_FOLDER / "check_hosting"

ERROR_JSON = JSON_FOLDER / "error"