# Phoenix — LLM/Agent Trace Viewer

Self-hosted [Arize Phoenix](https://github.com/Arize-ai/phoenix): an
OpenTelemetry (OTLP) collector plus trace UI. It records smolagents runs —
the manager → worker hierarchy, every LLM call, every tool call — with a
per-job session id, so you can measure and debug agent behavior.

No GPU required. Safe to leave running.

## Why Phoenix

Single container with a SQLite file. Langfuse would need ClickHouse,
Postgres, and Redis alongside it — far too heavy for this rig.

## Ports

| Port | Purpose |
| ---- | ------- |
| 6006 | UI and OTLP HTTP collector (`/v1/traces`) |

gRPC (4317) is deliberately not published.

## Setup

```bash
./start.sh
```

- UI: <http://localhost:6006> (or <http://phoenix.localhost> via name-proxy)
- Login: `admin@localhost`, password = `PHOENIX_DEFAULT_ADMIN_INITIAL_PASSWORD`
  in `.env` (generated on first run).
- `start.sh` creates `.env`, generates secrets, creates `./data`, waits for
  `/healthz`, then mints the ingest key into `PHOENIX_INGEST_KEY`.
- Restart smolagents (`smolagents/start.sh`) afterwards so it picks up the
  key; it sets `PHOENIX_API_KEY` and
  `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://host.docker.internal:6006/v1/traces`.

## Ingest key

`PHOENIX_ADMIN_SECRET` is used only by `start.sh`, once, to mint a *system
key* (`smolagents-ingest`) via `POST /v1/system/api_keys`. smolagents gets
only that key, never the admin secret (verified: the system key gets 403 when it
tries to mint keys). A system
key can still *read* traces through the API, so treat it as sensitive. Revoke/rotate it in the UI under
Settings; to re-mint, empty `PHOENIX_INGEST_KEY` in `.env` and re-run `start.sh`.

## Privacy

Traces contain full prompts and tool output, including private business
data. Hence: auth is on (needed: name-proxy's `phoenix.<host>` route is
reachable from the LAN through the Windows port-80 forward), telemetry to Arize is off
(`PHOENIX_TELEMETRY_ENABLED=false`), and retention defaults to 30 days.
`PHOENIX_DEFAULT_RETENTION_POLICY_DAYS` only seeds the Default retention policy
on a NEW database (the `smolagents` project inherits it; verified); change it
later via UI Settings. First UI login asks you to set a new admin password.

## Cheat sheet

```bash
./start.sh                       # start / ensure keys
./stop.sh                        # stop, data kept
./teardown.sh                    # remove containers + image, keep ./data
./teardown.sh --data             # also delete traces and accounts
docker compose -p phoenix logs -f phoenix
curl -s http://localhost:6006/healthz
```

## Gotchas

- The image has no `sh`/`curl`; the healthcheck uses exec-form `python3.13`.
- The container runs as your host uid (`PHOENIX_UID`/`PHOENIX_GID`, default
  1000) so the `./data` bind mount is writable.
- `PHOENIX_SECRET` and the admin password are fixed once the DB exists;
  changing them in `.env` later does not reset existing accounts.
- If `./data` is deleted, clear `PHOENIX_INGEST_KEY` in `.env` (the old key is
  gone with the DB).
- Admin secret must contain a digit and a lowercase letter — `start.sh`
  prefixes `a1` to guarantee it.
- Outbound DNS uses explicit resolvers (WSL2 bridge quirk).

## Attribution

[Arize Phoenix](https://github.com/Arize-ai/phoenix) by Arize AI, licensed
under the Elastic License 2.0 (ELv2; see upstream
[LICENSE](https://github.com/Arize-ai/phoenix/blob/main/LICENSE)). Run
unmodified from the upstream image `arizephoenix/phoenix`.
