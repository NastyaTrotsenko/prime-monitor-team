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
        COALESCE(
            (u.started_at AT TIME ZONE 'Europe/Moscow')::date,
            (u.ended_at AT TIME ZONE 'Europe/Moscow')::date
        ) AS day,
        COUNT(*)::bigint AS sessions,
        COUNT(*) FILTER (
            WHERE u.started_at IS NULL OR u.ended_at IS NULL OR u.ended_at < u.started_at
        )::bigint AS invalid_sessions
    FROM prime.service_usage u
    CROSS JOIN params p
    WHERE (u.started_at >= p.start_ts AND u.started_at < p.end_ts)
       OR (u.started_at IS NULL AND u.ended_at >= p.start_ts AND u.ended_at < p.end_ts)
    GROUP BY COALESCE(
        (u.started_at AT TIME ZONE 'Europe/Moscow')::date,
        (u.ended_at AT TIME ZONE 'Europe/Moscow')::date
    )
)
SELECT
    c.day,
    COALESCE(d.sessions, 0)::bigint AS sessions,
    COALESCE(d.invalid_sessions, 0)::bigint AS invalid_sessions
FROM calendar c
LEFT JOIN daily d USING (day)
ORDER BY c.day;
