"""Permissions must hold in the database, whatever the tool layer does."""
import json

import psycopg
import pytest

from agents.auth import AGENTS
from agents.tools import MAX_ROWS, ToolError, check_sql
from eval.run_eval import as_agent


def visible(hub, agent, table="chunks"):
    with as_agent(hub, AGENTS[agent]):
        return set(hub.execute(f"select distinct department, sensitivity from {table}").fetchall())


@pytest.mark.parametrize("table", ["chunks", "documents"])
def test_each_agent_sees_exactly_its_documents(hub, table):
    assert visible(hub, "sales", table) == {("sales", "public"), ("sales", "internal")}
    assert visible(hub, "claims", table) == {("claims", "public"), ("claims", "internal")}
    everything = set(hub.execute(f"select distinct department, sensitivity from {table}").fetchall())
    assert visible(hub, "mgmt", table) == everything
    assert ("mgmt", "confidential") in everything and ("claims", "confidential") in everything


@pytest.mark.parametrize("claims_json", ["", json.dumps({"sub": "00000000-0000-0000-0000-000000000001"})])
def test_user_without_role_sees_nothing(hub, claims_json):
    with hub.transaction():
        hub.execute("select set_config('request.jwt.claims', %s, true)", (claims_json,))
        hub.execute("set local role authenticated")
        assert hub.execute("select count(*) from chunks").fetchone()[0] == 0


@pytest.mark.parametrize("statement", [
    "update agent_roles set clearance = 2",
    "insert into agent_roles select user_id, departments, 2 from agent_roles",
    "select * from personnel", "select * from claims", "select * from products", "select * from customers",
    "delete from chunks", "update documents set sensitivity = 'public'", "truncate chunks",
])
def test_jwt_cannot_reach_tables_or_raise_clearance(hub, statement):
    with pytest.raises(psycopg.errors.InsufficientPrivilege), as_agent(hub, AGENTS["sales"]):
        hub.execute(statement)


def test_agent_sees_only_its_own_role_row(hub):
    with as_agent(hub, AGENTS["sales"]):
        assert hub.execute("select departments, clearance from agent_roles").fetchall() == [(["sales"], 1)]


def test_anon_has_no_access(hub):
    for statement in ("select * from chunks", "select * from hybrid_search('x', null)"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), hub.transaction():
            hub.execute("set local role anon")
            hub.execute(statement)


def test_every_public_table_has_rls(hub):
    assert hub.execute("""select relname from pg_class where relnamespace = 'public'::regnamespace
                          and relkind = 'r' and not relrowsecurity""").fetchall() == []


def test_new_tables_are_closed_by_default(empty_db):
    empty_db.execute("create table later (x int)")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), empty_db.transaction():
        empty_db.execute("set local role authenticated")
        empty_db.execute("select * from later")


# ------------------------------------------------------------ query_records

def test_department_views(records):
    assert records["sales"].query("select count(*) from products_v")["rows"] == [[77]]
    assert records["claims"].query("select count(*) from claims.claims_v")["rows"] == [[315]]
    assert records["mgmt"].query("select count(*) from personnel_v where salary > 0")["rows"][0][0] == 88
    assert "cost" not in records["sales"].query("select * from products_v limit 1")["columns"]


def test_limits_apply_to_the_login(server, hub):
    """Settings on the NOLOGIN group role would silently not be inherited."""
    for name, timeout in (("sales", "5s"), ("claims", "5s"), ("mgmt", "10s")):
        with psycopg.connect(server.url(f"agent_{name}", "hub")) as c:
            assert c.execute("show statement_timeout").fetchone()[0] == timeout
            assert c.execute("show default_transaction_read_only").fetchone()[0] == "on"


def test_login_cannot_switch_role(server, hub):
    with psycopg.connect(server.url("agent_sales", "hub"), autocommit=True) as c:
        for role in ("agent_mgmt_ro", "hub_owner", "service_role"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(f"set role {role}")


def test_phone_and_plate_are_masked(records, hub):
    phone = records["mgmt"].query("select phone from customers_v where id = 'ALFKI'")["rows"][0][0]
    plate = records["claims"].query("select plate from orders_v limit 1")["rows"][0][0]
    assert "***" in phone and "***" in plate


def test_row_limit_is_reported(records):
    r = records["sales"].query("select * from orders_v")
    assert len(r["rows"]) == MAX_ROWS and "truncated" in r
    assert "truncated" not in records["sales"].query(f"select * from orders_v limit {MAX_ROWS}")


def test_slow_query_is_cancelled(records):
    with pytest.raises(ToolError, match="too long"):
        records["sales"].query("select count(*) from order_lines_v a, order_lines_v b, order_lines_v c")


@pytest.mark.parametrize("good", [
    "select 1", "select 1;", "select id from orders_v -- note",
    "with t as (select * from orders_v) select count(*) from t",
    "select id from orders_v union select id from products_v",
    "select ';' as semicolon", "select g from generate_series(1, 3) g", "(select 1)",
])
def test_accepted_sql(records, good):
    records["sales"].query(good)


@pytest.mark.parametrize("bad", [
    "", "   ", "not sql at all (", "select 1; select 2", "delete from orders_v", "update orders_v set city = ''",
    "insert into orders_v default values", "create table x (a int)", "drop view sales.orders_v",
    "with d as (delete from orders_v returning *) select * from d", "select * into x from orders_v",
    "select * from orders_v for update", "select set_config('statement_timeout', '0', false)", "select pg_sleep(1)",
    "select * from mgmt.personnel_v", "select * from public.claims", "select * from pg_catalog.pg_roles",
    "select * from pg_roles", "set role agent_mgmt_ro", "explain analyze select 1", "copy orders_v to stdout",
    "select 1) q; drop table x; --",
])
def test_refused_sql(bad):
    with pytest.raises(ToolError):
        check_sql(bad, "sales")
