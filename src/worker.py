"""Cloudflare Workers ASGI entrypoint for the Kuhi FastAPI app."""

# Ensure provider modules referenced by importlib in _race.py are bundled.
# Provider import failures remain non-fatal, matching _race.py's fallback behavior.
try:
    import src.providers.anineko
except Exception:
    pass
try:
    import src.providers.anizone
except Exception:
    pass
try:
    import src.providers.anikoto
except Exception:
    pass
try:
    import src.providers.reanime
except Exception:
    pass
try:
    import src.providers.aniwaves
except Exception:
    pass
try:
    import src.providers.kaa
except Exception:
    pass
try:
    import src.providers.anibd
except Exception:
    pass
try:
    import src.providers.animegg
except Exception:
    pass
try:
    import src.providers.mkissa
except Exception:
    pass
try:
    import src.providers.animeonsen
except Exception:
    pass

from src.main import app
from workers import asgi

Default = asgi.entrypoint(app)
