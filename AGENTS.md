# Messaging Service — Agent Instructions

## Purpose and ownership

This service owns direct message conversations, messages and read state, persisted
in PostgreSQL. It does not own who may message whom: follows and blocks belong to
social-service and the "allow DMs from anyone" preference to identity-service. It
does not own push delivery either: notification-service sends it.

Services communicate through HTTP APIs and never through another service's
database. User ids come from Identity and are stored without foreign keys.

## Context and decisions

The architecture is in `udesa-x/docs/adr/0008-*` and the contract in
`udesa-x/docs/specs/135-mensajes-directos.md`. Before a non-trivial change, read the
linked Issue, its acceptance criteria, the spec and the current code and tests.

Do not invent unresolved product, API, data or security decisions. Present the
options to the team and agree before implementing.

## Architecture

- `app/routers/conversations.py`: REST API. Sending is always a `POST`.
- `app/routers/ws.py`: the receive-only WebSocket and its session revalidation.
- `app/hub.py`: connections, in memory. Only valid with a single replica and worker.
- `app/permissions.py`: the CA.1 rule and the clients for social and identity.
- `app/repository.py`: all database access, synchronous, run through `in_db`.
- `app/outbox.py`: sends pending pushes to notification-service (ADR 0007).

Invariants:

- The database is the source of truth; a WebSocket event may be lost.
- `seq` is assigned with the conversation row locked, so `seq` order matches commit
  order. Do not assign it any other way: `GET ?after=` relies on it.
- Permissions are checked on every send. If they cannot be verified, fail closed.
- Blocks win over mutual follows and over the "anyone" preference.
- The push outbox row is written in the same transaction as the message and never
  stores the message text. Retries with the same `clientMessageId` do not publish
  or push again.
- Routes are `async` because they publish to connections on the event loop. Never
  run a query on the loop: use `in_db`.

## Authentication and security

Users are authenticated by calling Identity's `POST /auth/validate`; this service
does not receive `JWT_SECRET`. The acting user always comes from the validated
token, never from the URL or body. A missing or foreign conversation returns the
same `404`. Service-to-service routes live under `/internal` and require
`X-Internal-Api-Key`. If identity cannot be established, fail closed, including
for open WebSocket connections.

## Deployment

CI and deploy follow social-service and notification-service: the image is published to ECR
by commit SHA and `k8s/deployment.yaml` runs migrations in the `migrate` initContainer.
Keep `replicas: 1`, `strategy: Recreate` and a single uvicorn worker while connections live in
memory (ADR 0008). Secrets come from GitHub Secrets through `k8s/secret.template.yaml`; never
commit real values. The database URL uses `sslmode=verify-full` with the bundled RDS CA.

## Testing

Unit tests live in `tests/unit/` and need nothing external. Integration tests in
`tests/integration/` run against a real PostgreSQL (`TEST_DATABASE_URL`) and replace
identity and social with fakes.

## Git hygiene and Definition of Done

Work on short-lived branches and merge through PRs into `main`, with review from
another team member. Never push directly to `main`. Before merging, the acceptance
criteria are met with evidence, tests are green, and README/docs reflect any change
in setup, contracts or behavior.

## Verification

```bash
pip install -r requirements-dev.txt
ruff check app tests alembic
ruff format --check app tests alembic
pytest tests --cov=app --cov-fail-under=85
```
