# DCT telemetry collector

The public endpoint accepts a single JSON object at `POST /attempts`. SQL reporting stays in the operator's D1 account. Both the Worker and its report utility have zero runtime package dependencies.

## Local verification

Run these commands from `worker/` with Node 24+ and Wrangler 4.110+ on PATH.

```sh
node --test worker.test.mjs
wrangler d1 migrations apply DB --local
wrangler dev --local --ip 127.0.0.1 --port 8787
```

In a second terminal configure a fresh test installation to send to `http://127.0.0.1:8787/attempts`. Exercise a successful tracking operation. Inspect the current UTC week with `node report.mjs`, or pass the UTC Monday for another week. Results remain partial until day 30 from the start of the week. A second client first used after the daily update may appear on a later day.

The first table shows inclusive client counts, shares of all active consenting profiles, and mean active days among the profiles that used each client. The four exclusive groups add up to the total. CLI-only means a successful tracked operation with zero observed assistant days that week. The last table counts installation attempts separately by their starting week. “First measured week” is the first week under the current consent, not a new DCT user. A profile that opts in after an upgrade, re-enables sharing or changes receiver starts as first again, and re-enabling within a week adds a second weekly ID for that week.

## Wire format and retention

Each write is JSON with exactly the following keys. An ID is a lowercase, hyphenless random UUIDv4. `week` is the UTC Monday of the original attempt or activity week.

```json
{"attempt":"11111111111141118111111111111111","client":"codex","stage":2,"week":"2026-11-16"}
```

```json
{"report":"22222222222242228222222222222222","week":"2026-11-16","cohort":"consecutive","claude_days":2,"codex_days":1}
```

Hybrid clients send `X-DCT-Delivery: hybrid-1` on every POST. Forward this header unchanged through any proxy. It selects a protocol and does not authenticate the caller. Requests with a missing or unknown delivery header receive HTTP 400. This prevents a client with the old consent from writing to the hybrid tables.

With consent, a new setup attempt can advance through stages 1–3 for 7 days (168 hours) from setup start. The client enforces this interval locally, retaining the original attempt ID and UTC start week across a Monday boundary. The receiver has no exact start timestamp. It can accept a delayed update within the existing 30-day delivery window. Installation totals therefore belong to the start week even when the first task counts as activity in the next week. The first successful activity each week immediately schedules the weekly report, including returns. A profile counts active days locally across clients. Each weekly ID can carry one fresh update per UTC day. Retries reuse the ID. Reports can arrive out of order. D1 takes the maximum of each count or stage without adding installations. Week and cohort or client cannot change for an ID (409). Counts are bounded by elapsed days and at most seven. To tolerate a client clock that crosses midnight UTC early, a well-formed record whose week starts less than 24 hours ahead, or whose active-day count is one above the elapsed days, receives 425 with `Retry-After: 60` and is not stored. Larger differences receive 400. A lagging database clock can also return 425. Eligible reports expire 30 days after the start of their UTC week.

The 30-day delivery cutoff and the 180-day retention cutoff both start at midnight UTC on the report Monday. Daily cleanup replaces individual rows with weekly totals after 180 days. This allows the operator to check and recalculate affected weeks after a reporting error spanning releases. Reports contain no client software version. Weekly totals remain indefinitely for year-over-year comparisons, without report IDs or joint activity-day combinations. Small groups can still be revealing. Keep reports private and reassess necessity and identifiability before rollout and at the four-week review.

For a new database apply all migrations in order. For an existing private pilot, apply `0002_hybrid.sql` first if needed. Verify the four original tables are empty, deploy the hybrid-only Worker, then apply `0003_retire_pilot.sql`. This last migration refuses to drop nonempty tables, even if they contain only aggregate counts. If it refuses, stop and check the existing retention commitments. Never restore a Worker that queries the retired tables after this migration. A delayed job delays physical deletion. D1 recovery history is separate from application retention. See [D1 backups and Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/).

## Production boundary

Use a dedicated D1 database. Replace the all-zero local database ID with its real binding in the production configuration, reserve two account-unique rate-limit namespace IDs, and explicitly configure the intended HTTPS route. The checked-in configuration disables workers.dev, preview URLs and Worker observability. Apply the migration to the selected database and verify the UTC cron trigger as part of the separate production rollout. The report's `--remote` flag uses Wrangler's authenticated D1 access. Restrict that credential to the reporting operator and the smallest available D1 read scope. Individual request and SQL views are unavailable over the public route.

