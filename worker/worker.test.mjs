import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import worker, { archive, validRecord } from "./worker.mjs";
import { formatReport } from "./report.mjs";

const DAY = 86400000;
const now = new Date();
now.setUTCHours(0,0,0,0);
now.setUTCDate(now.getUTCDate() - (now.getUTCDay() + 6) % 7 - 7);
const week = now.toISOString().slice(0,10);
const activity = { report: "11111111111141118111111111111111", week, cohort: "first", claude_days: 1, codex_days: 0 };
const attempt = { attempt: activity.report, week, client: "claude", stage: 1 };

function environment(beforeRetirement = false) {
    const sql = new DatabaseSync(":memory:");
    sql.exec(readFileSync(new URL("./migrations/0001_usage.sql", import.meta.url), "utf8"));
    sql.exec(readFileSync(new URL("./migrations/0002_hybrid.sql", import.meta.url), "utf8"));
    if (!beforeRetirement) retire(sql);
    class Statement {
        constructor(query, params = []) { this.query = query; this.params = params; }
        bind(...params) { return new Statement(this.query, params); }
        first(column) { return sql.prepare(this.query).get(...this.params)[column]; }
        run() {
            const stmt = sql.prepare(this.query);
            const args = this.params;
            const result = this.query.includes("?1")
                ? stmt.run(Object.fromEntries(args.map((v,i) => [String(i+1),v])))
                : stmt.run(...args);
            return { meta: { changes: result.changes } };
        }
    }
    const DB = {
        prepare: query => new Statement(query),
        batch(statements) {
            sql.exec("BEGIN");
            try { for (const stmt of statements) stmt.run(); sql.exec("COMMIT"); }
            catch (err) { sql.exec("ROLLBACK"); throw err; }
        }
    };
    const allow = { limit: async () => ({ success: true }) };
    return { sql, DB, SOURCE_RATE: allow, LOCATION_RATE: allow };
}
function request(body, extra) {
    return new Request("https://collector.example/attempts", { method: "POST", headers: { "Content-Type":"application/json", "X-DCT-Delivery": "hybrid-1" },
        body: JSON.stringify(body), ...extra });
}

test("week window includes day 29 and excludes day 30 and future reports", () => {
    assert.ok(validRecord(activity, +now + 29 * 86400000));
    assert.ok(!validRecord(activity, +now + 30 * 86400000));
    assert.ok(!validRecord(activity, +now - 1));
    for (const days of [0, 7, 8]) {
        assert.equal(validRecord({...activity, codex_days: days}, +now + 7 * 86400000), days <= 7);
    }
    for (const row of [activity, attempt]) {
        assert.ok(validRecord(row, +now));
        assert.ok(validRecord(row, +now + 7 * 86400000));
    }
});

test("public surface accepts only bounded known records and requires both limiters", async () => {
    const env = environment();
    for (const row of [null, [], {...activity, path:"private"}, {...activity, codex_days:8},
        {...activity, report:activity.report+"\n"}, {...activity, claude_days:true}, {...attempt, stage:0}]) {
        assert.equal((await worker.fetch(request(row), env)).status, 400);
    }
    for (const headers of [{"Content-Type": "text/plain"},
                           {"Content-Type": "application/json", "Content-Encoding": "gzip"}]) {
        assert.equal((await worker.fetch(request(activity, { headers }), env)).status, 415);
    }
    const oversized = request(activity, { headers: {"Content-Type": "application/json", "Content-Length": "513"} });
    assert.equal((await worker.fetch(oversized, env)).status, 413);
    assert.equal((await worker.fetch(new Request("https://collector.example/attempts?q=1"), env)).status, 404);
    assert.equal((await worker.fetch(request("x".repeat(600)), env)).status, 413);
    assert.equal((await worker.fetch(new Request("https://collector.example/report"), env)).status, 404);
    const disallowed = await worker.fetch(new Request("https://collector.example/attempts"), env);
    assert.equal(disallowed.status, 405);
    assert.equal(disallowed.headers.get("Allow"), "POST");
    assert.equal(disallowed.headers.get("Cache-Control"), "no-store");
    assert.equal((await worker.fetch(request(activity), {...env, SOURCE_RATE:undefined})).status, 503);
    assert.equal((await worker.fetch(request(activity), {...env, LOCATION_RATE:undefined})).status, 503);
    assert.equal((await worker.fetch(request(activity), {...env, DB:undefined})).status, 503);
    assert.equal(env.sql.prepare("SELECT count(*) AS n FROM hybrid_activity").get().n, 0);
});

