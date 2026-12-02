"""Adaptateurs d'interfaces (CLI Typer, serveur FastMCP & API FastAPI canal humain)."""

from brain.interfaces.api import create_human_api
from brain.interfaces.cli import app
from brain.interfaces.mcp_server import create_mcp_server

__all__ = ["app", "create_human_api", "create_mcp_server"]
