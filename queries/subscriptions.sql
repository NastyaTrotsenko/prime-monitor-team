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
initial_active AS (
    SELECT COUNT(*)::bigint AS active_count
    FROM prime.subscriptions s
    CROSS JOIN params p
    WHERE s.started_at < p.start_ts
      AND (s.ended_at IS NULL OR s.ended_at >= p.start_ts)
),
daily_starts AS (
    SELECT
        (s.started_at AT TIME ZONE 'Europe/Moscow')::date AS day,
        COUNT(*)::bigint AS new_subscriptions
    FROM prime.subscriptions s
    CROSS JOIN params p
    WHERE s.started_at >= p.start_ts AND s.started_at < p.end_ts
    GROUP BY (s.started_at AT TIME ZONE 'Europe/Moscow')::date
),
daily_cancellations AS (
    SELECT
        (s.ended_at AT TIME ZONE 'Europe/Moscow')::date AS day,
        COUNT(*)::bigint AS cancellations,
        COUNT(*) FILTER (WHERE c.acquisition_channel = 'partner_telecom')::bigint AS partner_telecom_cancellations
    FROM prime.subscriptions s
    LEFT JOIN prime.clients c ON c.client_id = s.owner_client_id
    CROSS JOIN params p
    WHERE s.ended_at >= p.start_ts AND s.ended_at < p.end_ts
    GROUP BY (s.ended_at AT TIME ZONE 'Europe/Moscow')::date
),
daily_cancellation_channels AS (
    SELECT
        (s.ended_at AT TIME ZONE 'Europe/Moscow')::date AS day,
        COALESCE(NULLIF(BTRIM(c.acquisition_channel), ''), 'Не указан') AS acquisition_channel,
        COUNT(*)::bigint AS cancellations
    FROM prime.subscriptions s
    LEFT JOIN prime.clients c ON c.client_id = s.owner_client_id
    CROSS JOIN params p
    WHERE s.ended_at >= p.start_ts AND s.ended_at < p.end_ts
    GROUP BY
        (s.ended_at AT TIME ZONE 'Europe/Moscow')::date,
        COALESCE(NULLIF(BTRIM(c.acquisition_channel), ''), 'Не указан')
),
cancellation_channel_totals AS (
    SELECT day, jsonb_object_agg(acquisition_channel, cancellations) AS cancellations_by_channel
    FROM daily_cancellation_channels
    GROUP BY day
),
daily_delta AS (
    SELECT
        c.day,
        COALESCE(s.new_subscriptions, 0)::bigint AS new_subscriptions,
        COALESCE(x.cancellations, 0)::bigint AS cancellations,
        COALESCE(x.partner_telecom_cancellations, 0)::bigint AS partner_telecom_cancellations,
        COALESCE(ch.cancellations_by_channel, '{}'::jsonb) AS cancellations_by_channel,
        COALESCE(s.new_subscriptions, 0) - COALESCE(x.cancellations, 0) AS active_delta
    FROM calendar c
    LEFT JOIN daily_starts s USING (day)
    LEFT JOIN daily_cancellations x USING (day)
    LEFT JOIN cancellation_channel_totals ch USING (day)
)
SELECT
    d.day,
    (i.active_count + SUM(d.active_delta) OVER (ORDER BY d.day ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW))::bigint AS active_subscriptions,
    d.new_subscriptions,
    d.cancellations,
    d.partner_telecom_cancellations,
    d.cancellations_by_channel
FROM daily_delta d
CROSS JOIN initial_active i
ORDER BY d.day;
