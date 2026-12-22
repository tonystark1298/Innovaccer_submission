# Quillon Health — Member Ingestion & Care-Management API

A backend service that ingests paginated member exports into tenant-scoped
**golden records** and serves care-management agents. Re-ingesting the same
export is a no-op (idempotent). Built with FastAPI + SQLAlchemy + SQLite.

## Run it

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Or with Docker:

```bash
docker build -t quillon .
docker run -p 8000:8000 -v quillon_data:/data quillon
```

### Deploy (Fly.io)

`fly.toml` mounts a persistent volume at `/data`, so SQLite outcomes survive
restarts and redeploys.

```bash
fly auth login
fly launch --no-deploy        # accept the existing fly.toml; pick a unique app name
fly volumes create quillon_data --size 1 --region iad
fly deploy
```

Then `https://<app>.fly.dev/healthz` and `/readyz` are live. Set production
tenant tokens with `fly secrets set QUILLON_TENANT_TOKENS_JSON='{...}'`.

Load the bundled sample export (idempotent):

```bash
python scripts/load_sample.py
```

Interactive docs at `http://localhost:8000/docs`. Auth is a bearer token; the
two demo tenants are `quillon-dev-token` → `quillon` and
`prairie-star-token` → `prairie_star`.

```bash
curl -H "Authorization: Bearer quillon-dev-token" \
     "http://localhost:8000/worklist?care_manager=Dube%20N."
```

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/healthz`, `/readyz` | Liveness / readiness (DB-backed) |
| POST | `/ingest` | Ingest member pages + claims (replay-safe) |
| GET | `/members/{mbr_id}` | Golden record + claims + contactability |
| GET | `/members?care_manager=&contactable_only=` | Search |
| GET | `/worklist?care_manager=` | Prioritized list (excludes do-not-contact) |
| POST | `/members/{mbr_id}/outcomes` | Record a contact outcome (persisted) |
| GET | `/members/{mbr_id}/outcomes` | Outcome history |
| GET | `/admin/status` | Ingest runs + counts |
| GET | `/metrics` | Prometheus counters (stretch) |

## Testing

```bash
pytest -q   # 46 tests: merge, idempotency, priority, API, isolation
```

## Design

- **Golden record & idempotency.** Each member record is normalized to a
  canonical form and hashed (SHA-256). Upsert is keyed by
  `(tenant_id, mbr_id)`: identical hash → `unchanged` (no write); different
  hash → `updated`; a strictly older `snapshot_date` is ignored. So replaying
  an export — in any order — changes nothing.
- **Contactability.** `deceased_date` present *or* a truthy opt-out →
  `do_not_contact`, with a reason. These members are **flagged** in every
  member/search response and **excluded entirely** from worklists.
- **Priority.** A transparent additive score: risk tier, open-gap count,
  staleness / never-contacted, and last-outcome signal; each worklist item
  carries the `reasons` that produced its score.
- **Tenant isolation.** Every table carries `tenant_id`; the bearer token
  resolves to a tenant and every query filters on it. One instance hosts many
  health plans.
- **Outcomes** are append-only and persisted; recording one advances the
  golden record's last-contact state and survives export replays.
- **Logs** are structured JSON with **no member-identifying data** — tenant,
  run id, and counts only; a salted hash (`m_…`) is used where a per-member
  breadcrumb is needed.

## Assumptions

- `risk_tier` is treated as **higher number = higher acuity** (tier 4 most
  urgent). The convention wasn't specified; it's a one-line change in
  `priority.py` to invert.
- Opt-out is parsed from 8 observed spellings (`Y/yes/1/TRUE` vs
  `N/no/0/""`). **Unparseable values fail safe** → treated as opted-out and
  flagged `opt_out_unparseable`, so an ambiguous value never causes an
  unwanted contact.
- The claims feed is **informational** (all rows `note: "informational"`, and
  the codes `FLU/AWV/A1C-LAB` don't match the gap codes `COL-E/GSD`), so
  claims enrich the record but do **not** auto-close care gaps.
- Mixed-timezone `last_contact_at` values are normalized to UTC before any
  staleness math.
- The upstream export is a snapshot; `last_contact_at` is seeded from it and
  thereafter owned by recorded outcomes.

## Data issues handled

- `outreach_opt_out`: `Y / yes / 1 / TRUE / N / no / 0 / ""` → boolean.
- `phone`: blanks, `N/A`, truncated (`(585) 555-01`), unformatted
  (`5550100`), and placeholders (`000-000-0000`) → normalized to `+1XXXXXXXXXX`
  with a `phone_valid` flag; invalid numbers are kept but flagged.
- `last_contact_at`: `Z`, `-05:00`, `-06:00`, and `null` → UTC or `None`.
- `open_gaps`: de-duplicated, upper-cased, sorted for a stable hash.
- Malformed records (e.g. missing `mbr_id`) → dead-letter table; the run
  continues and reports a `rejected` count.

## What I cut (140-minute budget)

- Real IdP/API-key auth (static token map; swap point is isolated).
- A worklist UI (brief says none); `/docs` + `/admin/status` suffice.
- DB migrations (Alembic) — `create_all` on startup; fine for SQLite.
- Pulling directly from the upstream paginated API with rate-limit/backoff;
  ingest takes the pages as a payload instead (the sample loader supplies
  them). The 5 req/s + `Retry-After` handling is described below.

## Scaling note (5M records / tenant)

SQLite and synchronous ingest are deliberate for this scope; here is the
production shape. **Ingestion** moves behind a queue (SQS / Kafka): a fetcher
pages the upstream API respecting its 5 req/s limit and `Retry-After` (429)
with token-bucket throttling, and emits one message per member record (or
small batch). Stateless **workers** canonicalize and upsert. The content-hash
upsert is already idempotent, so at-least-once delivery and **retries** are
safe — a redelivered message re-hashes identically and writes nothing.
**Retries** use exponential backoff with jitter and a max-attempts cap;
exhausted messages become **poison messages** routed to a dead-letter queue
(the `dead_letters` table is the seed of this) for inspection and replay,
never blocking the stream. **Backpressure**: the queue absorbs bursts;
workers scale on queue depth / consumer lag; the fetcher slows when depth
crosses a high-water mark, so a slow DB throttles intake instead of dropping
data. **Store**: move to **Postgres** (one env change here) — `(tenant_id,
mbr_id)` unique index for upsert, partial indexes for `care_manager` and
`do_not_contact`, and table partitioning by tenant; worklists become an
indexed query or a materialized view refreshed per ingest. What SQLite gives
up at this scale: a single-writer lock (no concurrent write throughput),
no network/connection concurrency, weak concurrent-read scaling, no
partitioning/replication/PITR, and JSON columns that can't be indexed or
queried server-side — all of which Postgres restores. Partition very large
tenants or shard by tenant if a single plan dominates.

## AI-usage note

I used Claude (Claude Code) as a pair-programmer throughout. It analyzed the
sample files to surface the data issues (the 8 opt-out spellings, dirty
phones, mixed timezones, and that claims don't match gap codes), which shaped
the normalization and merge design. I directed the architecture decisions —
content-hash idempotency, tenant scoping, fail-safe opt-out, the priority
formula, and treating claims as informational — and reviewed every file. Claude
scaffolded the FastAPI app, wrote the SQLAlchemy models and routers from my
spec, and drafted the test suite; I verified behavior by running ingest +
replay against the real export at each step and checking the worklist and
persistence by hand. All code was read and tested before committing.
