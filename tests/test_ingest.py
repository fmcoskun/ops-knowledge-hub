import io
from email.message import EmailMessage

import docx
import pymupdf
import pytest
from fastapi.testclient import TestClient

from data.synthetic.make_docs import render_pdf
from ingest import api, embed, store
from ingest.chunk import CHARS_PER_TOKEN, MAX_TOKENS, chunk_pages
from ingest.normalize import clean, fold, fts_query
from ingest.parse import Page, ParseError, parse
from ingest.pii import mask
from ingest.store import ingest_file, reindex


def put(conn, text="Hello world", source_id="a", department="sales", sensitivity="internal", name="a.txt"):
    return ingest_file(conn, name=name, data=text.encode(), source="upload", source_id=source_id,
                       department=department, sensitivity=sensitivity)


def count(conn, table):
    return conn.execute(f"select count(*) from {table}").fetchone()[0]


# ---------------------------------------------------------------- store

def test_second_run_changes_nothing_and_embeds_nothing(empty_db, monkeypatch):
    assert put(empty_db).status == "created"
    before = empty_db.execute("select id, updated_at from documents").fetchall()
    monkeypatch.setattr(embed, "embed", lambda texts: pytest.fail("embedded an unchanged document"))
    assert put(empty_db).status == "unchanged"
    assert empty_db.execute("select id, updated_at from documents").fetchall() == before


def test_update_replaces_chunks(empty_db):
    first = put(empty_db, "old text")
    second = put(empty_db, "new text")
    assert (second.status, second.document_id) == ("updated", first.document_id)
    assert empty_db.execute("select content from chunks").fetchall() == [("new text",)]


def test_failed_embedding_keeps_the_old_version(empty_db, monkeypatch):
    put(empty_db, "old text")
    def down(texts):
        raise embed.EmbeddingError("down")
    monkeypatch.setattr(embed, "embed", down)
    with pytest.raises(embed.EmbeddingError):
        put(empty_db, "new text")
    assert empty_db.execute("select content from chunks").fetchall() == [("old text",)]


def test_moving_a_file_changes_the_permissions_of_its_chunks(empty_db):
    put(empty_db, sensitivity="public")
    assert put(empty_db, department="mgmt", sensitivity="confidential").status == "reclassified"
    assert empty_db.execute("select department, sensitivity from chunks").fetchall() == [("mgmt", "confidential")]


def test_same_content_under_another_id_is_stored_once(empty_db):
    put(empty_db, source_id="a")
    assert put(empty_db, source_id="b").status == "duplicate"
    put(empty_db, "other", source_id="c")
    assert put(empty_db, source_id="c").status == "duplicate"  # c now equals a: its stale text must go
    assert count(empty_db, "documents") == count(empty_db, "chunks") == 1


def test_chunk_cannot_claim_a_lower_sensitivity(empty_db):
    doc = put(empty_db, sensitivity="confidential").document_id
    empty_db.execute("""insert into chunks (document_id, chunk_index, department, sensitivity, content, search_text)
                        values (%s, 99, 'sales', 'public', 'x', 'x')""", (doc,))
    assert empty_db.execute("select distinct sensitivity from chunks").fetchall() == [("confidential",)]


def test_unknown_classification_is_refused(empty_db):
    with pytest.raises(ValueError):
        put(empty_db, department="finance")


def test_reindex_window_and_model_change(empty_db):
    put(empty_db)
    empty_db.execute("update documents set updated_at = now() - interval '3 days'")
    assert reindex(empty_db, 24) == 0
    empty_db.execute("update documents set embedding_model = 'older'")
    assert reindex(empty_db, 24) == 1
    assert reindex(empty_db) == 1


def test_stored_text_is_masked(empty_db):
    put(empty_db, "Call +90 555 000 12 34, car 34 QX 123, mail a@b.com about CLM-2026-00001 and WS-4471")
    content, search = empty_db.execute("select content, search_text from chunks").fetchone()
    assert content == "Call [PHONE], car [PLATE], mail [EMAIL] about CLM-2026-00001 and WS-4471"
    assert "555" not in search


def test_no_pii_in_the_whole_corpus(hub):
    assert hub.execute(r"""select content from chunks where content ~ '\+90' or content ~ '@[a-z]' or content ~ 'POL-[0-9]'
                           or content ~ '\m[0-9]{2} [QWX][A-H] [0-9]{3}'""").fetchall() == []


# ------------------------------------------------------------------ pii

@pytest.mark.parametrize("text, expected", [
    ("Tel: 0(532) 000 11 22", "Tel: [PHONE]"), ("0532 000 1122", "[PHONE]"), ("+49 561 000 1234", "[PHONE]"),
    ("34ABC12 and 06 A 1234", "[PLATE] and [PLATE]"), ("POL-12345678", "[POLICY]"),
    ("Policy no: 12345678", "Policy no: [POLICY]"), ("Poliçe numarası: 12345678", "Poliçe numarası: [POLICY]"),
    ("TR12 0000 0000 0000 0000 0000 00", "[IBAN]"), ("TC 12345678901", "TC [ID]"),
])
def test_masked(text, expected):
    assert mask(text) == expected


@pytest.mark.parametrize("text", [
    "15 MAY 2026", "25 MPA", "WS-4471", "CLM-2026-00123", "PO-7012", "1920 by 1080", "04.12.2025", "1,450 TL",
    "work order 10747", "60 to 90 km/h", "order 12345678",
])
def test_not_masked(text):
    assert mask(text) == text


