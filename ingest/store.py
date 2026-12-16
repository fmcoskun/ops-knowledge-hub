"""Idempotent document upsert. One document = one transaction."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

import psycopg

from ingest import embed
from ingest.chunk import Chunk, chunk_pages
from ingest.normalize import clean, fold
from ingest.parse import Page, parse
from ingest.pii import mask

DEPARTMENTS = ("sales", "claims", "mgmt")
SENSITIVITIES = ("public", "internal", "confidential")


@dataclass(frozen=True)
class Result:
    status: str  # created | updated | unchanged | reclassified | duplicate
    document_id: str
    chunks: int = 0


def _embedding_input(title: str, text: str) -> str:
    return f"{title}\n\n{text}"


def ingest_file(conn: psycopg.Connection, *, name: str, data: bytes, source: str, source_id: str,
                department: str, sensitivity: str, title: str | None = None) -> Result:
    if department not in DEPARTMENTS or sensitivity not in SENSITIVITIES:
        raise ValueError(f"unknown classification {department!r}/{sensitivity!r}")

    parsed = parse(name, data)
    pages = [Page(p.number, clean(p.text)) for p in parsed.pages]
    content_hash = hashlib.sha256("\f".join(p.text for p in pages).encode()).hexdigest()
    model = embed.model_id()

    # Cheap check first, so that a duplicate webhook does not cost an embedding call.
    with conn.transaction():
        if done := _already_stored(conn, source, source_id, content_hash, model, department, sensitivity):
            return done

    title = mask(clean(title or parsed.title))
    chunks = chunk_pages([Page(p.number, mask(p.text)) for p in pages])
    vectors = embed.embed([_embedding_input(title, c.text) for c in chunks])

    with conn.transaction():
        # Two deliveries of the same file may both get here; the second one waits.
        conn.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{source}\x1f{source_id}",))
        if done := _already_stored(conn, source, source_id, content_hash, model, department, sensitivity):
            return done
        row = conn.execute(
            """insert into documents (source, source_id, title, department, sensitivity, content_hash, embedding_model)
               values (%s, %s, %s, %s, %s, %s, %s)
               on conflict (source, source_id) do update set
                 title = excluded.title, department = excluded.department, sensitivity = excluded.sensitivity,
                 content_hash = excluded.content_hash, embedding_model = excluded.embedding_model, updated_at = now()
               returning id, (xmax = 0)""",
            (source, source_id, title, department, sensitivity, content_hash, model)).fetchone()
        document_id, created = row
        conn.execute("delete from chunks where document_id = %s", (document_id,))
        _insert_chunks(conn, document_id, title, chunks, vectors)
    return Result("created" if created else "updated", str(document_id), len(chunks))


def _already_stored(conn, source, source_id, content_hash, model, department, sensitivity) -> Result | None:
    own = conn.execute("""select id, content_hash, embedding_model, department, sensitivity
                          from documents where source = %s and source_id = %s for update""", (source, source_id)).fetchone()
    if own and own[1] == content_hash and own[2] == model:
        if own[3:] == (department, sensitivity):
            return Result("unchanged", str(own[0]))
        # Same text, but the file was moved to another folder: a trigger carries
        # the new classification to the chunks.
        conn.execute("update documents set department = %s, sensitivity = %s, updated_at = now() where id = %s",
                     (department, sensitivity, own[0]))
        return Result("reclassified", str(own[0]))
    twin = conn.execute("select id from documents where content_hash = %s and (source, source_id) <> (%s, %s)",
                        (content_hash, source, source_id)).fetchone()
    if twin:
        if own:  # this file now has the text of another one; its old text is stale
            conn.execute("delete from documents where id = %s", (own[0],))
        return Result("duplicate", str(twin[0]))
    return None


def _insert_chunks(conn, document_id, title: str, chunks: list[Chunk], vectors: list[list[float]]) -> None:
    # department and sensitivity are filled in from the document by a trigger
    with conn.cursor() as cur:
        cur.executemany(
            """insert into chunks (document_id, chunk_index, page, content, search_text, embedding)
               values (%s, %s, %s, %s, %s, %s::vector)""",
            [(document_id, c.index, c.page, c.text, fold(_embedding_input(title, c.text)), embed.to_pgvector(v))
             for c, v in zip(chunks, vectors, strict=True)])


def reindex(conn: psycopg.Connection, changed_since_hours: int | None = None) -> int:
    """Re-embed stored chunks: everything, or documents changed in the last N hours
    plus any that were embedded with another model. Returns the number of documents."""
    model = embed.model_id()
    ids = conn.execute(
        """select id, title from documents
           where %(h)s::int is null or embedding_model <> %(m)s or updated_at >= now() - make_interval(hours => %(h)s::int)
           order by id""", {"h": changed_since_hours, "m": model}).fetchall()
    conn.commit()
    for document_id, title in ids:
        with conn.transaction():
            rows = conn.execute("select id, content from chunks where document_id = %s order by chunk_index for update",
                                (document_id,)).fetchall()
            vectors = embed.embed([_embedding_input(title, content) for _, content in rows])
            with conn.cursor() as cur:
                cur.executemany("update chunks set embedding = %s::vector where id = %s",
                                [(embed.to_pgvector(v), r[0]) for r, v in zip(rows, vectors, strict=True)])
            # updated_at stays: the text did not change, and touching it would
            # make the nightly job pick the same documents up for ever.
            conn.execute("update documents set embedding_model = %s where id = %s", (model, document_id))
    return len(ids)
