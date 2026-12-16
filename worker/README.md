# DCT telemetry collector

The public endpoint accepts a single JSON object at `POST /attempts`. SQL reporting stays in the operator's D1 account. Both the Worker and its report utility have zero runtime package dependencies.

## Local verification

Run these commands from `worker/` with Node 24+ and Wrangler 4.110+ on PATH.

```sh
node --test worker.test.mjs
wrangler d1 migrations apply DB --local
wrangler dev --local --ip 127.0.0.1 --port 8787
```

In a second terminal, configure a test installation to send to `http://127.0.0.1:8787/attempts`. Exercise a successful tracking read or write. During the open week confirm that sync sends nothing. After the UTC week closes, use the same consenting profile again and run `node report.mjs` in this directory to read the previous completed week. Pass a UTC Monday, such as `node report.mjs 2026-11-16`, to inspect a previous week. The report reads aggregate views. During the delivery window it marks the figures as partial and prints the exclusive UTC cutoff, 30 days after the report Monday. A missing, unexpired row after a failed insert remains retryable even across the UTC week boundary. The first table shows inclusive client counts, shares of all active consenting profiles, and mean active days among the profiles that used each client. The four exclusive groups add up to the total. CLI-only means a successful tracked operation with zero observed assistant days that week. The last table counts installation attempts separately by their starting week.

## Wire format and retention

Each write is JSON with exactly the following keys. An ID is a lowercase, hyphenless random UUIDv4. `week` is the UTC Monday of the original attempt or activity week.

```json
{"attempt":"11111111111141118111111111111111","client":"codex","stage":2,"week":"2026-11-16"}
```

```json
{"report":"22222222222242228222222222222222","week":"2026-11-16","cohort":"consecutive","claude_days":2,"codex_days":1}
```

A single attempt can progress through stages 1–3. A weekly report is shared by all clients of one DCT profile. Cohorts are `first`, `consecutive` and `returning`; day totals range from 0 to 7. Both report types become eligible at the following UTC Monday. A well-formed record for the still-open week gets 425 and Retry-After, including when the D1 clock trails the Worker. The client retries temporary 403/404 blocks up to the retention limit without following redirects. D1 accepts identical retries for an identifier; a different field value on an existing identifier gets 409. The attempt reports the highest stage observed before its week closed. Reports that expire before the next delivery opportunity are absent from operator totals. The cutoff applies to the reported Monday. The eligible window is day 7 inclusive through day 30 exclusive. A retry at or after day 30 is rejected, including in SQL if delivery crosses the boundary.

A daily UTC cron transaction merges expired rows into aggregate count buckets and drops the identifiers. The report reads recent and archived counts together. Check cron health: delayed execution delays physical cleanup of the live database. Cloudflare D1 Time Travel also retains recoverable database history for up to 7 days on Workers Free or 30 days on Workers Paid. Include that window in the operator's retention notice. [D1 backups and Time Travel](https://developers.cloudflare.com/d1/reference/time-travel/)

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

Confirm the target database in Wrangler's prompt. Expect no outstanding migrations after applying and the two views `installation_totals` and `weekly_usage`. Check the bindings in the dry-run output before executing the final command. Save the deployed version ID. In the dashboard check the custom hostname and the `0 0 * * *` scheduled trigger. Trigger changes can take several minutes to propagate. [Cron triggers](https://developers.cloudflare.com/workers/configuration/cron-triggers/)

### 5. Verify the public boundary and read the report

Use a read-only probe first. The following commands send no telemetry payload:

```sh
node -e 'fetch("https://stats.dctools.dev/attempts").then(r => console.log(r.status))'
node -e 'fetch("https://stats.dctools.dev/report").then(r => console.log(r.status))'
node report.mjs --remote
```

Expect **405** for GET on the ingestion path, **404** for the report path, and a private weekly table from the authenticated D1 command. Before enabling the default receiver, use one explicitly consenting pilot profile. Set `DCT_STATS_PILOT_ENDPOINT=https://stats.dctools.dev/attempts` for its CLI and MCP server, run `dct setup --quick --client codex --statistics` and exercise the real client. Use the client again after that UTC week ends. Compare the private report for the pilot week before and after delivery. Verify one inbound 204 with the actual Python transport and a successful acknowledgement in the client; the GET probes alone do not test Browser Integrity Check for the POST. Repeat sync and verify unchanged counts. The pilot contributes real data and can take a calendar week. Record the account, route, log and retention checks with the result, then explicitly release the client gate in `dct/integrations/stats_consent.py`. Until that decision, keep the public default prompt disabled. Use `dct install-stats off` when the pilot is over. To inspect another week use `node report.mjs --remote YYYY-MM-DD` with its UTC Monday. A 429 indicates throttling; a 503 calls for checking the D1 and limiter bindings and applied schema. Verify expiry after the scheduled run using an operator D1 read; expired live identifiers should reach zero while the historical weekly totals remain available.

### 6. Pause intake or roll back

For an ingestion incident, create a zone WAF custom rule scoped to the exact telemetry hostname and path, with **Block** as the action. Example expression: `(http.host eq "stats.dctools.dev" and http.request.uri.path eq "/attempts")`. Verify the rule with the read-only ingestion probe, then check that the private D1 report and retention schedule still run. Keep the block rule's details with the deployment version. Remove or disable it only after verifying the fix. If the account lacks a suitable WAF rule, remove the dedicated custom-domain binding in **Workers & Pages → your Worker → Settings → Domains & Routes** and confirm the public endpoint is unreachable. Leave the scheduled Worker and database in place so existing data can age out. [WAF custom rules](https://developers.cloudflare.com/waf/custom-rules/create-dashboard/)

For a code rollback use the Worker's **Deployments** history to select a known-good version compatible with the current D1 schema. Restoring Worker code does not revert D1 migrations. For a first deployment with no known-good prior version, pause intake. Recheck routing, bindings, private reporting and the cron after recovery.

### How much to trust the figures

Retries and out-of-order updates from the same report cannot multiply counts. Validation rejects impossible active-day counts, mismatched fields and expired weeks. The public endpoint cannot establish that an otherwise valid report came from a genuine DCT installation. Treat spikes and abrupt changes in client mix as signals to investigate. Compare the trend with independent distribution metrics before making a product decision. A secret bundled with the open-source client would not authenticate an installation. If a decision requires attributable counts, a separate closed pilot with individually issued, revocable credentials can support that purpose; label its results separately from these voluntary public estimates.
