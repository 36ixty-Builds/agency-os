"""Cloudflare Python Worker ASGI entrypoint."""

from workers import asgi

from agencyos.app import app

# FastAPI applications are mounted with the Workers ASGI adapter.
Default = asgi.entrypoint(app)
