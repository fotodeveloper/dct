CREATE TABLE hybrid_attempts (
    id TEXT PRIMARY KEY,
    week TEXT NOT NULL,
    client TEXT NOT NULL CHECK (client IN ('claude', 'codex')),
    stage INTEGER NOT NULL CHECK (stage BETWEEN 1 AND 3)
);
CREATE INDEX hybrid_attempts_week ON hybrid_attempts(week);

CREATE TABLE hybrid_activity (
    id TEXT PRIMARY KEY,
    week TEXT NOT NULL,
    cohort TEXT NOT NULL CHECK (cohort IN ('first', 'consecutive', 'returning')),
    claude_days INTEGER NOT NULL CHECK (claude_days BETWEEN 0 AND 7),
    codex_days INTEGER NOT NULL CHECK (codex_days BETWEEN 0 AND 7)
);
CREATE INDEX hybrid_activity_week ON hybrid_activity(week);

CREATE TABLE hybrid_attempt_counts (
    week TEXT NOT NULL, client TEXT NOT NULL, stage INTEGER NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY (week, client, stage)
);
CREATE VIEW hybrid_installation_totals AS
SELECT week, client, sum(n) AS started, sum((stage >= 2) * n) AS connected,
       sum((stage = 3) * n) AS first_item
FROM (
    SELECT week, client, stage, count(*) AS n FROM hybrid_attempts GROUP BY week, client, stage
    UNION ALL SELECT * FROM hybrid_attempt_counts
)
GROUP BY week, client;

CREATE VIEW hybrid_live_usage AS
SELECT week, sum(n) AS active,
       sum((claude_days > 0) * n) AS claude, sum((codex_days > 0) * n) AS codex,
       sum(claude_days * n) AS claude_days, sum(codex_days * n) AS codex_days,
       sum((claude_days > 0 AND codex_days = 0) * n) AS only_claude,
       sum((claude_days > 0 AND codex_days > 0) * n) AS both,
       sum((claude_days = 0 AND codex_days > 0) * n) AS only_codex,
       sum((claude_days = 0 AND codex_days = 0) * n) AS only_cli,
       sum((cohort = 'consecutive') * n) AS consecutive,
       sum((cohort = 'first') * n) AS first,
       sum((cohort = 'returning') * n) AS returning_after_break
FROM (SELECT week, cohort, claude_days, codex_days, 1 AS n FROM hybrid_activity)
GROUP BY week;

CREATE TABLE hybrid_usage_history AS SELECT * FROM hybrid_live_usage WHERE 0;
CREATE UNIQUE INDEX hybrid_history_week ON hybrid_usage_history(week);

-- The acceptance window closes before archiving, so each week has one source.
CREATE VIEW hybrid_weekly_usage AS
SELECT * FROM hybrid_live_usage UNION ALL SELECT * FROM hybrid_usage_history;
