create table documents (
  id              uuid primary key default gen_random_uuid(),
  source          text not null,               -- 'drive' | 'gmail' | 'upload'
  source_id       text not null,               -- Drive file id, Gmail message id, file path
  title           text,
  department      text not null check (department in ('sales','claims','mgmt')),
  sensitivity     text not null check (sensitivity in ('public','internal','confidential')),
  content_hash    text not null unique,        -- sha256 of normalized text
  embedding_model text not null,
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now(),
  unique (source, source_id)
);

create table chunks (
  id           bigserial primary key,
  document_id  uuid not null references documents(id) on delete cascade,
  chunk_index  int  not null,
  page         int,                            -- null for e-mails
  department   text not null check (department in ('sales','claims','mgmt')),
  sensitivity  text not null check (sensitivity in ('public','internal','confidential')),
  content      text not null,                  -- what the agent reads and quotes
  search_text  text not null,                  -- title + content after letter folding (ingest/normalize.py)
  fts          tsvector generated always as (to_tsvector('simple', search_text)) stored,
  embedding    vector(1024),                   -- must match EMBEDDING_DIM
  unique (document_id, chunk_index)
);

create index chunks_embedding_hnsw on chunks using hnsw (embedding vector_cosine_ops);
create index chunks_fts_gin        on chunks using gin (fts);
create index chunks_dept_sens      on chunks (department, sensitivity);

-- department / sensitivity on chunks are copies, kept for cheap RLS checks.
-- The trigger makes it impossible for the copies to drift from the document.
create function sync_chunk_classification() returns trigger
language plpgsql as $$
begin
  update public.chunks
     set department = new.department, sensitivity = new.sensitivity
   where document_id = new.id;
  return new;
end $$;

create trigger documents_classification_changed
after update of department, sensitivity on documents
for each row
when (old.department is distinct from new.department or old.sensitivity is distinct from new.sensitivity)
execute function sync_chunk_classification();

create function inherit_chunk_classification() returns trigger
language plpgsql as $$
begin
  select d.department, d.sensitivity into strict new.department, new.sensitivity
    from public.documents d where d.id = new.document_id;
  return new;
end $$;

create trigger chunks_inherit_classification
before insert on chunks
for each row execute function inherit_chunk_classification();
