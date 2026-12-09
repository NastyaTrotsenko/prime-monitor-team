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
        (t.occurred_at AT TIME ZONE 'Europe/Moscow')::date AS day,
        COUNT(*)::bigint AS transactions,
        COUNT(*) FILTER (
            WHERE t.amount IS NULL OR t.amount <= 0
               OR t.status IS NULL OR t.status NOT IN ('success', 'declined', 'reversed')
        )::bigint AS invalid_transactions
    FROM prime.transactions t
    CROSS JOIN params p
    WHERE t.occurred_at >= p.start_ts AND t.occurred_at < p.end_ts
    GROUP BY (t.occurred_at AT TIME ZONE 'Europe/Moscow')::date
)
SELECT
    c.day,
    COALESCE(d.transactions, 0)::bigint AS transactions,
    COALESCE(d.invalid_transactions, 0)::bigint AS invalid_transactions
FROM calendar c
LEFT JOIN daily d USING (day)
ORDER BY c.day;
