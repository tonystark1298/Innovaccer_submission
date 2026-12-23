# Quillon Health — Member Ingestion & Care-Management API

A backend service that ingests paginated member exports into tenant-scoped
**golden records** and serves care-management agents. Re-ingesting the same
export is a no-op (idempotent). Built with FastAPI + SQLAlchemy + SQLite.

**Live:** https://innovaccer-submission.fly.dev —
[`/healthz`](https://innovaccer-submission.fly.dev/healthz) ·
[`/readyz`](https://innovaccer-submission.fly.dev/readyz) ·
[`/docs`](https://innovaccer-submission.fly.dev/docs)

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
| POST | `/ingest` | Ingest member pages + claims, synchronously (replay-safe) |
| POST | `/ingest/jobs` | Queue the same payload; returns 202 + job id |
| GET | `/ingest/jobs`, `/ingest/jobs/{id}` | Job status and result (`?status=dead`) |
| POST | `/ingest/jobs/{id}/retry` | Replay a dead job |
| GET | `/members/{mbr_id}` | Golden record + claims + contactability |
| GET | `/members?care_manager=&contactable_only=` | Search |
| GET | `/worklist?care_manager=` | Prioritized list (excludes do-not-contact) |
| GET | `/worklist/today?care_manager=` | Today's 20: top 20 to call today, with the deadline boost; omit `care_manager` for the whole plan |
| POST | `/members/{mbr_id}/outcomes` | Record a contact outcome (persisted, retry-safe); flags do-not-contact |
| GET | `/members/{mbr_id}/outcomes` | Contact status + outcome history |
| GET | `/admin/status` | Ingest runs + counts |
| GET | `/admin/dead-letters` | Rejected records and why (stretch) |
| GET | `/admin/audit` | Merges and outcome writes (stretch) |
| GET | `/metrics` | Prometheus gauges for the caller's tenant (stretch) |

## Testing

```bash
pytest -q   # merge, idempotency, priority, queue, API, validation, isolation, logging
```

## Design

- **Golden record & idempotency.** Each member record is normalized to a
  canonical form and hashed (SHA-256). Upsert is keyed by
  `(tenant_id, mbr_id)`: identical hash → `unchanged` (no write); different
  hash → `updated`; a strictly older `snapshot_date` is ignored. So replaying
  an export — in any order — changes nothing.
- **Ingest queue.** No broker to set up: jobs are rows in `ingest_jobs`,
  drained by one worker thread inside the app. A failed job retries with
  exponential backoff and jitter, up to 5 attempts, then is marked `dead`
  without blocking later jobs. A job interrupted by a crash is picked up again
  once its 5-minute lease expires. Beyond 100 unfinished jobs a tenant gets
  `429` + `Retry-After`. The payload is deleted when a job succeeds.
- **Contactability.** `deceased_date` present *or* a truthy opt-out →
  `do_not_contact`, with a reason. These members are **flagged** in every
  member, search and outcome response and **excluded entirely** from worklists.
  An agent recording `opted_out` or `deceased` takes effect at once, and exports
  never undo it; a later `opted_in` does, unless the export itself says opted
  out.
- **Priority.** A transparent additive score: risk tier, open-gap count,
  staleness / never-contacted, and last-outcome signal; each worklist item
  carries the `reasons` that produced its score.
- **Today's 20.** The same base score plus 5 points per open gap when the
  measure year ends in under 30 days. `/worklist` is not boosted, so the two can
  order members differently. The as-of date is today in the plan's timezone
  unless `QUILLON_AS_OF_DATE` is set. Set `QUILLON_DEADLINE_BOOST_ENABLED=false`
  to switch the boost off; it also stops by itself on 1 January.
  Blank opt-outs are held here until compliance rules on them
  (`QUILLON_HOLD_BLANK_OPT_OUT`), and members with no valid phone or already
  contacted that day are skipped. The response counts each group.
- **Tenant isolation.** Every table carries `tenant_id`; the bearer token
  resolves to a tenant and every query filters on it. One instance hosts many
  health plans.
- **Outcomes** are append-only and persisted; recording one advances the
  golden record's last-contact state and survives export replays.
  Send an `Idempotency-Key` header (or `contacted_at`) and a retry returns the
  saved outcome instead of adding a second one.
- **Logs** are structured JSON with **no member-identifying data** — tenant,
  run id, and counts only; a short hash (`m_…`) is used where a per-member
  breadcrumb is needed. Request logs record the route template, not the URL.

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
- Malformed records (missing `mbr_id`, or a wrongly typed or out-of-range field
  such as `risk_tier: "high"`) → dead-letter table; the run continues and
  reports a `rejected` count. If a rejected record says a known member is opted
  out or deceased, that is still applied.

## What I cut (140-minute budget)

- Real IdP/API-key auth (static token map; swap point is isolated).
- A worklist UI (brief says none); `/docs` + `/admin/status` suffice.
- DB migrations (Alembic) — `create_all` on startup; fine for SQLite.
- Pulling directly from the upstream paginated API with rate-limit/backoff;
  ingest takes the pages as a payload instead (the sample loader supplies
  them). The 5 req/s + `Retry-After` handling is described below.

## Queue limits

- A job is one transaction, and SQLite allows one writer. While a job runs,
  other writes (such as recording an outcome) wait, and fail after 30 seconds.
  Send one export page per job rather than a whole export.
- Fly stops the machine when it is idle. Queued jobs are kept and resume when
  the next request starts it.

## Scaling note (5M records / tenant)

The built-in queue already has the right semantics; at this size the broker,
workers and store change.

**Queue.** Move `ingest_jobs` to SQS or Kafka. A fetcher pages the upstream API
within its 5 req/s limit, honours `Retry-After`, and emits one message per
100-member page (50k messages per tenant). Stateless workers canonicalize and
upsert with `INSERT … ON CONFLICT`, since parallel workers would race on
today's read-then-write.

**Retries.** Delivery is at-least-once. That is safe because a redelivered
record hashes identically and writes nothing. Backoff with jitter and an
attempt cap carry over from the current worker.

**Poison messages.** A malformed record goes to `dead_letters` and the rest of
its page continues. A page that keeps failing goes to a dead-letter queue, with
an alert and a replay path, so it never blocks the stream.

**Backpressure.** Workers scale on queue lag, up to what the database can take.
Past a high-water mark the fetcher pauses. Per-tenant limits stop one large
plan from starving the others.

**Store.** SQLite gives up concurrent writes (one writer at a time), multiple
app instances, replication, point-in-time recovery and partitioning. Postgres
restores these: a unique index on `(tenant_id, mbr_id)`, a partial index on
`care_manager` for contactable members, and partitioning by tenant. Worklists
are scored in Python per request today; at this size the score would be stored
and indexed at ingest.

## AI-usage note

I built this with Claude Code (Anthropic). It wrote most of the code, tests and
docs, and ran most of the deployment.

- **Database: SQLite (over Postgres)**
  - Why: Quick to ship; persists across restarts.
  - Trade-off: One writer at a time.
- **Hosting: Fly.io (over Render, Railway)**
  - Why: Persistent disk keeps the SQLite file; Render's free disk is wiped.
- **Background queue: Database table + one worker (over Redis, SQS)**
  - Why: No extra infrastructure to run (`app/jobs.py`).
  - Trade-off: Lower throughput than a message broker.
- **Opt-out check: Decided at ingest and stored (over per request)**
  - Why: One rule in one place; unclear values count as opted out.
  - Trade-off: Only as fresh as the last export.
- **Outcome history: Top-level flag (over one per row)**
  - Why: An empty list had nowhere to show the flag.
- **Data ingestion: Client sends pages (over pulling from the plan's API)**
  - Why: Simpler to build and test; pulling is a documented cut.
