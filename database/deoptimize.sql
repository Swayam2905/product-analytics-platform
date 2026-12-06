-- Return to the "before" state: only primary keys, no secondary indexes, no materialised views.
DROP MATERIALIZED VIEW IF EXISTS mv_user_day, mv_user_stage, mv_session, mv_product_day CASCADE;
DROP INDEX IF EXISTS ix_events_ts, ix_events_user_ts, ix_events_type_user, ix_events_session,
                      ix_events_purchase, ix_events_product_ts, ix_users_attrs;
ANALYZE;
