"""Shared test setup.

Gives the app dummy settings BEFORE any test module imports email_mcp.settings,
so the tests never read or use your real .env credentials.
(load_dotenv() does not override variables that are already set.)
"""
import os

os.environ.update(
    {
        "IMAP_HOST": "imap.test.invalid",
        "IMAP_PORT": "993",
        "SMTP_HOST": "smtp.test.invalid",
        "SMTP_PORT": "587",
        "EMAIL_ID": "tester@test.invalid",
        "EMAIL_PASSWORD": "test-app-password-123",
    }
)
