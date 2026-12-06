-- Product analytics schema. Base tables only; optimisations live in optimize.sql.
CREATE TABLE IF NOT EXISTS users (
    user_id          VARCHAR(16) PRIMARY KEY,
    first_seen_date  DATE NOT NULL,
    country          TEXT NOT NULL,
    device_type      TEXT NOT NULL,
    traffic_source   TEXT NOT NULL,
    experiment_group TEXT NOT NULL CHECK (experiment_group IN ('control','variant'))
);
CREATE TABLE IF NOT EXISTS products (
    product_id   VARCHAR(16) PRIMARY KEY,
    product_name TEXT NOT NULL,
    price        NUMERIC(10,2) NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    event_id         VARCHAR(16) PRIMARY KEY,
    user_id          VARCHAR(16) NOT NULL REFERENCES users(user_id),
    session_id       VARCHAR(16) NOT NULL,
    event_timestamp  TIMESTAMP NOT NULL,
    event_type       TEXT NOT NULL CHECK (event_type IN ('website_visit','signup','product_view','add_to_cart','purchase')),
    product_id       VARCHAR(16) REFERENCES products(product_id),
    device_type      TEXT NOT NULL,
    traffic_source   TEXT NOT NULL,
    country          TEXT NOT NULL,
    experiment_group TEXT NOT NULL,
    conversion_flag  SMALLINT NOT NULL DEFAULT 0,
    revenue          NUMERIC(10,2)
);
