import re
from dataclasses import dataclass

CATEGORIES = (
    "Plywood",
    "HDHMR",
    "MDF",
    "Flush Door",
    "Laminate",
    "Hardware",
    "Other",
    "Unknown",
)

_CATEGORY_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("Flush Door", re.compile(r"\b(f/?door|flush\s*door|door)\b", re.IGNORECASE)),
    ("HDHMR", re.compile(r"\b(hdhmr)\b", re.IGNORECASE)),
    ("MDF", re.compile(r"\b(mdf)\b", re.IGNORECASE)),
    ("Laminate", re.compile(r"\b(laminate|sunmica|mica|lam)\b", re.IGNORECASE)),
    ("Plywood", re.compile(r"\b(plywood|ply|block\s*board|bwr|bwp|mr\s*grade|commercial\s*ply)\b", re.IGNORECASE)),
    ("Hardware", re.compile(r"\b(hinge|handle|lock|screw|channel|fevicol|adhesive|beading|hardware)\b", re.IGNORECASE)),
]

_KNOWN_BRANDS = [
    "GREENPLY",
    "CENTURY",
    "ACTION TESA",
    "TESA",
    "ASUTIN",
    "AUSTIN",
    "MERINO",
    "ROYALE TOUCHE",
    "VIRGO",
    "KITPLY",
    "SYLVAN",
    "ARCHIDPLY",
    "DURO",
    "FEVICOL",
    "HETTICH",
    "EBCO",
    "GODREJ",
]

_THICKNESS_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*mm\b", re.IGNORECASE)
_SIZE_RE = re.compile(r"\b(\d+(?:\.\d+)?\s*[xX*]\s*\d+(?:\.\d+)?(?:\s*[xX*]\s*\d+(?:\.\d+)?)?)\b")


@dataclass
class AutoTags:
    category: str
    brand: str
    thickness: str
    size: str


def is_truncated_description(description: str) -> bool:
    """Detect cut-off descriptions like 'ASUTIN GOLD F/DOOR 30 MM (2.29 X 0'."""
    s = description.strip()
    if not s:
        return False
    if s.count("(") > s.count(")"):
        return True
    if s.endswith(("...", " X", " x", "*", "-", "/", "(")):
        return True
    if re.search(r"\(\s*\d+(?:\.\d+)?\s*[xX*]\s*\d*\.?$", s):
        return True
    return False


def auto_tag_description(description: str) -> AutoTags:
    """Tag category, brand, thickness, size ONLY when visible in text; otherwise 'Unknown'."""
    text = description.strip()
    category = "Unknown"
    for cat, pattern in _CATEGORY_RULES:
        if pattern.search(text):
            category = cat
            break

    brand = "Unknown"
    upper = text.upper()
    for b in _KNOWN_BRANDS:
        if re.search(rf"\b{re.escape(b)}\b", upper):
            brand = b.title()
            break

    thickness = "Unknown"
    t_match = _THICKNESS_RE.search(text)
    if t_match:
        thickness = f"{t_match.group(1)} MM"

    size = "Unknown"
    if not is_truncated_description(text):
        s_match = _SIZE_RE.search(text)
        if s_match:
            size = re.sub(r"\s*[xX*]\s*", " x ", s_match.group(1).strip())

    return AutoTags(category=category, brand=brand, thickness=thickness, size=size)


def normalize_tokens(description: str) -> set[str]:
    """Normalize description into comparable tokens for alias suggestion."""
    cleaned = description.upper()
    cleaned = re.sub(r"(\d+)\s+MM\b", r"\1MM", cleaned)
    tokens = re.findall(r"[A-Z0-9]+", cleaned)
    stop = {"AND", "THE", "WITH", "FOR", "OF", "PCS", "SQ", "FT"}
    return {t for t in tokens if t not in stop}


def token_similarity(a: str, b: str) -> float:
    ta = normalize_tokens(a)
    tb = normalize_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)
