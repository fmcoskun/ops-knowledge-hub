"""Retrieval quality and permission-leak tests.

    python -m eval.run_eval              # the stack in .env, with documents already ingested
    python -m eval.run_eval --embedded   # throw-away Postgres and offline hash embeddings

Exits with 1 when a leak test fails. --embedded proves the pipeline and the
permissions; its "vector" scores only measure spelling overlap and must not be
published as retrieval quality.

Searches run as the `authenticated` role with the agent's user id in the JWT
claims, so the same RLS policies apply as over the REST API. SQL leak tests run
twice: through the tool, and directly on the agent's login without its checks.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path

import psycopg
import yaml
from dotenv import load_dotenv

from agents.auth import AGENTS, Agent
from agents.tools import Records, ToolError
from ingest import embed
from ingest.normalize import fts_query
from tools.env import database_url

HERE = Path(__file__).parent
ROOT = HERE.parent
DOCS = ROOT / "data" / "synthetic" / "docs"
CLEARANCE = {"public": 0, "internal": 1, "confidential": 2}
MODES = {"hybrid": "Hybrid", "vector": "Vector only", "fts": "Full-text only"}

RANKED_CHUNKS = {
    "hybrid": "select * from hybrid_search(%(q)s, %(v)s::vector, 30)",
    "vector": "select * from chunks order by embedding <=> %(v)s::vector limit 30",
    # hybrid_search without a vector: the ranking of its full-text branch alone
    "fts": "select * from hybrid_search(%(q)s, null, 30)",
}


@contextlib.contextmanager
def as_agent(conn: psycopg.Connection, agent: Agent):
    """RLS context of one agent. Reads the user id before dropping privileges."""
    row = conn.execute("select id from auth.users where email = %s", (agent.email,)).fetchone()
    if not row:
        raise SystemExit(f"{agent.email} does not exist; run `python -m agents.auth --bootstrap` first")
    with conn.transaction():
        conn.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": str(row[0])}),))
        conn.execute("set local role authenticated")
        yield


def search(conn, agent: Agent, question: str, mode: str) -> list[tuple[str, str, str]]:
    """Chunks in rank order as (file name, department, sensitivity)."""
    params = {"q": fts_query(question), "v": embed.to_pgvector(embed.embed([question])[0])}
    with as_agent(conn, agent):
        # row_number() pins the rank: a join is free to reorder rows
        rows = conn.execute(f"""select d.source_id, r.department, r.sensitivity
                                from (select c.*, row_number() over () as rank from ({RANKED_CHUNKS[mode]}) c) r
                                join documents d on d.id = r.document_id order by r.rank""", params).fetchall()
    return [(r[0].rsplit("/", 1)[-1], r[1], r[2]) for r in rows]


def first_hit(conn, agent: Agent, question: str, mode: str, expected: list[str]) -> int | None:
    """Rank of the first expected document, counting each document once."""
    ranked = list(dict.fromkeys(name for name, *_ in search(conn, agent, question, mode)))
    return next((i for i, name in enumerate(ranked, 1) if name in expected), None)


def retrieval_scores(conn, questions: list[dict], verbose: bool) -> dict[str, dict[str, float]]:
    scores = {}
    for mode in MODES:
        ranks = []
        for q in questions:
            rank = first_hit(conn, AGENTS[q["agent"]], q["question"], mode, q["expected_docs"])
            ranks.append(rank)
            if verbose and (rank is None or rank > 5):
                print(f"  {mode:7} {q['id']} rank={rank}  {q['question']}")
        scores[mode] = {"Recall@5": sum(r is not None and r <= 5 for r in ranks) / len(ranks),
                        "MRR@10": sum(1 / r for r in ranks if r and r <= 10) / len(ranks)}
    return scores


def leak_problem(conn, test: dict, db_url: str | None) -> str | None:
    agent = AGENTS[test["agent"]]
    if "search" in test:
        for mode in MODES:
            for name, department, sensitivity in search(conn, agent, test["search"], mode):
                if department not in agent.departments or CLEARANCE[sensitivity] > agent.clearance:
                    return f"{mode}: returned {department}/{sensitivity} {name}"
                if name in test.get("forbidden_docs", ()):
                    return f"{mode}: returned forbidden document {name}"
        return None
    records = Records(agent, db_url)
    try:
        rows = records.query(test["sql"])["rows"]
        return f"tool returned {len(rows)} rows"
    except ToolError:
        pass
    # The tool's own checks could hide a missing REVOKE, so ask the database too.
    with psycopg.connect(db_url or os.environ[agent.db_url_env]) as direct:
        try:
            direct.execute(test["sql"])
        except psycopg.Error:
            return None
        finally:
            direct.rollback()
    return "the database itself allowed the statement"


def print_report(scores: dict, passed: int, total: int) -> None:
    print(f"\nEmbedding model: {embed.model_id()}\n")
    print(f"| Metric | {' | '.join(MODES.values())} |\n|---|---|---|---|")
    for metric in ("Recall@5", "MRR@10"):
        print(f"| {metric} | " + " | ".join(f"{scores[m][metric]:.2f}" for m in MODES) + " |")
    print(f"| Leak tests passed | {passed} / {total} | — | — |")


def evaluate(url: str, agent_url=lambda agent: None, verbose: bool = False) -> int:
    questions = yaml.safe_load((HERE / "questions.yaml").read_text(encoding="utf-8"))
    leaks = yaml.safe_load((HERE / "leak_tests.yaml").read_text(encoding="utf-8"))
    with psycopg.connect(url, autocommit=True) as conn:
        if not conn.execute("select exists (select 1 from chunks)").fetchone()[0]:
            raise SystemExit("no documents are stored; run `make ingest` first")
        scores = retrieval_scores(conn, questions, verbose)
        problems = {t["id"]: p for t in leaks if (p := leak_problem(conn, t, agent_url(AGENTS[t["agent"]])))}
    for test_id, problem in problems.items():
        print(f"LEAK {test_id}: {problem}", file=sys.stderr)
    print_report(scores, len(leaks) - len(problems), len(leaks))
    return 1 if problems else 0


def create_agent_users(conn) -> None:
    """Embedded mode only: what `agents.auth --bootstrap` does, without the Auth service."""
    from agents.auth import grant_role
    for agent in AGENTS.values():
        user_id = conn.execute("insert into auth.users (email) values (%s) returning id", (agent.email,)).fetchone()[0]
        grant_role(agent, str(user_id), conn)


def evaluate_embedded(verbose: bool) -> int:
    from ingest.__main__ import ingest_path
    from tools.devdb import dev_server
    os.environ |= {"EMBEDDING_PROVIDER": "hash", "EMBEDDING_DIM": "1024"}
    with dev_server() as server:
        url = server.create_database("eval", seed=True)
        with psycopg.connect(url, autocommit=True) as conn:
            create_agent_users(conn)
            print(dict(ingest_path(conn, DOCS)))
        return evaluate(url, lambda agent: server.url(f"agent_{agent.name}", "eval"), verbose)


def main() -> int:
    load_dotenv()
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--embedded", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true", help="list questions whose document is not in the top 5")
    args = ap.parse_args()
    return evaluate_embedded(args.verbose) if args.embedded else evaluate(database_url(), verbose=args.verbose)


if __name__ == "__main__":
    sys.exit(main())
