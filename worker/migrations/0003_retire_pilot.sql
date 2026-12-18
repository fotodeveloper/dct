-- Refuse the retirement if a pre-hybrid sender wrote after the operator's preflight.
CREATE TABLE pilot_retirement_guard (occupied INTEGER CHECK (occupied = 0));
INSERT INTO pilot_retirement_guard
SELECT EXISTS(SELECT 1 FROM attempts)
    OR EXISTS(SELECT 1 FROM activity)
    OR EXISTS(SELECT 1 FROM attempt_counts)
    OR EXISTS(SELECT 1 FROM activity_counts);

DROP VIEW installation_totals;
DROP VIEW weekly_usage;
DROP TABLE attempts;
DROP TABLE activity;
DROP TABLE attempt_counts;
DROP TABLE activity_counts;
DROP TABLE pilot_retirement_guard;
