"""Which person a request is about."""
import re

from fastapi import HTTPException, Request

# 18 digits is the most that still fits in the database's integers
_ID = re.compile(r"[0-9]{1,18}")


def current_profile(request: Request) -> int:
    """The X-Profile header. It is sent on every call rather than remembered here, which is what
    keeps two tabs apart; there is no profile to fall back to."""
    raw = request.headers.get("x-profile", "")
    if not _ID.fullmatch(raw) or int(raw) < 1:
        raise HTTPException(400, "Say which person this is for")
    return int(raw)
