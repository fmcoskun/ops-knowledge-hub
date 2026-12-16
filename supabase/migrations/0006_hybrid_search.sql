-- query_text must already be folded with ingest.normalize.fts_query(), the same
-- folding that produced chunks.search_text.
create or replace function hybrid_search(
  query_text      text,
  query_embedding vector(1024),
  match_count     int default 10,
  rrf_k           int default 50
)
returns setof chunks
language sql stable
set search_path = public, extensions
as $$
with q as (
  select s.strict, replace(s.strict::text, ' & ', ' | ')::tsquery as loose
  from (select websearch_to_tsquery('simple', query_text) as strict) s
),
full_text as (
  -- A natural-language question rarely has every word in one chunk, so any word
  -- may match; chunks that contain all of them still rank first.
  select c.id,
         row_number() over (
           order by (c.fts @@ q.strict) desc, ts_rank_cd(c.fts, q.loose) desc, c.id
         ) as rank_ix
  from chunks c, q
  where c.fts @@ q.loose
  order by rank_ix
  limit least(match_count, 30) * 2
),
semantic as (
  select n.id, row_number() over (order by n.distance, n.id) as rank_ix
  from (
    select c.id, c.embedding <=> query_embedding as distance
    from chunks c
    where c.embedding is not null and query_embedding is not null
    order by c.embedding <=> query_embedding
    limit least(match_count, 30) * 2
  ) n
)
select c.*
from full_text ft
full outer join semantic s on ft.id = s.id
join chunks c on c.id = coalesce(ft.id, s.id)
order by coalesce(1.0 / (rrf_k + ft.rank_ix), 0.0)
       + coalesce(1.0 / (rrf_k + s.rank_ix),  0.0) desc, c.id
limit least(match_count, 30);
$$;

revoke execute on function hybrid_search(text, vector, int, int) from public, anon;
grant  execute on function hybrid_search(text, vector, int, int) to authenticated, service_role;

-- RLS filters rows *after* the HNSW index returns its nearest neighbours, so an
-- agent that may see only a few chunks could get too few results. Widen the
-- candidate list, and on pgvector >= 0.8 keep scanning until LIMIT is satisfied.
-- Two blocks: an unknown setting must not undo the other one.
do $$
begin
  perform '[1]'::vector;  -- loads the library so the settings are known
  alter function hybrid_search(text, vector, int, int) set hnsw.ef_search = 200;
exception when others then
  raise notice 'hnsw.ef_search not set: %', sqlerrm;
end $$;

do $$
begin
  alter function hybrid_search(text, vector, int, int) set hnsw.iterative_scan = strict_order;
exception when others then
  raise notice 'hnsw.iterative_scan not set (needs pgvector >= 0.8): %', sqlerrm;
end $$;