The handler admits JSON POSTs only, consumes at most 512 bytes of body into its buffer and accepts only the documented fields and ranges. D1 uses parameterized statements. Cloudflare's source IP is used as a transient limiter key. DCT application logs and D1 records omit it. The binding applies a second shared ceiling per location. Missing or failed limiter/database bindings yield a closed ingestion path. Limiters are approximate and enforced per location. Public consent reports are self-reported: rate limiting constrains volume but cannot establish that each weekly identifier represents a distinct genuine installation. [Cloudflare rate-limit semantics](https://developers.cloudflare.com/workers/runtime-apis/bindings/rate-limit/)

Before enabling the public endpoint, inspect account and zone request logs, Logpush, security analytics, IP retention, billing alerts and the expected ingestion volume. TLS and the Cloudflare edge necessarily process connection metadata. Production rollout and account configuration are separate from local acceptance. [Workers Logs](https://developers.cloudflare.com/workers/observability/logs/workers-logs/)

## Operator runbook for the first public deployment

The steps below assume a dedicated hostname, an active zone in the intended Cloudflare account, and an authorized production rollout. Run the local rehearsal first. The checked-in all-zero D1 identifier is a local placeholder. Keep the production copy outside the source checkout so account-specific values cannot accidentally enter a release.

### 1. Rehearse locally and prepare the deployment directory

From the DCT repository root, copy the four deployment inputs into a **new** private operator directory. Keep this directory for upgrades and reporting. Replace the example path if needed.

```sh
deploy_dir="$HOME/dct-stats-production"
mkdir -m 700 "$deploy_dir" &&
  cp -R worker/worker.mjs worker/report.mjs worker/migrations worker/wrangler.jsonc "$deploy_dir/"
cd "$deploy_dir"
npm install --no-save --package-lock=false wrangler@4.110.0
export PATH="$PWD/node_modules/.bin:$PATH"
wrangler --version
wrangler d1 migrations apply DB --local
node report.mjs
wrangler deploy --dry-run --outdir ./bundle-preview
```

Expect an empty local report, a bundled module and bindings named `DB`, `SOURCE_RATE` and `LOCATION_RATE`. The dry run does not create the remote database, custom domain or Worker. For a full rehearsal use the localhost procedure above with a temporary DCT profile. Keep real installation/usage numbers separate from local fixtures.

### 2. Select the account and create the production D1 database

From that operator directory:

```sh
wrangler login
wrangler whoami
wrangler d1 list
```

Check the account ID against the account holding the intended zone. For multiple accounts explicitly set `CLOUDFLARE_ACCOUNT_ID` to that value. Use separate credentials for deployment and reading reports; the report operator needs D1 read access. For automation, load a scoped API token from the operator's secret store. The DCT client and the public Worker require no reporting token. Inspect existing databases before creating one. On first provisioning only:

```sh
wrangler d1 create dct-install-stats --update-config=false
```

Copy the returned database UUID into the existing `d1_databases[0].database_id` in the private `wrangler.jsonc`. Keep the binding name `DB` and `migrations_dir` unchanged. If resuming an interrupted rollout, confirm the existing database's identity and migrations before continuing. [Wrangler D1 commands](https://developers.cloudflare.com/d1/wrangler-commands/)

### 3. Configure the hostname, limits and privacy settings

In the private configuration add the following top-level field, using the hostname shown by your DCT consent screen. For a self-hosted installation use your own domain and the same URL in `--stats-endpoint`.

```json
"routes": [
  { "pattern": "stats.dctools.dev", "custom_domain": true }
]
```

In Cloudflare DNS and **Workers & Pages → Domains & Routes**, check that the hostname is free. A custom domain makes the Worker the origin; Cloudflare provisions DNS and a certificate. Reserve two rate-limit namespace IDs distinct from other bindings in the account, then replace the sample IDs if necessary. The shipped settings allow 60 requests per source and 600 shared requests per Cloudflare location in 60 seconds. Keep `workers_dev: false`, `preview_urls: false`, `observability.enabled: false` and the daily UTC cron. Review zone access logs, security events, Logpush destinations, D1 recovery retention and billing alerts in the selected account before enabling public writes. Record the recovery window for that plan in the operator's privacy notice. [Custom domains](https://developers.cloudflare.com/workers/configuration/routing/custom-domains/) · [Rate limiting](https://developers.cloudflare.com/workers/runtime-apis/bindings/rate-limit/) · [D1 Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/)

### 4. Apply the schema, then publish

```sh
wrangler d1 migrations list DB --remote
wrangler d1 migrations apply DB --remote
wrangler d1 migrations list DB --remote
wrangler d1 execute DB --remote --command "SELECT name FROM sqlite_master WHERE type='view' ORDER BY name"
wrangler deploy --dry-run --outdir ./bundle-preview
wrangler deploy
```

Confirm the target database in Wrangler's prompt. Expect no outstanding migrations after applying and the three views `hybrid_installation_totals`, `hybrid_live_usage` and `hybrid_weekly_usage`. Check the bindings in the dry-run output before executing the final command. Save the deployed version ID. In the dashboard check the custom hostname and the `0 0 * * *` scheduled trigger. Trigger changes can take several minutes to propagate. [Cron triggers](https://developers.cloudflare.com/workers/configuration/cron-triggers/)

### 5. Verify the public boundary and read the report

Use a read-only probe first. The following commands send no telemetry payload:

```sh
node -e 'fetch("https://stats.dctools.dev/attempts").then(r => console.log(r.status))'
node -e 'fetch("https://stats.dctools.dev/report").then(r => console.log(r.status))'
node report.mjs --remote
```

Expect **405** for GET on the ingestion path, **404** for the report path, and a private weekly table from the authenticated D1 command. Before publication, verify the release candidate with a fresh consenting profile and no `DCT_STATS_PILOT_ENDPOINT` override. Run `dct setup --quick --client codex` and exercise the real client. Keep the pilot installation and its pending queue separate from the public build. Switching consent scopes can discard that queue on renewal. Compare the private report before and after the first task, then again on the next active UTC day. After release, check the retained pilot over a real UTC week boundary. Verify the closed week with its original report ID, then check the new cohort and ID on first activity in the next week. Verify one inbound 204 with the actual Python transport and a successful acknowledgement in the client; the GET probes alone do not test Browser Integrity Check for the POST. Repeat sync and verify unchanged counts. Record the route, log and retention checks and the operator’s confirmation before publication. Verify automated week-boundary coverage before release. Keep private pilot traffic out of public totals. Use `dct install-stats off` when the pilot is over. To inspect another week use `node report.mjs --remote YYYY-MM-DD` with its UTC Monday. A 429 indicates throttling; a 503 calls for checking the D1 and limiter bindings and applied schema. Verify expiry after the scheduled run using an operator D1 read; expired live identifiers should reach zero while the historical weekly totals remain available.

### 6. Pause intake or roll back

For an ingestion incident, create a zone WAF custom rule scoped to the exact telemetry hostname and path, with **Block** as the action. Example expression: `(http.host eq "stats.dctools.dev" and http.request.uri.path eq "/attempts")`. Verify the rule with the read-only ingestion probe, then check that the private D1 report and retention schedule still run. Keep the block rule's details with the deployment version. Remove or disable it only after verifying the fix. If the account lacks a suitable WAF rule, remove the dedicated custom-domain binding in **Workers & Pages → your Worker → Settings → Domains & Routes** and confirm the public endpoint is unreachable. Leave the scheduled Worker and database in place so existing data can age out. [WAF custom rules](https://developers.cloudflare.com/waf/custom-rules/create-dashboard/)

For a code rollback use the Worker's **Deployments** history to select a known-good version compatible with the current D1 schema. Restoring Worker code does not revert D1 migrations. For a first deployment with no known-good prior version, pause intake. Recheck routing, bindings, private reporting and the cron after recovery.

### How much to trust the figures

Retries and out-of-order updates from the same report cannot multiply counts. Validation rejects impossible active-day counts, mismatched fields and expired weeks. The public endpoint cannot establish that an otherwise valid report came from a genuine DCT installation. Treat spikes and abrupt changes in client mix as signals to investigate. Compare the trend with independent distribution metrics before making a product decision. A secret bundled with the open-source client would not authenticate an installation. If a decision requires attributable counts, a separate closed pilot with individually issued, revocable credentials can support that purpose; label its results separately from these voluntary public estimates.
