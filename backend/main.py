"""Development entry point; the packaged plugin uses local_server.py directly."""

from .local_server import app

__all__ = ["app"]
