"""A throw-away PostgreSQL + pgvector server that looks enough like Supabase.

Used by the tests, by `build_seed --embedded` and by `run_eval --embedded`, so
none of them needs Docker. Binaries come from the `pgserver` wheel.

What is imitated: the anon / authenticated / service_role roles, auth.users,
auth.uid(), Supabase's permissive default grants on `public`, and a migration
owner that is *not* a superuser. What is not: the Auth and REST services.
"""
from __future__ import annotations

import contextlib
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = sorted((ROOT / "supabase" / "migrations").glob("*.sql"))
SEED = ROOT / "supabase" / "seed.sql"

CLUSTER_SHIM = """
create role anon nologin;
create role authenticated nologin;
create role service_role nologin bypassrls;
create role hub_owner login createrole createdb bypassrls;
grant anon, authenticated, service_role to hub_owner;
"""

DATABASE_SHIM = """
create extension if not exists vector;
create schema auth authorization hub_owner;
set role hub_owner;
create table auth.users (id uuid primary key default gen_random_uuid(), email text unique);
create function auth.uid() returns uuid language sql stable as
$$ select (nullif(current_setting('request.jwt.claims', true), '')::json ->> 'sub')::uuid $$;
grant usage on schema auth to anon, authenticated, service_role;
reset role;
grant all on schema public to hub_owner;
grant usage on schema public to anon, authenticated, service_role;
alter default privileges for role hub_owner in schema public
  grant all on tables to anon, authenticated, service_role;
alter default privileges for role hub_owner in schema public
  grant all on sequences to anon, authenticated, service_role;
"""


class DevDb:
    def __init__(self, port: int):
        self.port = port

    def url(self, user: str = "hub_owner", dbname: str = "postgres") -> str:
        return f"postgresql://{user}@127.0.0.1:{self.port}/{dbname}"

    def create_database(self, name: str, *, migrate: bool = True, seed: bool = False) -> str:
        with psycopg.connect(self.url("postgres"), autocommit=True) as c:
            c.execute(f'create database "{name}" owner hub_owner template template0')
        with psycopg.connect(self.url("postgres", name), autocommit=True) as c:
            c.execute(DATABASE_SHIM)
        url = self.url(dbname=name)
        with psycopg.connect(url, autocommit=True) as c:
            for f in MIGRATIONS if migrate else []:
                # pgcrypto is not in the wheel; gen_random_uuid() is core since PG 13.
                text = f.read_text(encoding="utf-8")
                c.execute(text.replace("create extension if not exists pgcrypto;", ""))
            if seed:
                c.execute(SEED.read_text(encoding="utf-8"))
        return url


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def dev_server():
    try:
        import pgserver
    except ImportError as e:  # no wheel for this Python version
        raise RuntimeError("pip install -r requirements-dev.txt (pgserver needs Python 3.11 or 3.12)") from e

    bin_dir = Path(pgserver.__file__).parent / "pginstall" / "bin"
    tmp = Path(tempfile.mkdtemp(prefix="okh-pg-"))
    data, port = tmp / "data", _free_port()

    def run(*args: str) -> None:
        # Output goes to a file: on Windows the server inherits a pipe and
        # subprocess would wait for it forever.
        with open(tmp / "cmd.log", "ab") as log:
            p = subprocess.run([str(bin_dir / args[0]), *args[1:]], stdout=log, stderr=log)
        if p.returncode:
            raise RuntimeError(f"{args[0]} failed:\n" + (tmp / "cmd.log").read_text(errors="replace"))

    try:
        # --locale=C: initdb crashes on non-ASCII Windows locale names ("Turkish_Türkiye").
        run("initdb", "-D", str(data), "--auth=trust", "--encoding=UTF8", "--locale=C", "-U", "postgres")
        run("pg_ctl", "-D", str(data), "-l", str(tmp / "server.log"), "-w",
            "-o", f"-p {port} -h 127.0.0.1 -c fsync=off", "start")
        try:
            db = DevDb(port)
            with psycopg.connect(db.url("postgres"), autocommit=True) as c:
                c.execute(CLUSTER_SHIM)
            yield db
        finally:
            run("pg_ctl", "-D", str(data), "-m", "immediate", "stop")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
