from email_mcp.utils.log_config import get_logger

log = get_logger(__name__)

def demo():
    log.info("Starting demo")
    try:
        1 / 0  # deliberately cause an error
    except Exception:
        log.exception("Something went wrong")

demo()