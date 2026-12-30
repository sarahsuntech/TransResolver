"""Title normalization and the content fingerprint used to detect sheet edits."""

import hashlib
import re
import unicodedata

# Middle dots used between name parts; the sheet and keyboards mix them.
_MIDDLE_DOTS = "‧·・•"


def normalize_title(text: str | None) -> str:
    """Same title, same string: NFKC (full/half width), one space, one middle dot."""
    t = unicodedata.normalize("NFKC", text or "")
    t = re.sub(r"\s+", " ", t).strip()
    return "".join("·" if c in _MIDDLE_DOTS else c for c in t)


def content_hash(title_en: str, title_zh: str | None) -> str:
    """Fingerprint of a row's titles; an extra space or a different dot is no change."""
    payload = "\x1f".join((normalize_title(title_en), normalize_title(title_zh)))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def strip_edition_note(title: str) -> str:
    """Drop bracketed edition notes, e.g. "Becoming（青少年版）" → "Becoming"."""
    return re.sub(r"\s*[（(【\[][^）)】\]]*[）)】\]]\s*", " ", title).strip()
