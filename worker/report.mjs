import { execFileSync } from "node:child_process";
import { dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { validWeek } from "./worker.mjs";

const workerDirectory = dirname(fileURLToPath(import.meta.url));

function currentMonday() {
    const utc = new Date();
    utc.setUTCDate(utc.getUTCDate() - (utc.getUTCDay() + 6) % 7);
    return utc.toISOString().slice(0, 10);
}

function query(week, view, location) {
    const command = ["d1", "execute", "DB", location, "--json", "--command",
        `SELECT * FROM ${view} WHERE week = '${week}'`];
    const rows = JSON.parse(execFileSync("wrangler", command, {
        cwd: workerDirectory, encoding: "utf8", stdio: ["ignore", "pipe", "inherit"]
    }));
    if (rows.length !== 1 || !rows[0].success || !Array.isArray(rows[0].results)) {
        throw new Error("D1 report query failed");
    }
    return rows[0].results;
}

export function formatReport(week, usage, installations, now = Date.now()) {
    const cutoff = Date.parse(week + "T00:00:00Z") + 30 * 86400000;
    const total = usage?.active ?? 0;
    const number = field => usage?.[field] ?? 0;
    const share = count => total ? (100 * count / total).toFixed(1) + "%" : "—";
    function usageLine(label, key) {
        const count = number(key);
        const average = count ? (number(key + "_days") / count).toFixed(1) : "—";
        return [label, String(count), share(count), average];
    }
    const columns = rows => {
        const widths = rows[0].map((_, i) => Math.max(...rows.map(row => row[i].length)));
        return rows.map(row => row.map((cell, i) => cell.padEnd(widths[i])).join("  ").trimEnd()).join("\n");
    };
    const attempts = new Map(installations.map(row => [row.client, row]));
    return [
        "DCT usage · week of " + week + " (UTC)",
        ...(now < cutoff ? ["Partial data. Reports accepted until " + new Date(cutoff).toISOString()] : []),
        "Active consenting installations: " + total,
        columns([["Client", "Installations", "Share", "Avg active days"],
            usageLine("Claude Code", "claude"), usageLine("Codex", "codex")]),
        "Exclusive breakdown: Claude Code only " + number("only_claude")
            + "  |  Both " + number("both") + "  |  Codex only " + number("only_codex")
            + "  |  CLI only " + number("only_cli"),
        "Also active last week: " + number("consecutive") + "  |  First active week: "
            + number("first") + "  |  Returned after a break: " + number("returning_after_break"),
        "Installation attempts started this week",
        columns([["Client", "Started", "Connected", "First task"],
            ...[["Claude Code", "claude"], ["Codex", "codex"]].map(([label, key]) => {
                const row = attempts.get(key);
                return [label, String(row?.started ?? 0), String(row?.connected ?? 0),
                    String(row?.first_item ?? 0)];
            })])
    ].join("\n\n");
}

function main(args) {
    const location = args[0] === "--remote" ? args.shift() : "--local";
    const week = args.shift() ?? currentMonday();
    if (args.length || !validWeek(week)) throw new Error("Usage: node report.mjs [--remote] [YYYY-MM-DD (Monday)]");
    const [usage] = query(week, "hybrid_weekly_usage", location);
    const installations = query(week, "hybrid_installation_totals", location);
    console.log(formatReport(week, usage, installations));
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) main(process.argv.slice(2));