test("cumulative reports accept older retries, reject identity changes and survive rollup", async () => {
    const env = environment();
    const both = {...activity, codex_days:1};
    for (const row of [both, both,
            {...activity,report:"22222222222242228222222222222222",claude_days:0,cohort:"returning"},
            {...attempt,stage:3},{...attempt,stage:3}]) {
        assert.equal((await worker.fetch(request(row),env)).status,204);
    }
    assert.equal((await worker.fetch(request({...activity,cohort:"returning"}),env)).status,409);
    assert.equal((await worker.fetch(request({...attempt,client:"codex"}),env)).status,409);
    assert.equal((await worker.fetch(request(attempt),env)).status,204);
    assert.equal((await worker.fetch(request(activity),env)).status,204);
    const usage = {...env.sql.prepare("SELECT * FROM hybrid_weekly_usage").get()};
    const installations = {...env.sql.prepare("SELECT * FROM hybrid_installation_totals").get()};
    assert.deepEqual(usage, { week,active:2,claude:1,codex:1,claude_days:1,codex_days:1,
        only_claude:0,both:1,only_codex:0,only_cli:1,consecutive:0,first:1,returning_after_break:1 });
    assert.deepEqual(installations,{week,client:"claude",started:1,connected:1,first_item:1});
    await archive(env.DB,+now+179*86400000);
    assert.equal(env.sql.prepare("SELECT count(*) AS n FROM hybrid_attempts").get().n,1);
    for (let i=0;i<2;i++) await worker.scheduled({scheduledTime: +now+180*86400000}, env);
    for (const table of ["hybrid_activity","hybrid_attempts"]) {
        assert.equal(env.sql.prepare("SELECT count(*) AS n FROM " + table).get().n,0);
    }
    assert.deepEqual({...env.sql.prepare("SELECT * FROM hybrid_weekly_usage").get()},usage);
    assert.deepEqual({...env.sql.prepare("SELECT * FROM hybrid_installation_totals").get()},installations);
    assert.match(formatReport(week, usage,[installations]), /Claude Code\s+1\s+50.0%\s+1.0/);
    assert.match(formatReport(week, undefined, []),/Active consenting profiles: 0/);
});


test("active days cannot exceed elapsed days at either the edge or D1", async () => {
    for (let day=0; day<7; day++) {
        assert.ok(validRecord({...activity, codex_days: day+1}, +now + day*86400000));
        assert.ok(!validRecord({...activity, claude_days: day+2}, +now + day*86400000));
    }
    const env = environment();
    const db = {prepare(query) {
        return env.DB.prepare(query.replaceAll("date('now',", "date('" + week + "',"));
    }};
    const response = await worker.fetch(request({...activity, claude_days:2}), {...env, DB:db});
    assert.equal(response.status,425);
    assert.equal(response.headers.get("Retry-After"), "60");
    assert.equal(env.sql.prepare("SELECT count(*) AS n FROM hybrid_activity").get().n,0);
});

// Only the edge clock is fixed. D1 keeps real time, which is already past `week`,
// so a record the edge admits too early would be stored and answered with 204.
function edgeAt(t) {
    t.mock.timers.enable({apis: ["Date"], now: +now});
    const env = environment();
    const edge = {queries: 0, async send(row, clock) {
        t.mock.timers.setTime(clock);
        const DB = {prepare(query) { edge.queries++; return env.DB.prepare(query); }};
        return worker.fetch(request(row), {...env, DB});
    }};
    return edge;
}

for (const [name, row, early, due] of [
    ["an attempt 5 seconds before its week", attempt, +now - 5000, +now],
    ["an attempt 1 ms less than a day before its week", attempt, +now - DAY + 1, +now],
    ["CLI-only activity 5 seconds before its week", {...activity, claude_days: 0}, +now - 5000, +now],
    ["a first active day 1 ms before its week", activity, +now - 1, +now],
    ["a second Claude Code day 5 seconds early", {...activity, claude_days: 2}, +now + DAY - 5000, +now + DAY],
    ["a second Codex day 1 ms early", {...activity, claude_days: 0, codex_days: 2}, +now + DAY - 1, +now + DAY],
    ["a seventh day in both clients 1 ms early", {...activity, claude_days: 7, codex_days: 7},
        +now + 6 * DAY - 1, +now + 6 * DAY]
]) {
    test("a fast client clock defers without reaching D1: " + name, async t => {
        const edge = edgeAt(t);
        const deferred = await edge.send(row, early);
        assert.equal(deferred.status, 425);
        assert.equal(deferred.headers.get("Retry-After"), "60");
        assert.equal(edge.queries, 0);
        assert.equal((await edge.send(row, due)).status, 204);
    });
}

