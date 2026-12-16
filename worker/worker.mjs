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
    if (age < 0 || age >= 30 * DAY) return 400;
    return age < 7 * DAY ? 425 : 204;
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

const attemptSQL = `INSERT INTO attempts(id, week, client, stage)
    SELECT ?1, ?2, ?3, ?4 WHERE ?2 > date('now', '-30 days') AND ?2 <= date('now', '-7 days')
    ON CONFLICT(id) DO UPDATE SET stage=excluded.stage
    WHERE attempts.week=excluded.week AND attempts.client=excluded.client AND attempts.stage=excluded.stage`;
const activitySQL = `INSERT INTO activity(id, week, cohort, claude_days, codex_days)
    SELECT ?1, ?2, ?3, ?4, ?5 WHERE ?2 > date('now', '-30 days') AND ?2 <= date('now', '-7 days')
    ON CONFLICT(id) DO UPDATE SET cohort=excluded.cohort
    WHERE activity.week=excluded.week AND activity.cohort=excluded.cohort
      AND activity.claude_days=excluded.claude_days AND activity.codex_days=excluded.codex_days`;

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
    const eligibility = recordStatus(record, Date.now());
    if (eligibility !== 204) return eligibility;
    const statement = Object.hasOwn(record, "attempt")
        ? env.DB.prepare(attemptSQL).bind(record.attempt, record.week, record.client, record.stage)
        : env.DB.prepare(activitySQL).bind(record.report, record.week, record.cohort, record.claude_days, record.codex_days);
    const result = await statement.run();
    if (result.meta.changes === 1) return 204;
    // Midnight can fall between the write and this read. An absent, unexpired
    // row is retryable even if the second clock reading now says Monday.
    const attempt = Object.hasOwn(record, "attempt");
    const table = attempt ? "attempts" : "activity";
    const match = attempt ? "week=? AND client=? AND stage=?"
        : "week=? AND cohort=? AND claude_days=? AND codex_days=?";
    const fields = attempt ? [record.week, record.client, record.stage]
        : [record.week, record.cohort, record.claude_days, record.codex_days];
    return env.DB.prepare(`SELECT CASE
        WHEN ? <= date('now', '-30 days') THEN 409
        ELSE COALESCE((SELECT CASE WHEN ${match} THEN 204 ELSE 409 END
                       FROM ${table} WHERE id=?), 425)
        END AS status`).bind(record.week, ...fields, attempt ? record.attempt : record.report).first("status");
}

export async function archive(db, now) {
    const cutoff = new Date(now - 30 * DAY).toISOString().slice(0, 10);
    const queries = [
        `INSERT INTO attempt_counts SELECT week, client, stage, count(*) FROM attempts
            WHERE week <= ? GROUP BY week, client, stage
            ON CONFLICT(week, client, stage) DO UPDATE SET n=n+excluded.n`,
        "DELETE FROM attempts WHERE week <= ?",
        `INSERT INTO activity_counts SELECT week, cohort, claude_days, codex_days, count(*) FROM activity
            WHERE week <= ? GROUP BY week, cohort, claude_days, codex_days
            ON CONFLICT(week, cohort, claude_days, codex_days) DO UPDATE SET n=n+excluded.n`,
        "DELETE FROM activity WHERE week <= ?"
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
