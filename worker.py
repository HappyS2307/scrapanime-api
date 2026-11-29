"""Cloudflare Workers ASGI entrypoint for the Kuhi FastAPI app."""
from src.main import app
from workers import asgi

Default = asgi.entrypoint(app)