for (const [name, row, clock] of [
    ["an attempt exactly 24 hours before its week", attempt, +now - DAY],
    ["CLI-only activity exactly 24 hours before its week", {...activity, claude_days: 0}, +now - DAY],
    ["Claude Code days 2 above elapsed", {...activity, claude_days: 3}, +now],
    ["Codex days 2 above elapsed", {...activity, claude_days: 0, codex_days: 3}, +now + DAY - 1],
    ["one client 1 above and the other 2 above elapsed", {...activity, claude_days: 2, codex_days: 3}, +now],
    ["2 active days before the week starts", {...activity, claude_days: 2}, +now - 5000],
    ["an attempt at the 30-day cutoff", attempt, +now + 30 * DAY],
    ["activity at the 30-day cutoff", activity, +now + 30 * DAY],
    ["an unknown stage before the week starts", {...attempt, stage: 0}, +now - 5000],
    ["an extra field before the week starts", {...attempt, path: "private"}, +now - 5000],
    ["an eighth day on the seventh day", {...activity, claude_days: 8}, +now + 6 * DAY]
]) {
    test("clock tolerance does not extend to " + name, async t => {
        const edge = edgeAt(t);
        const refused = await edge.send(row, clock);
        assert.equal(refused.status, 400);
        assert.equal(refused.headers.get("Retry-After"), null);
        assert.equal(edge.queries, 0);
    });
}

test("rate limits use distinct source and location keys before any write", async () => {
    for (const blocked of ["SOURCE_RATE", "LOCATION_RATE"]) {
        const env = environment();
        const calls = [];
        for (const name of ["SOURCE_RATE", "LOCATION_RATE"]) {
            env[name] = {limit({key}) {
                calls.push([name, key]);
                return {success: name !== blocked};
            }};
        }
        const headers = {"Content-Type": "application/json", "CF-Connecting-IP": "192.0.2.1"};
        const response = await worker.fetch(request(attempt, {headers}), env);
        assert.equal(response.status, 429);
        assert.equal(response.headers.get("Retry-After"), "60");
        assert.equal(response.headers.get("Cache-Control"), "no-store");
        const expected = [["SOURCE_RATE", "192.0.2.1"]];
        if (blocked === "LOCATION_RATE") expected.push(["LOCATION_RATE", "ingestion"]);
        assert.deepEqual(calls, expected);
        assert.equal(env.sql.prepare("SELECT count(*) AS n FROM hybrid_attempts").get().n, 0);
    }
});

test("D1 rejects a report exactly 30 days old even if the edge still accepts it", async () => {
    for (const age of [29, 30]) {
        const env = environment();
        const date = new Date(+now + age * 86400000).toISOString().slice(0, 10);
        const db = {prepare(query) {
            return env.DB.prepare(query.replaceAll("date('now',", "date('" + date + "',"));
        }};
        for (const row of [activity, attempt]) {
            const response = await worker.fetch(request(row), {...env, DB: db});
            assert.equal(response.status, age === 30 ? 409 : 204);
        }
        for (const table of ["hybrid_attempts", "hybrid_activity"]) {
            assert.equal(env.sql.prepare("SELECT count(*) AS n FROM " + table).get().n, Number(age === 29));
        }
    }
});

test("a Monday rollover after the failed insert cannot retire a missing report", async () => {
    const env = environment();
    const past = new Date(+now - 86400000).toISOString().slice(0, 10);
    const monday = new Date(+now).toISOString().slice(0, 10);
    const DB = {prepare(query) {
        const date = query.startsWith("INSERT") ? past : monday;
        return env.DB.prepare(query.replaceAll("date('now',", "date('" + date + "',"));
    }};
    for (const row of [attempt, activity]) {
        const response = await worker.fetch(request(row), {...env, DB});
        assert.equal(response.status, 425);
        assert.equal(response.headers.get("Retry-After"), "60");
        assert.equal((await worker.fetch(request(row), env)).status, 204);
    }
});

test("operator reports mark partial weeks up to the exact UTC cutoff", () => {
    const cutoff = +now + 30 * 86400000;
    const partial = formatReport(week, undefined, [], cutoff - 1);
    assert.match(partial, /Partial data/);
    assert.ok(partial.includes(new Date(cutoff).toISOString()));
    assert.doesNotMatch(formatReport(week, undefined, [], cutoff), /Partial data/);
});

test("operator reports count usage in profiles and setup in installation attempts", async () => {
    const env = environment();
    assert.equal((await worker.fetch(request({...activity, codex_days: 1}), env)).status, 204);
    for (const [id, client] of [["2", "claude"], ["3", "claude"], ["4", "codex"]]) {
        const row = {...attempt, attempt: attempt.attempt.slice(0, -1) + id, client};
        assert.equal((await worker.fetch(request(row), env)).status, 204);
    }
    const usage = env.sql.prepare("SELECT * FROM hybrid_weekly_usage").get();
    const attempts = env.sql.prepare("SELECT * FROM hybrid_installation_totals").all();
    const [usageReport, attemptReport] = formatReport(week, usage, attempts).split("Installation attempts");
    assert.match(usageReport, /Active consenting profiles: 1\n/);
    assert.match(usageReport, /Client +Profiles +Share.*\nClaude Code +1 .*\nCodex +1 /);
    assert.doesNotMatch(usageReport, /installations/i);
    assert.match(attemptReport, /Client +Started.*\nClaude Code +2 .*\nCodex +1 /);
});

