"""Entry point for the email MCP server"""
from email_mcp.utils.log_config import setup_logging, get_logger

# function call to set up the logging file
setup_logging()

log = get_logger(__name__) # get_logger setup

from mcp.server.mcpserver import MCPServer

try:
    log.info("MCP server is started sucessfully")
    mcp = MCPServer("email")
except Exception as e:
    log.exception("MCP server is not started")

# @mcp.tool() is a decorator. It registers the function below it as an MCP tool. 
# Without it, the function is just ordinary Python and the AI never sees it. 
@mcp.tool()
def ping() -> str:
    """Health check. Checks if the mcp server is working"""
    log.info("Ping tool called")
    return "The ping is correct and MCP is working"

# mcp.run(transport="stdio") starts the server. 
# With the stdio transport it reads requests from stdin, writes responses to stdout, 
# and keeps running until the client disconnects. This is the line where the program appears to "hang". 
# That's normal, because it's waiting for messages.
def main() -> None:
    log.info("Starting the email MCP server (stdio)")
    mcp.run(transport="stdio")

# Python sets __name__ to "__main__" only when the file is run directly (for example python -m email_mcp.server). 
# If another file imports server.py, this block is skipped, so importing it doesn't accidentally start the server.
if __name__ == "__main__":
    main()