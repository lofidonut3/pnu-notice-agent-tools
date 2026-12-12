# PNU Notice Agent Tools

Live app: https://lofidonut3.github.io/pnu-notice-agent-tools/

The web app lets each signed-in user create, edit, pause, and inspect natural-
language PNU notice watches. New requests are compiled by the hosted worker and
stored as versioned watch profiles for the existing feed pipeline.

PNU Notice Agent Tools is a local CLI package for consuming
[`pnu-public-notice-feed`](https://github.com/lofidonut3/pnu-public-notice-feed)
`events.json`, scanning it against compiled watch profiles, queueing candidate
notices for an agent, and materializing selected official notice materials.

It is not a real-time notification server and it does not crawl PNU websites
for feed generation. When run by cron, an agent runtime, or another automation
process, `check` reads `events.json`, selects only events after the local cursor,
and prints a JSON batch to stdout. If there are no new events, it exits quietly.
When an agent needs official materials for one selected notice, `resolve` can
fetch the official detail page and requested attachments into a local cache.
The `scan` command compares checked events with precompiled watch profiles
before an agent is invoked.

`run-watch-cycle` is the hosted-worker entry point. It scans the durable feed
cursor, processes queued candidates, resolves relevant official materials,
reuses each stored compiled intent, queues matched email in a durable outbox,
and retries due outbox deliveries.

This project and `pnu-public-notice-feed` are unofficial projects. They are not
operated by Pusan National University.

## Role

```text
pnu-public-notice-feed
  -> publishes public notice metadata as events.json

pnu-notice-agent-tools
  -> check prints only events after the local cursor
  -> scan matches new events against stored watch profiles before waking an agent
  -> check enriches compact events from monthly archive metadata
  -> check collapses same-notice duplicate groups
  -> queues matched candidates durably in local SQLite state
  -> resolve can materialize one selected notice's official page and attachments locally
  -> optionally compiles watch requests and performs grounded final analysis with Gemini or NVIDIA
  -> parses text, PDF, XLSX, CSV, ZIP, and HWP when the optional readers are available
  -> transcribes image-only pages with the configured multimodal endpoint
  -> does not persist or mirror full notice bodies or attachment contents
  -> can optionally send matched plain-text results through operator-provided SMTP

AI agent / automation
  -> compiles natural-language watch requests into watch profiles
  -> invokes the candidate gate before waking expensive reader/model steps
  -> asks this tool to fetch official notice materials when needed
  -> reads fetched materials directly or through a separate reader skill
```

The goal is to let deterministic code reduce the feed to a small event batch
before an agent or automation step handles it.

## Intended UX Flow

```text
1. A scheduler or lightweight wrapper runs `pnu-notice scan`.
2. If stdout is empty, no candidate needs agent work and the run stops.
3. If candidates are printed, the wrapper invokes the agent.
4. The agent runs `pnu-notice resolve --candidate-id ...` for selected notices.
5. `resolve` saves the official detail page and requested attachments locally.
6. A model or separate reader skill reads the local materials when needed.
7. After successful handling, the agent runs `pnu-notice candidate complete`.
```

The deterministic scan and candidate gate remain LLM-free. Optional commands
can compile a natural-language request once, extract selected candidate
materials, call the configured hosted chat/embedding endpoints for grounded final
judgment, and send matched results through SMTP.

`events.json` events are compact routing records. By default, this helper follows
each event's `archive_file` and `archive_item_id` fields to enrich the output
with preview text, attachment metadata, and content access metadata from the
public monthly archive.

The resolver direction is documented in
[docs/content-resolver-decision.md](docs/content-resolver-decision.md). In
short: `check` stays simple, while `resolve` should become an on-demand
materials fetcher. It should fetch the official detail page and selected
attachments into a local cache, then print a manifest with paths, source URLs,
sizes, hashes, media types, and fetch statuses. Reading HWP/PDF/XLSX/HWPX
contents belongs in a separate reader skill or agent workflow.

The candidate gate direction is documented in
[docs/watch-profile-matcher-decision.md](docs/watch-profile-matcher-decision.md).
In short: natural-language watch requests should be compiled into deterministic
watch profiles when they are created or edited. Cron runs should use those
profiles to cheaply decide whether any checked event deserves agent attention.

The local state direction is documented in
[docs/local-alerting-state-decision.md](docs/local-alerting-state-decision.md).
In short: `scan` keeps a scan cursor and durable candidate queue in local
SQLite state, so unrelated notices stay quiet while matched candidates survive
until resolve, reading, and notification handling completes.

The optional cloud analysis direction is documented in
[docs/jules-cloud-analysis-decision.md](docs/jules-cloud-analysis-decision.md).
In short: a hosted watch gate may call Jules as an optional cloud worker for
selected candidate notices, but Jules should not own scheduling, state, feed
matching, or email delivery.

The Gemini subscription-based cloud-agent direction is documented in
[docs/gemini-scheduled-action-queue-decision.md](docs/gemini-scheduled-action-queue-decision.md).
In short: a user may create one Gemini Scheduled Action that reads hidden Gmail
queue emails from the hosted watch gate, uses the user's Gemini subscription for
final relevance analysis, and reports only truly relevant notices through
Gemini.

The lower-friction Gemini public-feed direction is documented in
[docs/gemini-public-feed-decision.md](docs/gemini-public-feed-decision.md).
In short: a shared setup Gem can collect the user's watch request and create one
Gemini Scheduled Action, while the public feed exposes Gemini-friendly latest
and evidence pages that Gemini can read without Antigravity, API keys, or
hosted per-user watch state.

The lower-level `check` and `match` commands remain useful for debugging and
composition.

## Scan Runtime Flow

Store a compiled watch profile:

```bash
python3 run.py profile upsert --profile-json watch.json
```

The course-cancellation example discussed during design is ready to register:

```bash
python3 run.py profile upsert \
  --profile-json examples/watches/summer-2026-database-001-cancelled.json \
  --db "$PNU_DATABASE_URL"
```

Run the quiet cron-facing scan:

```bash
python3 run.py scan
```

If no candidate matches, stdout is empty and the scan cursor still advances.
If candidates match, stdout contains a `pnu_notice_candidates` payload and the
candidates are stored in the local SQLite queue.

Inspect local state:

```bash
python3 run.py status --pretty
python3 run.py candidate list --status pending --pretty
```

Resolve and complete a candidate:

```bash
python3 run.py resolve --candidate-id cand_... --download-attachments --pretty
python3 run.py candidate complete --candidate-id cand_... --result-json result.json
```

## Run

```bash
python3 run.py
```

Run one complete watch cycle with local SQLite state:

```bash
python3 run.py run-watch-cycle \
  --db .pnu-notice-state.sqlite3 \
  --email-to student@example.com \
  --no-send --pretty
```

`--no-send` leaves matched notifications in the outbox. Remove it after the
`PNU_SMTP_*` variables are configured.

## Hosted Watch Runtime

The workflow at `.github/workflows/process-feed-events.yml` runs on:

- scheduled polling at minutes 17 and 47, using the public feed without cross-repository credentials;
- manual `workflow_dispatch` for bootstrap and diagnostics.

GitHub-hosted runners are ephemeral, so hosted execution must use Postgres rather
than the default local SQLite file. Create a Supabase project, copy its Postgres
connection URI with TLS enabled, and configure these repository secrets:

| Secret | Purpose |
| --- | --- |
| `PNU_DATABASE_URL` | Supabase Postgres connection URI |
| `GEMINI_API_KEY` | Default watch compilation and final analysis provider |
| `NVIDIA_API_KEY` | Optional NVIDIA fallback provider |
| `PNU_EMAIL_TO` | Default recipient when a profile has no `delivery.email_to` |
| `PNU_SMTP_HOST` | SMTP server |
| `PNU_SMTP_FROM` | Sender address |
| `PNU_SMTP_USERNAME` | Optional SMTP username |
| `PNU_SMTP_PASSWORD` | Optional SMTP password |

Optional repository variables are `PNU_AI_PROVIDER` (default `gemini`),
`GEMINI_CHAT_MODEL` and `NVIDIA_CHAT_MODEL` (provider model overrides),
`PNU_SMTP_PORT` (default `587`), and `PNU_SMTP_STARTTLS` (default `true`).
The worker creates and migrates its tables
on connection. The database role therefore needs schema/table creation and normal
read/write privileges.

To check SMTP from the hosted runner, open the **Test SMTP delivery** workflow
and select `connectivity_only`. It verifies STARTTLS, login, and the configured
sender and recipient, then resets the transaction. The default manual run sends
a test email to the configured recipient.

Each `scan` and `run-watch-cycle` invocation writes a durable row to the `runs`
table. `python3 run.py status --db "$PNU_DATABASE_URL" --pretty` reports run counts
by outcome and the latest run, including warnings and event/candidate counts. This
record remains available when an uncaught runtime error occurs after database
initialization.

The first scheduled or dispatched run establishes a baseline cursor and does not
analyze historical events. Use manual `workflow_dispatch` with
`include_baseline=true` only when intentionally backfilling the current event
window.

No cross-repository dispatch credential is required. The persisted Postgres cursor
and monthly archives recover events missed while processing was stopped. If archive
recovery fails, the cursor stays unchanged so a later retry can recover the full gap.
Do not reset the cursor or use `include_baseline=true` during normal recovery.

Manual runs support `no_send=true` for processing without SMTP, plus bounded
`process_limit` and `send_limit` choices for recovery checks. Hosted output contains
only operational summaries; profiles, recipients, message contents and raw provider
errors stay out of Actions logs. Missing runtime configuration or processing errors
fail the run instead of producing a successful skip.

Worker serialization is scoped to the processing job. This keeps job creation and
runner state observable even while work waits for the previous worker to finish;
both workers still prevent concurrent processing within their own job group.

GitHub schedules are best effort, so these settings are not an exact 30-minute
delivery guarantee. Public repositories can also have scheduled workflows disabled
after 60 days without repository activity. The health workflow records a real,
privacy-safe daily observation in `ops/runtime-health.json` (and earlier when incident
state changes), keeping operations inspectable and the repository active. If the
entire scheduler stops, re-enable the workflows from Actions and investigate the gap;
the in-repository monitor is not an independent external availability guarantee.

The Supabase schedule backstop checks collection and email processing independently
every five minutes. It uses GitHub's existing dispatch endpoints when a workflow
has no recent success or active run. GitHub's own schedules remain available.
The migration installs both jobs disabled so preview environments do not dispatch
production workflows. Before enabling the two jobs in production, store a
fine-grained GitHub token named `pnu_actions_scheduler_token` in Supabase Vault.
Limit it to the feed and consumer repositories with Actions read and write access.
After replacing an expired or rejected token, confirm that the jobs resume.

Operators can inspect `pnu_ops.actions_schedule_state` for the most recent check,
HTTP status, dispatch attempt and accepted run ID, then open that run in GitHub.
Check `cron.job_run_details` for actual timer executions. Run
`select pnu_ops.check_actions_schedule('feed', true);` (or `'email'`) to check
readiness without dispatching. Pause either job from the Supabase Cron dashboard.

Use the manual `Verify configured AI runtime` workflow to test existing provider
credentials against the configured model, or explicitly probe a documented Gemini
replacement before changing the production variable. It makes one attempt per
operation with a synthetic prompt and no user content. The Gemini 3.8 adapter uses
its documented `low` thinking level; older supported model behavior is retained.

The NVIDIA default is `minimaxai/minimax-m3.1-flash`, the registered multimodal
successor to the retired M3 endpoint. The 2026-11-09 recovery probe verified actual
red-image recognition, structured JSON and `nvidia/nemotron-3-embed-1b` embeddings
with the existing configured credential before selecting it for hosted processing.

## Web App

`web/` contains the PNU Watch React application. Users authenticate by email and
manage only their own rows in Supabase `watch_requests`; row-level security and
column grants prevent browser access to internal profiles, candidates, runtime
state, and delivery records.

The lightweight `Process web watch requests` workflow compiles pending requests
into internal watch profiles and synchronizes pause/resume changes. It runs every
ten minutes, on manual dispatch, and on the `pnu-watch-requested` repository
dispatch event. The browser requests that event through an authenticated Edge
Function after create, edit, pause, and resume actions; the schedule recovers any
missed dispatch. The normal notice-processing workflow continues to own matching,
analysis, and email delivery.

The dashboard also shows each user's latest alert decisions and delivery states.
Only compact facts and evidence locations are exposed to the browser. Full extracted
documents, internal candidates, incidents, and delivery internals remain private.
Database guards require the recipient to match the signed-in account, limit each
account to ten enabled watches, and rate-limit repeated compilation requests.

The `Monitor PNU Watch health` workflow runs hourly and checks feed freshness,
worker freshness, degraded runs, failed requests, and exhausted delivery retries.
It maintains the dashboard health indicator, returns a failing check for unhealthy
or degraded runtime state, and records the daily operational snapshot. The hosted
monitor retains `--no-send`; resuming matched notice emails does not enable incident
email notifications. Run the same check locally
with:

```bash
python3 run.py monitor-service \
  --db "$PNU_DATABASE_URL" \
  --operator-email "$PNU_EMAIL_TO" \
  --pretty
```

Run the website locally:

```bash
cd web
npm ci
npm run dev
```

The `Deploy PNU Watch web` workflow publishes the production build to GitHub
Pages after changes under `web/` reach `main`.

On the first run, the helper stores the current latest event as a baseline and
does not print old events. Later runs print JSON only when new events are
available.

Default feed URL:

```text
https://lofidonut3.github.io/pnu-public-notice-feed/events.json
```

Use a local feed file:

```bash
python3 run.py \
  --events-url file:///path/to/pnu-public-notice-feed/public/events.json \
  --pretty
```

Print the current event window even on the first run:

```bash
python3 run.py check --include-baseline --limit 3 --pretty
```

## Output

If there are no new events, stdout is empty and the exit code is `0`.

If there are new events or cursor warnings, stdout contains a JSON payload:

```json
{
  "type": "pnu_feed_events",
  "events_url": "https://lofidonut3.github.io/pnu-public-notice-feed/events.json",
  "checked_at": "2026-06-05T13:30:00+09:00",
  "feed_generated_at": "2026-06-05T13:17:37+09:00",
  "feed_latest_event_id": "new-event-id",
  "cursor_status": "event_id",
  "warnings": [],
  "previous_cursor": {
    "last_seen_event_id": "previous-event-id",
    "last_seen_at": "2026-06-05T12:00:00+09:00"
  },
  "next_cursor": {
    "last_seen_event_id": "new-event-id",
    "last_seen_at": "2026-06-05T12:25:11+09:00"
  },
  "new_event_count": 1,
  "filtered_event_count": 1,
  "selected_event_count": 1,
  "dedupe_enabled": true,
  "suppressed_duplicate_count": 0,
  "archive_enrichment_enabled": true,
  "events": [
    {
      "event_id": "new-event-id",
      "event_type": "added",
      "notice_id": "pnu-main-notice:1500000",
      "source_id": "pnu-main-notice",
      "source_name": "PNU main notice",
      "source_category": "university_notice",
      "topics": ["academic"],
      "same_notice_group_id": null,
      "canonical_item_id": "pnu-main-notice:1500000",
      "is_canonical": true,
      "same_notice_source_ids": ["pnu-main-notice"],
      "title": "Notice title",
      "url": "https://www.pusan.ac.kr/...",
      "snippet": "Short preview text",
      "content_access": {
        "detail_url": "https://www.pusan.ac.kr/...",
        "requires_login": false,
        "content_mirrored": false,
        "attachments_mirrored": false
      },
      "attachments": [
        {
          "name": "attachment.pdf",
          "url": "https://www.pusan.ac.kr/...",
          "type": "pdf",
          "media_type": "application/pdf",
          "file_extension": "pdf"
        }
      ]
    }
  ]
}
```

By default, output events are compact records enriched with archive metadata.
To skip archive lookup and print only fields available in `events.json`:

```bash
python3 run.py check --no-archive --pretty
```

To print full event objects:

```bash
python3 run.py check --full --pretty
```

By default, same-notice duplicate groups are collapsed to one canonical event.
To print every matching event:

```bash
python3 run.py check --no-dedupe --pretty
```

## Resolve Official Materials

`resolve` outputs a materials manifest, not a parsed content bundle.

Resolve one selected event from a `pnu-notice check` payload:

```bash
python3 run.py resolve --event-json selected-event.json --pretty
```

Resolve the second event from a `check` payload that contains an `events` array:

```bash
python3 run.py resolve --event-json payload.json --event-index 1 --pretty
```

Resolve a direct official notice URL:

```bash
python3 run.py resolve --url "https://www.pusan.ac.kr/..." --pretty
```

Download original attachments as local materials when needed:

```bash
python3 run.py resolve --event-json selected-event.json --download-attachments --pretty
```

For notices with many attachments, resolve the detail page and manifest first,
then conservatively select files from the original watch request and attachment
names:

```bash
python3 run.py resolve \
  --event-json selected-event.json \
  --download-relevant-attachments \
  --watch-request "2026 여름계절수업에서 데이터베이스 001분반 폐강되면 알려줘" \
  --pretty
```

Use repeated `--attachment-index` flags when a caller or planner has already
selected exact manifest entries. Sets of three or fewer attachments are fetched
together; when filename evidence is inconclusive, relevant mode also falls back
to all attachments to avoid a silent false negative.

The target output is a JSON materials manifest:

```json
{
  "type": "pnu_notice_materials",
  "resolved_at": "2026-06-07T12:00:00+09:00",
  "notice": {
    "event_id": "event-id",
    "notice_id": "pnu-main-notice:1500000",
    "source_id": "pnu-main-notice",
    "title": "Notice title",
    "detail_url": "https://www.pusan.ac.kr/..."
  },
  "detail": {
    "url": "https://www.pusan.ac.kr/...",
    "local_path": ".pnu-notice-cache/materials/pnu-main-notice-1500000/detail.html",
    "media_type": "text/html",
    "bytes": 48291,
    "sha256": "...",
    "fetch_status": "ok",
    "text_preview": "Optional short visible text preview..."
  },
  "attachments": [
    {
      "index": 0,
      "name": "attachment.hwp",
      "url": "https://www.pusan.ac.kr/...",
      "local_path": ".pnu-notice-cache/materials/pnu-main-notice-1500000/attachments/00.hwp",
      "file_extension": "hwp",
      "media_type": "application/x-hwp",
      "bytes": 79360,
      "sha256": "...",
      "fetch_status": "ok"
    }
  ],
  "limits": {
    "max_file_bytes": 10000000,
    "max_total_bytes": 30000000
  },
  "warnings": []
}
```

`resolve` only fetches and records official local materials. The separate
`analyze` command consumes that manifest, extracts supported files, retrieves a
small evidence set, and asks the configured model for a citation-constrained
decision. When given only `--url`, `resolve` derives candidate attachment links
from the official detail page when possible.

## Optional Hosted AI Analysis

Install attachment readers and set a Gemini API key in the environment:

```bash
python3 -m pip install -e ".[analysis]"
export GEMINI_API_KEY="..."
```

Gemini is the default provider. NVIDIA remains available with
`--provider nvidia` and `NVIDIA_API_KEY`.

Compile and store a broad deterministic candidate profile:

```bash
python3 run.py profile compile \
  --watch-id summer-db-001 \
  --request "2026 여름계절수업에서 데이터베이스 001분반 폐강되면 알려줘" \
  --store --pretty
```

After `resolve --download-attachments`, analyze its manifest:

```bash
python3 run.py analyze \
  --request "2026 여름계절수업에서 데이터베이스 001분반 폐강되면 알려줘" \
  --materials-json materials.json --pretty
```

A compiled profile can be reused so the natural-language request is not compiled
again for every notice. Load the active revision directly from the SQLite store:

```bash
python3 run.py analyze \
  --watch-id summer-db-001 \
  --db .pnu-notice-state.sqlite3 \
  --materials-json materials.json --pretty
```

`--watch-profile-json watch-profile.json` remains available for file-based
pipelines, and `--revision` can select a non-active stored revision explicitly.

Extraction prefers native document text and tables, then local Tesseract OCR.
Only unresolved visual evidence selected from the request, compiled intent, and
available text is sent to the multimodal endpoint. The default visual limit is
eight pages and can be changed with `--max-visual-pages`.

Use `--dry-run` to inspect extracted evidence without an API call. Use
`--email-to` only after configuring `PNU_SMTP_HOST`, `PNU_SMTP_FROM`, and the
optional `PNU_SMTP_USERNAME`/`PNU_SMTP_PASSWORD` variables. The email contains
plain-text facts and source citations, not original attachments.

Run the six-case endpoint evaluation:

```bash
python3 scripts/evaluate_ai_flow.py --output evaluation/latest-report.json
```

Run the deterministic gate evaluation captured from the public feed on
2026-07-19:

```bash
python3 scripts/evaluate_watch_gate.py \
  --output evaluation/watch_gate_report.json
```

It contains 15 scholarship, dormitory, exchange, recruitment, internship,
outage, graduation, loan, and negative-control watch cases.

## Cursor Policy

The default `check` command does not advance the cursor after printing events.
This prevents event loss if a downstream agent or automation step fails after
receiving the batch.

After downstream handling succeeds, advance the cursor with `ack` using both
fields from `next_cursor`. A timestamp alone can be shared by multiple events.
If the exact ID is unavailable, timestamp recovery replays the boundary
timestamp. Deduplicate any already handled events by `event_id`.
Conditional requests can return an empty 304 response only after the stored
cursor reaches the fetched feed's head, so partial or unacknowledged batches
remain available on the next check.

When duplicate collapse is enabled, some duplicate events can be hidden from the
output. For that reason, it is safer to ack the payload's `next_cursor` values
instead of manually choosing the last printed event id.

```bash
python3 run.py ack \
  --event-id "$NEXT_CURSOR_EVENT_ID" \
  --seen-at "$NEXT_CURSOR_SEEN_AT"
```

For simple cron jobs where convenience matters more than explicit acking, use
`--advance`:

```bash
python3 run.py check --advance
```

## Cursor Status

- `no_cursor`: local state is empty. Without `--include-baseline`, the first run
  stores only the current feed baseline.
- `event_id`: `last_seen_event_id` was found in `events.json`; events after it
  were selected.
- `seen_at`: the event ID was unavailable. Events at or after `last_seen_at`
  were selected from the current window.
- `archive_event_id`: the exact cursor ID was found in the monthly archives.
- `archive_seen_at`: archive catch-up selected events at or after `last_seen_at`.
- `archive_stale_cursor`: the ID could not be resolved in the archive and no
  timestamp is available. Output can include already handled archived events.
- `archive_required`: the cursor may precede events in the recent window, but
  archive catch-up was disabled. The returned batch may be incomplete.
- `stale_cursor`: the event id was not found and `last_seen_at` is unavailable;
  output can include already handled events.

If archive catch-up fails, `check` returns an error and keeps the stored
cursor and HTTP cache intact so the same gap can be retried.

Disable archive catch-up and inspect only the current `events.json` window:

```bash
python3 run.py check --no-archive-catchup
```

## Filters

Include specific sources:

```bash
python3 run.py check --source pnu-main-notice --source pnu-onestop-scholarship
```

Include specific source categories:

```bash
python3 run.py check --source-category academic_unit_scholarship_notice
```

Include specific topic hints:

```bash
python3 run.py check --topic scholarship --topic contest
```

Include only new notice events:

```bash
python3 run.py check --event-type added
```

## State

Default state file:

```text
.pnu-notice-state.json
```

Use a custom state file:

```bash
python3 run.py check --state ~/.pnu-agent/pnu-notice-state.json
```

## Install Locally

```bash
python3 -m pip install -e .
pnu-notice check --pretty
```

The legacy `pnu-event-gate` command is kept as a compatibility alias.

## Test

```bash
python3 -m pip install -e ".[dev]"
python3 -m pytest -q
```
