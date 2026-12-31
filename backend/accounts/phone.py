import re

PHONE_RE = re.compile(r"^(?:\+?977)?(9[78]\d{8})$")


def clean_phone(raw: str) -> str:
    """Drop spaces and dashes so 98 0000-0000 and 9800000000 look the same."""
    return re.sub(r"[\s-]", "", raw or "")


def normalize_phone_or_none(raw: str):
    """Return the stored form (+97798XXXXXXXX), or None if this is not a Nepal mobile number."""
    m = PHONE_RE.match(clean_phone(raw))
    return "+977" + m.group(1) if m else None