test("sharing re-enabled within a week is reported as another first measured week", async () => {
    const env = environment();
    for (const report of [activity.report, "22222222222242228222222222222222"]) {
        assert.equal((await worker.fetch(request({...activity, report}), env)).status, 204);
    }
    const usage = env.sql.prepare("SELECT * FROM hybrid_weekly_usage").get();
    assert.match(formatReport(week, usage, []), /First measured week: 2\b/);
});

function retire(sql) {
    sql.exec(readFileSync(new URL("./migrations/0003_retire_pilot.sql", import.meta.url), "utf8"));
}

test("unversioned pilot requests cannot reach either set of tables during rollout", async () => {
    const env = environment(true);
    for (const body of [activity, attempt]) {
        for (const version of [null, "", "hybrid-2"]) {
            const headers = {"Content-Type": "application/json"};
            if (version !== null) headers["X-DCT-Delivery"] = version;
            assert.equal((await worker.fetch(request(body, {headers}),env)).status,400);
        }
    }
    for (const table of ["activity","attempts","hybrid_activity","hybrid_attempts"]) {
        assert.equal(env.sql.prepare("SELECT count(*) n FROM "+table).get().n, 0);
    }
});

test("retirement refuses even one old raw or aggregate row", () => {
    const fixtures = {
        attempts: "('a','2024-01-01','claude',1)",
        activity: "('b','2024-01-01','first',1,0)",
        activity_counts: "('2024-01-01','returning',4,2,2)",
        attempt_counts: "('2024-01-01','claude',3,2)"
    };
    for (const [table, row] of Object.entries(fixtures)) {
        const {sql} = environment(true);
        sql.exec("INSERT INTO "+table+" VALUES "+row);
        assert.throws(() => retire(sql), /CHECK constraint failed/);
        assert.equal(sql.prepare("SELECT count(*) n FROM "+table).get().n,1);
        assert.equal(sql.prepare("SELECT count(*) n FROM sqlite_master WHERE type='view'").get().n,5);
    }
});

test("retirement preserves hybrid raw data, totals, reports and daily cleanup", async () => {
    const env = environment(true);
    for (const body of [activity, attempt]) assert.equal((await worker.fetch(request(body),env)).status,204);
    env.sql.exec(`
        INSERT INTO hybrid_attempt_counts VALUES ('2024-01-01','claude',3,2);
        INSERT INTO hybrid_usage_history SELECT '2024-01-01',1,1,1,1,1,0,0,1,0,0,1,0;
    `);
    const reports = () => ["hybrid_weekly_usage", "hybrid_installation_totals"].map(
        name => env.sql.prepare("SELECT * FROM "+name+" ORDER BY week").all());
    const before = reports();
    retire(env.sql);
    assert.deepEqual(reports(), before);
    assert.deepEqual(env.sql.prepare("SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT GLOB 'hybrid_*'").all(), []);
    for (const days of [30,179,180,181]) {
        await archive(env.DB, +now + days * 86400000);
        for (const table of ["hybrid_activity","hybrid_attempts"]) {
            assert.equal(env.sql.prepare("SELECT count(*) n FROM "+table).get().n, Number(days<180));
        }
        assert.deepEqual(reports(), before);
    }
});

test("open week accepts progress and out of order retries never regress totals", async () => {
    const env = environment();
    const open = new Date(+now + 7 * 86400000).toISOString().slice(0, 10);
    for (const stage of [1, 3, 2, 1]) {
        assert.equal((await worker.fetch(request({...attempt, week: open, stage}), env)).status, 204);
    }
    for (const [claude_days,codex_days] of [[0,0],[1,1],[0,1],[1,0]]) {
        assert.equal((await worker.fetch(request({...activity, week: open, claude_days, codex_days}), env)).status, 204);
    }
    assert.equal(env.sql.prepare("SELECT first_item FROM hybrid_installation_totals").get().first_item, 1);
    const totals = env.sql.prepare("SELECT * FROM hybrid_weekly_usage").get();
    assert.equal(totals.active, 1);
    assert.equal(totals.both, 1);
    for (const row of [attempt, activity]) {
        assert.equal((await worker.fetch(request(row),env)).status, 409);
    }
});
