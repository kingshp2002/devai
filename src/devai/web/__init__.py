"""Local web interface (stdlib HTTP adapter + React frontend)."""

from devai.web.app import WebApp, WebError
from devai.web.server import create_server, serve

__all__ = ["WebApp", "WebError", "create_server", "serve"]
