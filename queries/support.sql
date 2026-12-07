WITH
params AS (
    SELECT
        CAST(:start_date AS date)::timestamp AT TIME ZONE 'Europe/Moscow' AS start_ts,
        CAST(:end_date AS date)::timestamp AT TIME ZONE 'Europe/Moscow' AS end_ts
),
calendar AS (
    SELECT day_value::date AS day
    FROM params p
    CROSS JOIN LATERAL generate_series(
        CAST(:start_date AS date)::timestamp,
        (CAST(:end_date AS date) - 1)::timestamp,
        interval '1 day'
    ) AS day_value
),
daily AS (
    SELECT
        (t.created_at AT TIME ZONE 'Europe/Moscow')::date AS day,
        COUNT(*)::bigint AS support_tickets
    FROM prime.support_tickets t
    CROSS JOIN params p
    WHERE t.created_at >= p.start_ts AND t.created_at < p.end_ts
    GROUP BY (t.created_at AT TIME ZONE 'Europe/Moscow')::date
)
SELECT c.day, COALESCE(d.support_tickets, 0)::bigint AS support_tickets
FROM calendar c
LEFT JOIN daily d USING (day)
ORDER BY c.day;
