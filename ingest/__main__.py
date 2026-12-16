"""Ingest local files, or re-embed what is stored.

    python -m ingest data/synthetic/docs/
    python -m ingest price-list.pdf --department sales --sensitivity internal
    python -m ingest --reindex

Without the two options, department and sensitivity come from the folder path
(.../<department>/<sensitivity>/file). A file without a classification is an
error, never a guess. Google Drive and Gmail arrive through n8n and ingest/api.py.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from ingest.embed import EmbeddingError
from ingest.parse import SUPPORTED, ParseError
from ingest.store import DEPARTMENTS, SENSITIVITIES, ingest_file, reindex
from tools.env import database_url


def classify(path: Path) -> tuple[str, str] | None:
    parts = path.resolve().parts[:-1]
    for dep, sens in zip(reversed(parts[:-1]), reversed(parts[1:])):
        if dep in DEPARTMENTS and sens in SENSITIVITIES:
            return dep, sens
    return None


def source_id(path: Path) -> str:
    """Relative to the working directory when possible, so ids are the same on every machine."""
    path = path.resolve()
    try:
        return path.relative_to(Path.cwd()).as_posix()
    except ValueError:
        return path.as_posix()


def ingest_path(conn, root: Path, department: str | None = None, sensitivity: str | None = None) -> Counter:
    if not root.exists():
        raise SystemExit(f"{root}: no such file or folder")
    files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.suffix.lower() in SUPPORTED)
    tally: Counter = Counter()
    for path in files:
        found = (department, sensitivity) if department else classify(path)
        try:
            if not found:
                raise ParseError("no <department>/<sensitivity>/ in the path; use --department and --sensitivity")
            result = ingest_file(conn, name=path.name, data=path.read_bytes(), source="upload",
                                 source_id=source_id(path), department=found[0], sensitivity=found[1])
            tally[result.status] += 1
        except ParseError as e:
            tally["failed"] += 1
            print(f"{path}: {e}", file=sys.stderr)
    return tally


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(prog="python -m ingest", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("path", nargs="?", type=Path)
    ap.add_argument("--department", choices=DEPARTMENTS)
    ap.add_argument("--sensitivity", choices=SENSITIVITIES)
    ap.add_argument("--reindex", action="store_true", help="re-embed all stored documents")
    args = ap.parse_args()
    if bool(args.path) == args.reindex:
        ap.error("give a path or --reindex")
    if bool(args.department) != bool(args.sensitivity):
        ap.error("--department and --sensitivity go together")

    try:
        with psycopg.connect(database_url(), autocommit=True) as conn:
            if args.reindex:
                print(f"re-embedded {reindex(conn)} documents")
                return 0
            tally = ingest_path(conn, args.path, args.department, args.sensitivity)
    except EmbeddingError as e:
        print(f"embedding failed: {e}", file=sys.stderr)
        return 1
    print(", ".join(f"{n} {status}" for status, n in sorted(tally.items())) or "no supported files found")
    return 1 if tally["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
