# KVRaft developer commands. Run `make help` for the list.
SHELL := /bin/bash
PY    ?= python3
PROTO := proto/kvraft/v1/kvraft.proto
GOBIN := $(shell go env GOPATH 2>/dev/null)/bin

.PHONY: help
help:  ## show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-14s\033[0m %s\n",$$1,$$2}'

# ---------------------------------------------------------------- setup

.PHONY: install
install:  ## install the Python server + dev tools (editable)
	$(PY) -m pip install -e "server[dev,client,dashboard]"

.PHONY: certs
certs:  ## generate a dev CA and node/client certificates in deploy/certs
	scripts/gen-certs.sh deploy/certs 3

# ---------------------------------------------------------------- code generation

.PHONY: proto
proto: proto-py proto-go  ## regenerate protobuf/gRPC code (Java generates at build time)

.PHONY: proto-py
proto-py:
	$(PY) -m grpc_tools.protoc -I proto --python_out=server/src --pyi_out=server/src \
		--grpc_python_out=server/src $(PROTO)

.PHONY: proto-go
proto-go:  ## needs protoc, protoc-gen-go and protoc-gen-go-grpc on PATH
	mkdir -p clients/go/gen
	PATH="$(GOBIN):$$PATH" protoc -I proto \
		--go_out=clients/go/gen --go_opt=module=kvraft/clients/go/gen \
		--go-grpc_out=clients/go/gen --go-grpc_opt=module=kvraft/clients/go/gen $(PROTO)
	cd clients/go && go mod tidy

# ---------------------------------------------------------------- quality

.PHONY: lint
lint:  ## ruff + mypy + bandit (Python); go vet (Go)
	cd server && ruff check src tests && ruff format --check src tests && mypy src && bandit -q -c pyproject.toml -r src
	cd clients/go && go vet ./...

.PHONY: test
test: test-py test-go test-java  ## run every test suite

.PHONY: test-py
test-py:  ## Raft, chaos/linearizability, storage and mTLS tests
	cd server && $(PY) -m pytest -q

.PHONY: mutation
mutation:  ## break Raft on purpose and check the tests catch it (slow)
	cd server && $(PY) -m pytest -q -m mutation -o addopts=""

.PHONY: test-go
test-go:
	cd clients/go && go test -race ./...

.PHONY: test-java
test-java:
	cd clients/java && mvn -B -q verify

.PHONY: audit
audit:  ## known-vulnerability scan of Python dependencies
	cd server && pip-audit -r requirements.lock

# ---------------------------------------------------------------- dashboard

.PHONY: dashboard-build
dashboard-build:  ## build the dashboard frontend into the Python package + scan it for secrets
	cd dashboard && npm ci && npm run build && npm run check:bundle

.PHONY: dashboard-password
dashboard-password:  ## set the dashboard password (writes the scrypt hash to deploy/.env)
	@umask 077; printf 'KVRAFT_DASHBOARD_PASSWORD_HASH=%s\n' "$$(kvraft-dashboard hash-password)" > deploy/.env
	@echo "saved hash to deploy/.env (git-ignored)"

.PHONY: dashboard
dashboard: dashboard-build  ## run the dashboard against the local cluster on http://127.0.0.1:8080
	@test -f deploy/.env || $(MAKE) dashboard-password
	set -a; . deploy/.env; set +a; \
	KVRAFT_CA=deploy/certs/ca.pem KVRAFT_CERT=deploy/certs/client-admin.pem \
	KVRAFT_KEY=deploy/certs/client-admin.key kvraft-dashboard

# ---------------------------------------------------------------- run

.PHONY: run-local
run-local: certs  ## 3-node TLS cluster as local processes (Ctrl-C to stop)
	scripts/run-local.sh

.PHONY: up
up: certs  ## 3-node cluster in Docker (hardened containers)
	docker compose -f deploy/docker-compose.yml up --build -d

.PHONY: down
down:  ## stop the Docker cluster (keeps data volumes)
	docker compose -f deploy/docker-compose.yml down

.PHONY: bench
bench:  ## run the Go load generator against a running cluster
	cd clients/go && go run ./cmd/kvbench -ca ../../deploy/certs/ca.pem \
		-cert ../../deploy/certs/client-admin.pem -key ../../deploy/certs/client-admin.key \
		-workers 32 -duration 20s -read-ratio 0.9
