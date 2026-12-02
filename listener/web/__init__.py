"""The web app (FastAPI + Jinja2 templates + a little vanilla JavaScript)."""

from listener.web.app import create_app

__all__ = ["create_app"]
