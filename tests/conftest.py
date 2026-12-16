import os

import psycopg
import pytest

from agents.auth import AGENTS
from agents.tools import Records
from eval.run_eval import DOCS, create_agent_users
from ingest.__main__ import ingest_path
from tools.devdb import dev_server


@pytest.fixture(scope="session", autouse=True)
def offline_embeddings():
    os.environ |= {"EMBEDDING_PROVIDER": "hash", "EMBEDDING_DIM": "1024"}


@pytest.fixture(scope="session")
def server():
    with dev_server() as s:
        yield s


@pytest.fixture(scope="session")
def hub(server, offline_embeddings):
    """Migrations + seed + agents + all documents. Tests must not change it."""
    url = server.create_database("hub", seed=True)
    with psycopg.connect(url, autocommit=True) as conn:
        create_agent_users(conn)
        assert ingest_path(conn, DOCS)["failed"] == 0
        yield conn


@pytest.fixture
def empty_db(server, request):
    """A fresh migrated database for tests that write."""
    url = server.create_database("t_" + str(abs(hash(request.node.nodeid))))
    with psycopg.connect(url, autocommit=True) as conn:
        yield conn


@pytest.fixture(scope="session")
def records(server, hub):
    return {name: Records(agent, server.url(f"agent_{name}", "hub")) for name, agent in AGENTS.items()}
