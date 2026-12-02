"""GSTIN helpers: format check, checksum, state code lookup.

GSTIN layout (15 chars): 2-digit state code + 10-char PAN + entity number + 'Z' + checksum.
The checksum is the standard GSTN mod-36 algorithm.
"""
import re

CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_RE = re.compile(r"^[0-3][0-9][A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
GSTIN_FIND_RE = re.compile(r"\b[0-3][0-9][A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")

STATES = {
    "06": "Haryana", "07": "Delhi", "09": "Uttar Pradesh", "24": "Gujarat",
    "27": "Maharashtra", "29": "Karnataka", "33": "Tamil Nadu", "36": "Telangana",
}


def checksum_char(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        factor = 1 if i % 2 == 0 else 2
        product = CHARS.index(ch) * factor
        total += product // 36 + product % 36
    return CHARS[(36 - total % 36) % 36]


def make_gstin(state: str, pan: str, entity: str = "1") -> str:
    base = f"{state}{pan}{entity}Z"
    return base + checksum_char(base)


def validate_gstin(gstin: str | None) -> tuple[bool, str]:
    if not gstin:
        return False, "missing"
    g = gstin.strip().upper()
    if not GSTIN_RE.match(g):
        return False, "format"
    if checksum_char(g[:14]) != g[14]:
        return False, "checksum"
    return True, "ok"


def state_of(gstin: str | None) -> str | None:
    if not gstin or len(gstin) < 2:
        return None
    return gstin[:2]
