"""Strategy-agnostic local Web Terminal for Slopberg."""

from .server import STATIC_DIR, SlopbergHTTPServer, WebApp, create_server, is_loopback_host

__all__ = ["STATIC_DIR", "SlopbergHTTPServer", "WebApp", "create_server", "is_loopback_host"]
