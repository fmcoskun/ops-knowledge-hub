.PHONY: up seed-build seed ingest eval test reindex

PY ?= python

# Supabase publishes its ports on all interfaces, with default keys and passwords.
# A Docker network that binds to 127.0.0.1 keeps them off the LAN.
NET ?= ops-kb-local

up:
	docker network inspect $(NET) >/dev/null 2>&1 || docker network create -o com.docker.network.bridge.host_binding_ipv4=127.0.0.1 $(NET)
	supabase start --network-id $(NET)
	docker compose up -d

seed-build:
	$(PY) -m data.synthetic.build_seed

seed: seed-build
	supabase db reset --network-id $(NET)
	$(PY) -m agents.auth --bootstrap

ingest:
	$(PY) -m ingest data/synthetic/docs

eval:
	$(PY) -m eval.run_eval

test:
	$(PY) -m pytest

reindex:
	$(PY) -m ingest --reindex
