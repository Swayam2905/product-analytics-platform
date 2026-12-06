# Project 3: Product Analytics Platform

Synthetic demo data (seed 11). FastAPI + PostgreSQL + SQL + Plotly.

## Run
```
(from repo root after setup_windows.bat)   run_project3.bat
Manual:  python analytics/generate_events.py
         python analytics/load_data.py --optimize
         cd backend && python -m uvicorn app.main:app --port 8001
```
Dashboard http://localhost:8001 · Swagger /docs · health /health. Config via `.env` (`PRODUCT_DB`, `PG_*`).

## Data (verified)
20,000 users, 120,377 events from 2025-01-01 to 2025-12-31 (12 calendar months). Events: product_view 51,521, website_visit 50,924, signup 8,922, add_to_cart 6,143, purchase 2,867. Required columns plus `revenue`. Journeys are logical: a visit precedes a signup, which precedes views, carts and purchases (a members-only product, so non-signups only produce visits). 30% of purchases happen in a later session. Returning users decay monthly. The generator built a +15% effect on cart-to-purchase probability for the variant; the A/B module has to find it by statistics. The generator initially produced carts without prior views; the test suite caught it and it was fixed.

## Definitions (served in API responses)
Funnel: users whose first visit is in range; a user reaches stage k only if stages 1..k occurred in chronological order. Result: Visit 20,000 → Signup 8,922 (44.6%) → Product View 8,419 (94.4%) → Add to Cart 5,151 (61.2%) → Purchase 2,562 (49.7%); overall 12.81%; **biggest drop-off: Visit→Signup (55.4%)**.
KPIs (full year): average DAU 137.7 · rolling 30-day MAU 4,518 · conversion 12.81% (purchasers / visitors) · revenue 572,551 · ARPU 28.63 (revenue / distinct active users) · purchase frequency 1.12 · repeat purchase rate 10.97% · retention Nov→Dec 24.6% · churn 75.4% · avg session 230 s · funnel drop-off per stage. All counts use distinct users, never event rows; tested against pandas.
Cohorts: month of first event; Month k retention = cohort users active in month k / cohort size; cells past the data end are blank. Typical M1 about 30%, M3 about 18%.

## A/B test
Control 9,992 users, 1,198 converted (11.99%); variant 10,008 users, 1,364 (13.63%). Difference +1.64 pp (95% CI 0.71 to 2.57 pp), relative uplift +13.7%, z-test p = 0.0005, so H0 is rejected at alpha 0.05. Two-sided two-proportion z-test (pooled SE for the test, unpooled Wald interval); the module also reports a sample-ratio-mismatch chi-square (p = 0.91, fine) and the minimum detectable difference at 80% power. The API says "not significant, which is not evidence of equality" when p >= alpha. Verified against `statsmodels.proportions_ztest`.

## SQL and API optimisation (measured, `analytics/benchmark_latency.py`)
Before: no secondary indexes, no views, `/api/v1` first-draft queries (non-sargable `DATE(event_timestamp)`, `COUNT(DISTINCT)` over raw events, one scan per funnel stage). After: 7 indexes (incl. one partial), 4 materialised views (user-day, user-stage, session, product-day), sargable range predicates, one pass per question, gzip. Results are identical (38 tests include v1 == v2 over 5 filter sets x 5 pages).
Dashboard load (5 pages, mean over 4 filter scenarios, median of 7 runs, cache bypassed): **919 ms → 291 ms = 68.4% lower**. Per page: overview 74%, funnel 96%, cohorts 30%, A/B 60%, behaviour 60%. Database-only time from `EXPLAIN (ANALYZE)`: 72.5% lower (funnel 621 → 9 ms, Seq Scan with per-stage scans → one scan of a materialised view). Warm TTL cache: about 2-3 ms per page. The 35% target is met, **against a deliberately naive baseline on 120k rows on one machine**. Say it that way. Materialised views are stale until `POST /admin/refresh`.
Full plans in `analytics/benchmark_results.json`.

## Tests
`cd tests && python -m pytest -q` (separate `product_test` database): 38 passed.
Screenshots: `outputs/dashboard_page*.png`.
