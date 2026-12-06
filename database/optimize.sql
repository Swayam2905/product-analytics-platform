-- OPTIMISATION SET (applied for the "after" benchmark; idempotent).
-- 1. Secondary indexes matched to the dashboard's access paths.
CREATE INDEX IF NOT EXISTS ix_events_ts            ON events (event_timestamp);
CREATE INDEX IF NOT EXISTS ix_events_user_ts       ON events (user_id, event_timestamp);
CREATE INDEX IF NOT EXISTS ix_events_type_user     ON events (event_type, user_id);
CREATE INDEX IF NOT EXISTS ix_events_session       ON events (session_id);
CREATE INDEX IF NOT EXISTS ix_events_purchase      ON events (user_id) WHERE event_type = 'purchase';   -- partial index
CREATE INDEX IF NOT EXISTS ix_events_product_ts    ON events (product_id, event_timestamp) WHERE product_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_users_attrs          ON users (device_type, country, traffic_source);

-- 2. Pre-aggregated materialised views at user-day / user / session / product-day grain.
--    Filters (device, country, source) are user attributes, so they are carried in each view.
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_user_day AS
SELECT e.user_id, e.event_timestamp::date AS event_date, u.device_type, u.country, u.traffic_source, u.experiment_group,
       COUNT(*) AS events,
       COUNT(*) FILTER (WHERE event_type='website_visit') AS visits,
       COUNT(*) FILTER (WHERE event_type='purchase')      AS purchases,
       COALESCE(SUM(revenue),0)                           AS revenue
FROM events e JOIN users u USING (user_id)
GROUP BY 1,2,3,4,5,6;
CREATE INDEX IF NOT EXISTS ix_mvud_date ON mv_user_day (event_date);
CREATE INDEX IF NOT EXISTS ix_mvud_user ON mv_user_day (user_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS mv_user_stage AS
SELECT u.user_id, u.device_type, u.country, u.traffic_source, u.experiment_group,
       MIN(e.event_timestamp) FILTER (WHERE event_type='website_visit') AS t_visit,
       MIN(e.event_timestamp) FILTER (WHERE event_type='signup')        AS t_signup,
       MIN(e.event_timestamp) FILTER (WHERE event_type='product_view')  AS t_view,
       MIN(e.event_timestamp) FILTER (WHERE event_type='add_to_cart')   AS t_cart,
       MIN(e.event_timestamp) FILTER (WHERE event_type='purchase')      AS t_purchase,
       MIN(e.event_timestamp) AS t_first
FROM users u JOIN events e USING (user_id)
GROUP BY 1,2,3,4,5;
CREATE INDEX IF NOT EXISTS ix_mvus_visit ON mv_user_stage (t_visit);

CREATE MATERIALIZED VIEW IF NOT EXISTS mv_session AS
SELECT e.session_id, e.user_id, u.device_type, u.country, u.traffic_source,
       MIN(e.event_timestamp) AS started_at, COUNT(*) AS n_events,
       EXTRACT(EPOCH FROM MAX(e.event_timestamp) - MIN(e.event_timestamp)) AS duration_s
FROM events e JOIN users u USING (user_id)
GROUP BY 1,2,3,4,5;
CREATE INDEX IF NOT EXISTS ix_mvs_start ON mv_session (started_at);

CREATE MATERIALIZED VIEW IF NOT EXISTS mv_product_day AS
SELECT e.event_timestamp::date AS event_date, e.product_id, u.device_type, u.country, u.traffic_source,
       COUNT(*) FILTER (WHERE event_type='product_view') AS views,
       COUNT(*) FILTER (WHERE event_type='add_to_cart')  AS carts,
       COUNT(*) FILTER (WHERE event_type='purchase')     AS purchases
FROM events e JOIN users u USING (user_id)
WHERE e.product_id IS NOT NULL
GROUP BY 1,2,3,4,5;
CREATE INDEX IF NOT EXISTS ix_mvpd_date ON mv_product_day (event_date);
ANALYZE;
