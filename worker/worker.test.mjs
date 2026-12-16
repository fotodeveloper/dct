import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import worker, { archive, validRecord } from "./worker.mjs";
import { formatReport } from "./report.mjs";

const now = new Date();
now.setUTCHours(0,0,0,0);
now.setUTCDate(now.getUTCDate() - (now.getUTCDay() + 6) % 7 - 7);
const week = now.toISOString().slice(0,10);
const activity = { report: "11111111111141118111111111111111", week, cohort: "first", claude_days: 1, codex_days: 0 };
const attempt = { attempt: activity.report, week, client: "claude", stage: 1 };

function environment() {
    const sql = new DatabaseSync(":memory:");
    sql.exec(readFileSync(new URL("./migrations/0001_usage.sql", import.meta.url), "utf8"));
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
    return new Request("https://collector.example/attempts", { method: "POST", headers: { "Content-Type":"application/json" },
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
        assert.ok(!validRecord(row, +now + 7 * 86400000 - 1));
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
    assert.equal(env.sql.prepare("SELECT count(*) AS n FROM activity").get().n, 0);
});

test("frozen reports accept identical retries, reject changes and survive rollup", async () => {
    const env = environment();
    const both = {...activity, codex_days:1};
    for (const row of [both, both,
            {...activity,report:"22222222222242228222222222222222",claude_days:0,cohort:"returning"},
            {...attempt,stage:3},{...attempt,stage:3}]) {
        assert.equal((await worker.fetch(request(row),env)).status,204);
    }
    assert.equal((await worker.fetch(request({...activity,cohort:"returning"}),env)).status,409);
    assert.equal((await worker.fetch(request({...attempt,client:"codex"}),env)).status,409);
    assert.equal((await worker.fetch(request(attempt),env)).status,409);
    assert.equal((await worker.fetch(request(activity),env)).status,409);
    const usage = {...env.sql.prepare("SELECT * FROM weekly_usage").get()};
    const installations = {...env.sql.prepare("SELECT * FROM installation_totals").get()};
    assert.deepEqual(usage, { week,active:2,claude:1,codex:1,claude_days:1,codex_days:1,
        only_claude:0,both:1,only_codex:0,only_cli:1,consecutive:0,first:1,returning_after_break:1 });
    assert.deepEqual(installations,{week,client:"claude",started:1,connected:1,first_item:1});
    await archive(env.DB,+now+29*86400000);
    assert.equal(env.sql.prepare("SELECT count(*) AS n FROM attempts").get().n,1);
    for (let i=0;i<2;i++) await worker.scheduled({scheduledTime: +now+30*86400000}, env);
    for (const table of ["activity","attempts"]) {
        assert.equal(env.sql.prepare("SELECT count(*) AS n FROM " + table).get().n,0);
    }
    assert.deepEqual({...env.sql.prepare("SELECT * FROM weekly_usage").get()},usage);
    assert.deepEqual({...env.sql.prepare("SELECT * FROM installation_totals").get()},installations);
    assert.match(formatReport(week, usage,[installations]), /Claude Code\s+1\s+50.0%\s+1.0/);
    assert.match(formatReport(week, undefined, []),/Active consenting installations: 0/);
});


test("valid open-week records are retryable, including at the database boundary", async () => {
    const env = environment();
    const open = new Date(+now + 7 * 86400000).toISOString().slice(0, 10);
    for (const row of [attempt, activity]) {
        const response = await worker.fetch(request({...row, week: open}), env);
        assert.equal(response.status, 425);
        assert.equal(response.headers.get("Retry-After"), "60");
        assert.equal(response.headers.get("Cache-Control"), "no-store");
        assert.equal((await worker.fetch(request({...row, week: open, extra: 1}), env)).status, 400);
    }
    const ahead = { ...env, DB: {
        prepare(query) {
            return env.DB.prepare(query.replaceAll("date('now',", "date('now', '-7 days',"));
        }
    }};
    for (const row of [attempt, activity]) {
        assert.equal((await worker.fetch(request(row), ahead)).status, 425);
    }
    for (const table of ["attempts", "activity"]) {
        assert.equal(env.sql.prepare("SELECT count(*) AS n FROM " + table).get().n, 0);
    }
});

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
        assert.equal(env.sql.prepare("SELECT count(*) AS n FROM attempts").get().n, 0);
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
        for (const table of ["attempts", "activity"]) {
            assert.equal(env.sql.prepare("SELECT count(*) AS n FROM " + table).get().n, Number(age === 29));
        }
    }
});

test("a Monday rollover after the failed insert cannot retire a missing report", async () => {
    const env = environment();
    const past = new Date(+now + 6 * 86400000).toISOString().slice(0, 10);
    const monday = new Date(+now + 7 * 86400000).toISOString().slice(0, 10);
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
