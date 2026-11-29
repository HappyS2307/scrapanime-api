"""Cloudflare Workers ASGI entrypoint for the Kuhi FastAPI app."""
# Providers are selected dynamically with importlib by src.providers._race.
# Import them explicitly so the Python Worker bundler includes every provider.
from src.providers import anineko, anizone, anikoto, reanime, aniwaves, kaa, anibd, animegg, mkissa, animeonsen
from src.main import app
from workers import asgi

Default = asgi.entrypoint(app)
