const DAY = 86_400_000;
const BODY_LIMIT = 512;
const UUID = /^[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}$/;
const ATTEMPT_FIELDS = ["attempt", "week", "client", "stage"];
const ACTIVITY_FIELDS = ["report", "week", "cohort", "claude_days", "codex_days"];

function exactFields(row, names) {
    return Object.keys(row).length === names.length && names.every(name => Object.hasOwn(row, name));
}

export function validWeek(week) {
    if (typeof week !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(week)) return false;
    const date = new Date(week + "T00:00:00Z");
    return date.getUTCDay() === 1 && date.toISOString().slice(0, 10) === week;
}

function validShape(row) {
    if (!row || Array.isArray(row) || typeof row !== "object" || !validWeek(row.week)) return false;
    if (exactFields(row, ATTEMPT_FIELDS)) {
        return typeof row.attempt === "string" && row.attempt.length === 32 && UUID.test(row.attempt)
            && ["claude", "codex"].includes(row.client) && [1, 2, 3].includes(row.stage);
    }
    return exactFields(row, ACTIVITY_FIELDS) && typeof row.report === "string" && row.report.length === 32
        && UUID.test(row.report) && ["first", "consecutive", "returning"].includes(row.cohort)
        && [row.claude_days, row.codex_days].every(n => Number.isInteger(n) && n >= 0 && n <= 7);
}

function recordStatus(row, now) {
    if (!validShape(row)) return 400;
    const age = now - Date.parse(row.week + "T00:00:00Z");
    if (age <= -DAY || age >= 30 * DAY) return 400;
    const elapsed = Math.floor(age / DAY) + 1;
    const days = Math.max(row.claude_days ?? 0, row.codex_days ?? 0);
    if (days > elapsed + 1) return 400;
    // A client clock can cross midnight before the edge. Clients retire a record on 400 and retry on 425.
    return age < 0 || days > elapsed ? 425 : 204;
}

export function validRecord(row, now) {
    return recordStatus(row, now) === 204;
}

async function readRecord(request) {
    const reader = request.body?.getReader();
    if (!reader) return { status: 400 };
    const buffer = new Uint8Array(BODY_LIMIT);
    let size = 0;
    try {
        while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            if (size + value.length > buffer.length) {
                await reader.cancel();
                return { status: 413 };
            }
            buffer.set(value, size);
            size += value.length;
        }
        const text = new TextDecoder("utf-8", { fatal: true }).decode(buffer.subarray(0, size));
        return { record: JSON.parse(text) };
    } catch {
        return { status: 400 };
    } finally {
        reader.releaseLock();
    }
}

const inWindow = "?2 > date('now', '-30 days') AND ?2 <= date('now', '0 days')";
const attemptSQL = `INSERT INTO hybrid_attempts(id, week, client, stage)
    SELECT ?1, ?2, ?3, ?4 WHERE ${inWindow}
    ON CONFLICT(id) DO UPDATE SET stage=max(hybrid_attempts.stage, excluded.stage)
    WHERE hybrid_attempts.week=excluded.week AND hybrid_attempts.client=excluded.client`;
const activitySQL = `INSERT INTO hybrid_activity(id, week, cohort, claude_days, codex_days)
    SELECT ?1, ?2, ?3, ?4, ?5 WHERE ${inWindow}
        AND max(?4, ?5) <= julianday(date('now', '0 days')) - julianday(?2) + 1
    ON CONFLICT(id) DO UPDATE SET
        claude_days=max(hybrid_activity.claude_days, excluded.claude_days),
        codex_days=max(hybrid_activity.codex_days, excluded.codex_days)
    WHERE hybrid_activity.week=excluded.week AND hybrid_activity.cohort=excluded.cohort`;

async function receive(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== "/attempts" || url.search) return 404;
    if (request.method !== "POST") return 405;
    if (request.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase() !== "application/json"
        || request.headers.has("Content-Encoding")) return 415;
    const length = request.headers.get("Content-Length");
    if (length !== null && (!/^\d+$/.test(length) || Number(length) > BODY_LIMIT)) return 413;
    const ip = request.headers.get("CF-Connecting-IP") || "unknown";
    const source = await env.SOURCE_RATE.limit({ key: ip });
    if (!source.success) return 429;
    const budget = await env.LOCATION_RATE.limit({ key: "ingestion" });
    if (!budget.success) return 429;
    const { record, status } = await readRecord(request);
    if (status) return status;
    if (request.headers.get("X-DCT-Delivery") !== "hybrid-1") return 400;
    const eligibility = recordStatus(record, Date.now());
    if (eligibility !== 204) return eligibility;
    const attempt = Object.hasOwn(record, "attempt");
    const statement = attempt
        ? env.DB.prepare(attemptSQL).bind(record.attempt, record.week, record.client, record.stage)
        : env.DB.prepare(activitySQL).bind(
            record.report, record.week, record.cohort, record.claude_days, record.codex_days);
    const result = await statement.run();
    if (result.meta.changes === 1) return 204;
    // The D1 clock may lag the edge across midnight. An unexpired missing row is retryable.
    const table = attempt ? "hybrid_attempts" : "hybrid_activity";
    const match = attempt ? "week=? AND client=? AND stage>=?"
        : "week=? AND cohort=? AND claude_days>=? AND codex_days>=?";
    const fields = attempt ? [record.week, record.client, record.stage]
        : [record.week, record.cohort, record.claude_days, record.codex_days];
    return env.DB.prepare(`SELECT CASE
        WHEN ? <= date('now', '-30 days') THEN 409
        WHEN ? > date('now', '0 days') OR ? > julianday(date('now', '0 days')) - julianday(?) + 1 THEN 425
        ELSE COALESCE((SELECT CASE WHEN ${match} THEN 204 ELSE 409 END
                       FROM ${table} WHERE id=?), 425)
        END AS status`).bind(record.week, record.week, attempt ? 0 : Math.max(record.claude_days, record.codex_days),
            record.week, ...fields, attempt ? record.attempt : record.report).first("status");
}

const REPORT_DAYS = 180;

export async function archive(db, now) {
    const cutoff = new Date(now - REPORT_DAYS * DAY).toISOString().slice(0, 10);
    const queries = [
        `INSERT INTO hybrid_attempt_counts SELECT week, client, stage, count(*) FROM hybrid_attempts
            WHERE week <= ? GROUP BY week, client, stage
            ON CONFLICT(week, client, stage) DO UPDATE SET n=n+excluded.n`,
        "DELETE FROM hybrid_attempts WHERE week <= ?",
        "INSERT INTO hybrid_usage_history SELECT * FROM hybrid_live_usage WHERE week <= ?",
        "DELETE FROM hybrid_activity WHERE week <= ?"
    ];
    await db.batch(queries.map(sql => db.prepare(sql).bind(cutoff)));
}

export default {
    async fetch(request, env) {
        let status;
        try {
            status = await receive(request, env);
        } catch {
            status = 503;
        }
        const headers = { "Cache-Control": "no-store" };
        if (status === 405) headers.Allow = "POST";
        if (status === 429 || status === 425) headers["Retry-After"] = "60";
        return new Response(null, { status, headers });
    },
    async scheduled(controller, env) {
        await archive(env.DB, controller.scheduledTime);
    }
};
