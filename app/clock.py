"""Time helpers shared by the whole app."""
from datetime import datetime, timezone


def utcnow() -> datetime:
    """Now in UTC without tzinfo, which is how every timestamp in the database is stored."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
