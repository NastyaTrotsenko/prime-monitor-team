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
raw_daily AS (
    SELECT
        (p.paid_at AT TIME ZONE 'Europe/Moscow')::date AS day,
        COALESCE(SUM(p.amount) FILTER (WHERE p.status = 'success'), 0)::numeric AS revenue,
        COUNT(*) FILTER (WHERE p.status = 'success')::bigint AS successful_payments,
        COUNT(*) FILTER (WHERE p.status = 'failed')::bigint AS failed_payments,
        COUNT(DISTINCT p.subscription_id) FILTER (WHERE p.status = 'success')::bigint AS paid_subscriptions,
        COUNT(*) FILTER (WHERE p.amount IS NULL OR p.amount <= 0)::bigint AS nonpositive_amounts
    FROM prime.payments p
    CROSS JOIN params prm
    WHERE p.paid_at >= prm.start_ts AND p.paid_at < prm.end_ts
    GROUP BY (p.paid_at AT TIME ZONE 'Europe/Moscow')::date
),
revenue_by_subscription AS (
    SELECT
        (p.paid_at AT TIME ZONE 'Europe/Moscow')::date AS day,
        p.subscription_id,
        SUM(p.amount) AS revenue
    FROM prime.payments p
    CROSS JOIN params prm
    WHERE p.status = 'success'
      AND p.paid_at >= prm.start_ts AND p.paid_at < prm.end_ts
    GROUP BY (p.paid_at AT TIME ZONE 'Europe/Moscow')::date, p.subscription_id
),
control_daily AS (
    SELECT day, COALESCE(SUM(revenue), 0)::numeric AS control_revenue
    FROM revenue_by_subscription
    GROUP BY day
),
duplicate_daily AS (
    SELECT
        (p2.paid_at AT TIME ZONE 'Europe/Moscow')::date AS day,
        COUNT(DISTINCT p2.payment_id)::bigint AS duplicate_charges
    FROM prime.payments p1
    JOIN prime.payments p2
      ON p2.subscription_id = p1.subscription_id
     AND p1.status = 'success'
     AND p2.status = 'success'
     AND p2.amount = p1.amount
     AND p2.paid_at >= p1.paid_at
     AND p2.paid_at <= p1.paid_at + interval '10 minutes'
     AND (p1.paid_at < p2.paid_at OR (p1.paid_at = p2.paid_at AND p1.payment_id < p2.payment_id))
    CROSS JOIN params prm
    WHERE p1.paid_at >= prm.start_ts - interval '10 minutes'
      AND p2.paid_at >= prm.start_ts AND p2.paid_at < prm.end_ts
    GROUP BY (p2.paid_at AT TIME ZONE 'Europe/Moscow')::date
)
SELECT
    c.day,
    COALESCE(r.revenue, 0)::numeric AS revenue,
    COALESCE(r.successful_payments, 0)::bigint AS successful_payments,
    COALESCE(r.failed_payments, 0)::bigint AS failed_payments,
    COALESCE(r.paid_subscriptions, 0)::bigint AS paid_subscriptions,
    COALESCE(r.nonpositive_amounts, 0)::bigint AS nonpositive_amounts,
    COALESCE(d.duplicate_charges, 0)::bigint AS duplicate_charges,
    (COALESCE(r.revenue, 0) - COALESCE(k.control_revenue, 0))::numeric AS revenue_reconciliation_delta
FROM calendar c
LEFT JOIN raw_daily r USING (day)
LEFT JOIN control_daily k USING (day)
LEFT JOIN duplicate_daily d USING (day)
ORDER BY c.day;
