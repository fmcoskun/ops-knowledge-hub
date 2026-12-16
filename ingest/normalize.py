"""Text normalization. Index side and query side must use the same functions."""
from __future__ import annotations

import re
import unicodedata

_LIGATURES = str.maketrans({"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st",
                            "­": None, "​": None, "﻿": None, "\x00": None, " ": " "})
_ARABIC = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ـ": None})
_TASHKEEL = re.compile("[ً-ْٰ]")

# The `simple` text-search config has no stop words; without this list, "what is
# the" would match every chunk. Compared after fold(), hence the dotted i's.
_STOPWORDS = frozenset("""
a an and are as at be been but by can could did do does for from had has have how i if in is it its may me much
many must my no not of on or our should so than that the their then there they this to was we were what when where
which who whom why will with would you your
acaba ama bir biz bu çok da daha de en gibi hangi her için ile ise kaç kadar ki kim mi mu mü mı nasil ne neden nedir
nerede o olan olarak olur onu sonra şu ve veya ya
""".split())
_WORD = re.compile(r"[\w]+(?:[-./][\w]+)*")


def clean(text: str) -> str:
    """Canonical readable text: what is hashed, chunked, embedded and shown."""
    text = unicodedata.normalize("NFC", text).translate(_LIGATURES)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def fold(text: str) -> str:
    """Lower-cased search form.

    I, İ, ı and i all become i. Strict Turkish lower-casing (I -> ı) would turn
    the English WINDSHIELD into "wındshıeld", and this corpus mixes languages.
    """
    text = unicodedata.normalize("NFC", text).translate(str.maketrans({"I": "i", "İ": "i", "ı": "i"})).lower()
    return _TASHKEEL.sub("", text).translate(_ARABIC)


def fts_query(question: str) -> str:
    """Question -> input for websearch_to_tsquery: folded, no stop words, no operators."""
    words = _WORD.findall(fold(clean(question)))
    stop = {fold(w) for w in _STOPWORDS}
    return " ".join(w for w in words if w not in stop)
