"""MCP server of WebSDR: lets an AI assistant tune, listen and check what a device really transmits.  See docs/mcp.md.

``protocol.py`` JSON-RPC part, the same for both transports; ``http.py`` the ``/mcp`` endpoint of the running server;
``stdio.py`` the ``websdr mcp`` command, which forwards the calls to that endpoint; ``schemas.py`` what each tool takes;
``tools.py`` what each tool does; ``session.py`` how a tool keeps an application listening between calls.
"""
