"""Where the option chain comes from. Each provider answers the same three questions (base.Provider)."""
from .base import DataError


def make(settings, clock):
    if settings.provider == "dhan":
        from .dhan import Dhan
        return Dhan(settings, clock)
    if settings.provider == "kite":
        from .kite import Kite
        return Kite(settings, clock)
    from .mock import Mock
    if not settings.env.get("MOCK_FILE"):
        raise DataError("PROVIDER=mock needs MOCK_FILE in .env")
    return Mock(settings.env["MOCK_FILE"], clock)
