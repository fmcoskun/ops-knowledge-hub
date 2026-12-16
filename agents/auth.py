"""Agent identities: one Supabase Auth user and one database login per department.

    python -m agents.auth --bootstrap     # create / update both; safe to repeat
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass

import httpx
import psycopg
from dotenv import load_dotenv
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict


@dataclass(frozen=True)
class Agent:
    name: str
    email: str
    departments: tuple[str, ...]
    clearance: int  # 0 public, 1 internal, 2 confidential
    schema: str
    db_url_env: str


AGENTS = {a.name: a for a in (
    Agent("sales", "sales-agent@local", ("sales",), 1, "sales", "AGENT_SALES_DB_URL"),
    Agent("claims", "claims-agent@local", ("claims",), 1, "claims", "AGENT_CLAIMS_DB_URL"),
    Agent("mgmt", "mgmt-agent@local", ("sales", "claims", "mgmt"), 2, "mgmt", "AGENT_MGMT_DB_URL"),
)}


class AuthError(RuntimeError):
    pass


def require_env(name: str) -> str:
    if value := os.getenv(name):
        return value
    raise AuthError(f"{name} is not set (see .env.example)")


def sign_in(agent: Agent, client: httpx.Client) -> str:
    """Returns the agent's own JWT. Only the anon key is involved."""
    r = client.post(f"{require_env('SUPABASE_URL')}/auth/v1/token", params={"grant_type": "password"},
                    headers={"apikey": require_env("SUPABASE_ANON_KEY")},
                    json={"email": agent.email, "password": require_env("AGENT_PASSWORD")})
    if r.status_code != 200:
        raise AuthError(f"sign-in of {agent.email} failed: HTTP {r.status_code} {r.text[:200]}. "
                        "Run `python -m agents.auth --bootstrap` first.")
    return r.json()["access_token"]


def _admin_headers() -> dict[str, str]:
    key = require_env("SUPABASE_SERVICE_ROLE_KEY")
    # New-style sb_secret_… keys are not JWTs and must not be sent as a bearer token.
    return {"apikey": key} if key.startswith("sb_") else {"apikey": key, "Authorization": f"Bearer {key}"}


def ensure_auth_user(agent: Agent, conn: psycopg.Connection, client: httpx.Client) -> str:
    base, headers = f"{require_env('SUPABASE_URL')}/auth/v1/admin/users", _admin_headers()
    password = require_env("AGENT_PASSWORD")
    row = conn.execute("select id from auth.users where email = %s", (agent.email,)).fetchone()
    if row:
        r = client.put(f"{base}/{row[0]}", headers=headers, json={"password": password})
    else:
        r = client.post(base, headers=headers, json={"email": agent.email, "password": password, "email_confirm": True})
    if r.status_code >= 300:
        raise AuthError(f"could not create {agent.email}: HTTP {r.status_code} {r.text[:200]}")
    return str(row[0]) if row else r.json()["id"]


def grant_role(agent: Agent, user_id: str, conn: psycopg.Connection) -> None:
    conn.execute("""insert into agent_roles (user_id, departments, clearance) values (%s, %s, %s)
                    on conflict (user_id) do update set departments = excluded.departments, clearance = excluded.clearance""",
                 (user_id, list(agent.departments), agent.clearance))


def set_db_password(agent: Agent, conn: psycopg.Connection) -> None:
    info = conninfo_to_dict(require_env(agent.db_url_env))
    if info.get("user") != f"agent_{agent.name}" or not info.get("password"):
        raise AuthError(f"{agent.db_url_env} must contain the user agent_{agent.name} and a password")
    conn.execute(sql.SQL("alter role {} password {}").format(sql.Identifier(info["user"]), sql.Literal(info["password"])))


def bootstrap() -> None:
    with psycopg.connect(require_env("DATABASE_URL"), autocommit=True) as conn, httpx.Client(timeout=30) as client:
        for agent in AGENTS.values():
            grant_role(agent, ensure_auth_user(agent, conn, client), conn)
            set_db_password(agent, conn)
            print(f"{agent.name:7} {agent.email:20} departments={','.join(agent.departments)} clearance={agent.clearance}")
    if "change-me" in require_env("AGENT_PASSWORD"):
        print("note: AGENT_PASSWORD is still the example value; change it outside local development", file=sys.stderr)


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bootstrap", action="store_true", required=True)
    ap.parse_args()
    try:
        bootstrap()
    except (AuthError, httpx.HTTPError, psycopg.Error) as e:
        print(f"bootstrap failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
