"""Mask personal data with typed tokens before chunking and embedding.

Claim, order and part numbers are business keys that agents search for, so they
are left alone on purpose.
"""
from __future__ import annotations

import re

_RULES: list[tuple[str, re.Pattern]] = [
    ("[EMAIL]", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("[IBAN]", re.compile(r"\bTR\d{2}(?:\s?\d{4}){5}\s?\d{2}\b", re.I)),
    ("[POLICY]", re.compile(r"\bPOL-?\d{5,}\b", re.I)),
    # "Policy no: 1234567", "Poliçe numarası 1234567": keep the label
    ("[POLICY]", re.compile(r"(?<=[\s:#])(?<!\w)[A-Z0-9-]*\d{6,}[A-Z0-9-]*\b")),
    ("[PHONE]", re.compile(r"(?<![\w+])(?:\+90|0090|0)[\s(.-]{0,2}\d{3}[\s).-]{0,2}\d{3}[\s.-]?\d{2}[\s.-]?\d{2}(?!\d)")),
    ("[PHONE]", re.compile(r"(?<![\w+])\+\d{1,3}(?:[\s.()-]{0,2}\d{2,4}){3,4}(?!\d)")),
    ("[ID]", re.compile(r"(?<![\w-])[1-9]\d{10}(?![\w-])")),  # Turkish national id
    # Province code 01-81, then 1-3 letters with the digit counts Turkish plates
    # use. The counts keep "15 MAY 2026" and "25 MPA" out.
    ("[PLATE]", re.compile(r"(?<![\w-])(?:0[1-9]|[1-7]\d|8[01])[ -]?"
                           r"(?:[A-Z][ -]?\d{4,5}|[A-Z]{2}[ -]?\d{3,4}|[A-Z]{3}[ -]?\d{2,3})(?![\w-])")),
]
_POLICY_LABEL = re.compile(r"\b(policy|poliçe)\b[^\n\d]{0,20}$", re.I)


def mask(text: str) -> str:
    for i, (token, rx) in enumerate(_RULES):
        if i == 3:  # bare policy number: only right after a "policy" label
            text = rx.sub(lambda m: token if _POLICY_LABEL.search(m.string[max(0, m.start() - 40):m.start()]) else m[0], text)
        else:
            text = rx.sub(token, text)
    return text
