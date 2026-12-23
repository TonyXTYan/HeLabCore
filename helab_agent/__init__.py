"""HeLab's agent server: a plugin that lets an AI agent on this computer list the runs a person has allowed, check
them, run HeLab's analyses and scripts of its own, and read the numbers.

``helab agent serve`` is started by the AI client and speaks the Model Context Protocol over its standard streams (in
this repository MCP means microchannel plate, so it is called "the protocol"). It opens no port, changes no data, cache or
setting, and uses only ``helab.headless`` and ``helab.plugins``. Design: ``roadmaps/agent-server.md``.
"""
