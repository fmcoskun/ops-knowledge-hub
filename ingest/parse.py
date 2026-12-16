"""PDF / DOCX / EML / plain text -> pages of text."""
from __future__ import annotations

import email
import email.policy
import html
import io
import re
from dataclasses import dataclass
from pathlib import PurePath

import pymupdf

SUPPORTED = {".pdf", ".docx", ".eml", ".txt", ".md"}
MAX_ATTACHMENT_DEPTH = 3


class ParseError(ValueError):
    """The file cannot be turned into text; the message says why."""


@dataclass(frozen=True)
class Page:
    number: int | None  # None when the format has no pages
    text: str


@dataclass(frozen=True)
class Parsed:
    title: str
    pages: list[Page]


def parse(name: str, data: bytes, _depth: int = 0) -> Parsed:
    suffix = PurePath(name).suffix.lower()
    stem = PurePath(name).stem
    if suffix == ".pdf":
        parsed = _pdf(stem, data)
    elif suffix == ".docx":
        parsed = _docx(stem, data)
    elif suffix == ".eml":
        parsed = _eml(stem, data, _depth)
    elif suffix in (".txt", ".md"):
        parsed = Parsed(stem, [Page(None, data.decode("utf-8-sig", errors="replace"))])
    else:
        raise ParseError(f"unsupported file type {suffix or name!r}")
    if not any(p.text.strip() for p in parsed.pages):
        raise ParseError(f"{name}: no text found (a scanned document needs OCR first)")
    return parsed


def _pdf(stem: str, data: bytes) -> Parsed:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:
        raise ParseError(f"{stem}: not a readable PDF ({e})") from e
    with doc:
        if doc.needs_pass:
            raise ParseError(f"{stem}: PDF is password protected")
        # "blocks" keeps paragraphs apart, which the chunker relies on
        pages = [Page(i + 1, "\n\n".join(b[4].strip() for b in page.get_text("blocks", sort=True) if b[6] == 0))
                 for i, page in enumerate(doc)]
        return Parsed((doc.metadata or {}).get("title") or stem, pages)


def _docx(stem: str, data: bytes) -> Parsed:
    import docx
    from docx.table import Table

    try:
        doc = docx.Document(io.BytesIO(data))
    except Exception as e:
        raise ParseError(f"{stem}: not a readable DOCX ({e})") from e
    blocks = []
    for item in doc.iter_inner_content():
        if isinstance(item, Table):
            blocks.append("\n".join(" | ".join(c.text.strip() for c in row.cells) for row in item.rows))
        else:
            blocks.append(item.text)
    return Parsed(doc.core_properties.title or stem, [Page(None, "\n\n".join(blocks))])


def _strip_html(markup: str) -> str:
    markup = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", "", markup)
    markup = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", markup)
    return html.unescape(re.sub(r"<[^>]+>", " ", markup))


def _eml(stem: str, data: bytes, depth: int) -> Parsed:
    msg = email.message_from_bytes(data, policy=email.policy.default)
    subject = str(msg["subject"] or stem)
    head = "\n".join(f"{k}: {msg[k]}" for k in ("From", "To", "Date", "Subject") if msg[k])
    body = msg.get_body(preferencelist=("plain", "html"))
    text = ""
    if body is not None:
        try:
            text = body.get_content()
        except LookupError:  # unknown charset name
            text = body.get_payload(decode=True).decode("utf-8", errors="replace")
        if body.get_content_subtype() == "html":
            text = _strip_html(text)
    parts = [head, text]
    for att in msg.iter_attachments():
        is_mail = att.get_content_type() == "message/rfc822"
        name = att.get_filename() or ("forwarded.eml" if is_mail else "")
        if PurePath(name).suffix.lower() not in SUPPORTED and not is_mail:
            continue
        payload = att.get_content().as_bytes() if is_mail else att.get_payload(decode=True)
        if depth >= MAX_ATTACHMENT_DEPTH or not payload:
            continue
        try:
            inner = parse(name if not is_mail else "forwarded.eml", payload, depth + 1)
        except ParseError as e:
            parts.append(f"[Attachment {name} skipped: {e}]")
            continue
        parts.append(f"Attachment: {name}\n\n" + "\n\n".join(p.text for p in inner.pages))
    return Parsed(subject, [Page(None, "\n\n".join(parts))])
