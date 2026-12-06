-- Run after loading new events (order matters only for readability; views are independent).
REFRESH MATERIALIZED VIEW mv_user_day;
REFRESH MATERIALIZED VIEW mv_user_stage;
REFRESH MATERIALIZED VIEW mv_session;
REFRESH MATERIALIZED VIEW mv_product_day;
ANALYZE;