# ------------------------------------------------------- normalize, chunk

def test_letter_variants_meet():
    assert fold("WINDSHIELD") == fold("windshield")
    assert fold("IŞIK İSTANBUL") == fold("ışık istanbul") == "işik istanbul"
    assert fold("أحمد مدرسة مُوسى") == fold("احمد مدرسه موسي")
    assert clean("fotoğraﬂanır ﬁtil") == "fotoğraflanır fitil"


def test_fts_query_keeps_codes_and_drops_noise():
    assert fts_query("What is the price of WS-4471?") == "price ws-4471"
    assert fts_query('"quoted" -minus OR x') == "quoted minus x"
    assert fts_query("the of and") == ""


def test_chunks_respect_limit_page_and_overlap():
    words = " ".join(f"w{i}" for i in range(3000))
    chunks = chunk_pages([Page(1, "short"), Page(2, ""), Page(3, words)])
    assert chunks[0].text == "short" and {c.page for c in chunks} == {1, 3}
    assert all(len(c.text) <= MAX_TOKENS * CHARS_PER_TOKEN for c in chunks)
    long = [c.text.split() for c in chunks if c.page == 3]
    assert all(set(a) & set(b) for a, b in zip(long, long[1:]))
    assert {w for c in long for w in c} == set(words.split())
    assert [c.index for c in chunks] == list(range(len(chunks)))


def test_text_without_spaces_is_still_split():
    assert len(chunk_pages([Page(1, "x" * 9000)])) > 3


# ---------------------------------------------------------------- parse

def test_pdf_pages():
    p = parse("x.pdf", render_pdf("Başlık", "first\n---page---\nsecond"))
    assert p.title == "Başlık" and [x.number for x in p.pages] == [1, 2] and "second" in p.pages[1].text


def test_docx_with_table():
    d = docx.Document()
    d.add_paragraph("intro")
    d.add_table(1, 2).rows[0].cells[1].text = "cell"
    buf = io.BytesIO()
    d.save(buf)
    assert "intro" in (t := parse("x.docx", buf.getvalue()).pages[0].text) and "cell" in t


def test_eml_html_body_and_attachment():
    m = EmailMessage()
    m["Subject"] = "Konu"
    m.set_content("<style>p{}</style><p>Merhaba &amp; selam</p>", subtype="html")
    m.add_attachment(render_pdf("T", "attached text"), maintype="application", subtype="pdf", filename="a.pdf")
    m.add_attachment(b"broken", maintype="application", subtype="pdf", filename="b.pdf")
    p = parse("x.eml", m.as_bytes())
    text = p.pages[0].text
    assert p.title == "Konu" and "Merhaba & selam" in text and "attached text" in text and "b.pdf skipped" in text
    assert "p{}" not in text


def encrypted_pdf():
    d = pymupdf.open()
    d.new_page().insert_text((50, 50), "x")
    return d.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")


def blank_pdf():
    d = pymupdf.open()
    d.new_page()
    return d.tobytes()


@pytest.mark.parametrize("name, data, message", [
    ("a.exe", b"x", "unsupported"), ("a.pdf", b"nope", "PDF"), ("a.txt", b"  ", "no text"),
    ("a.docx", b"nope", "DOCX"), ("a.pdf", encrypted_pdf(), "password"), ("a.pdf", blank_pdf(), "OCR"),
])
def test_unreadable_files_say_why(name, data, message):
    with pytest.raises(ParseError, match=message):
        parse(name, data)


# ------------------------------------------------------------------ api

@pytest.fixture
def client(empty_db, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"postgresql://hub_owner@127.0.0.1:{empty_db.info.port}/{empty_db.info.dbname}")
    monkeypatch.setenv("INGEST_API_TOKEN", "secret")
    return TestClient(api.app)


FORM = {"source": "drive", "source_id": "f1", "department": "sales", "sensitivity": "internal"}
AUTH = {"Authorization": "Bearer secret"}


def upload(client, form=FORM, headers=AUTH, name="a.txt", data=b"hello"):
    return client.post("/ingest", data=form, headers=headers, files={"file": (name, data)})


def test_api_round_trip(client):
    assert upload(client).json()["status"] == "created"
    assert upload(client).json()["status"] == "unchanged"
    assert client.post("/reindex?changed_since=24h", headers=AUTH).json() == {"reindexed": 1}


def test_api_takes_the_name_from_the_form(client):
    assert upload(client, form=FORM | {"filename": "b.txt"}, name="blob").status_code == 200


def test_api_refuses(client, monkeypatch):
    assert upload(client, headers={}).status_code == 401
    assert upload(client, headers={"Authorization": "Bearer nö".encode()}).status_code == 401
    assert upload(client, form=FORM | {"department": "hr"}).status_code == 422
    assert upload(client, name="a.exe").status_code == 422
    assert client.post("/reindex?changed_since=x", headers=AUTH).status_code == 422
    monkeypatch.setattr(api, "MAX_BYTES", 3)
    assert upload(client).status_code == 413
    monkeypatch.delenv("INGEST_API_TOKEN")
    assert upload(client).status_code == 503


def test_embedding_dimension_is_checked(monkeypatch):
    monkeypatch.setitem(embed._PROVIDERS, "hash", lambda texts: [[0.0] * 3 for _ in texts])
    with pytest.raises(embed.EmbeddingError, match="EMBEDDING_DIM"):
        embed.embed(["x"])
