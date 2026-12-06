"""Before/after benchmark of dashboard latency (real measurements, nothing assumed).

BEFORE: database/deoptimize.sql applied (no secondary indexes, no materialised views) and the /api/v1 endpoints
        (first-draft queries on raw events, no cache).
AFTER : database/optimize.sql applied and the /api/v2 endpoints (sargable queries on indexed tables and
        materialised views). Cache is BYPASSED for the headline number (Cache-Control: no-cache) so it reflects
        query work only; a second figure shows the warm-cache case.
Each of the 5 dashboard pages is requested over HTTP, 3 warm-up + N timed runs, 4 filter scenarios.
Also records EXPLAIN (ANALYZE, BUFFERS) execution time for every SQL statement before and after.
Usage (API must be running on :8000):  python analytics/benchmark_latency.py [--runs 7]
"""
import argparse
import json
import statistics as st
import sys
import time
from pathlib import Path

import httpx
from sqlalchemy import event, text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app import db  # noqa: E402
from app.queries import Filters, V1Naive, V2Optimised  # noqa: E402

PAGES = ["overview", "funnel", "cohorts", "ab", "behavior"]
SCENARIOS = {"full_year": {}, "mobile": {"device": "mobile"}, "india_h1": {"country": "India", "start_date": "2025-01-01", "end_date": "2025-06-30"},
             "email_desktop": {"source": "email", "device": "desktop"}}


def timed_requests(client, version, runs, headers=None):
    out = {}
    for page in PAGES:
        for sc, params in SCENARIOS.items():
            url = f"/api/{version}/{page}"
            for _ in range(3):
                client.get(url, params=params, headers=headers).raise_for_status()
            ts = []
            for _ in range(runs):
                t = time.perf_counter(); r = client.get(url, params=params, headers=headers); r.raise_for_status()
                ts.append((time.perf_counter() - t) * 1000)
            out[f"{page}/{sc}"] = {"median_ms": round(st.median(ts), 2), "p95_ms": round(sorted(ts)[int(0.95 * (len(ts) - 1))], 2)}
    return out


def explain_all(engine, impl_cls):
    """Capture every SQL statement a page issues and EXPLAIN ANALYZE it."""
    results = {}
    stmts = []

    @event.listens_for(engine, "before_cursor_execute")
    def grab(conn, cursor, statement, params, context, executemany):
        if statement.lstrip().upper().startswith(("SELECT", "WITH")) and "EXPLAIN" not in statement.upper()[:10]:
            stmts.append((statement, params))
    impl = impl_cls(engine)
    for page in PAGES:
        stmts.clear()
        getattr(impl, page)(Filters())
        captured = list(stmts)
        total = 0.0
        scans = []
        for sql, params in captured:
            with engine.connect() as c:
                plan = c.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, params)
                j = plan.scalar()[0]
            total += j["Execution Time"]
            scans.append(json.dumps(j["Plan"])[:0] or _scan_types(j["Plan"]))
        results[page] = {"statements": len(captured), "execution_ms": round(total, 2), "node_types": sorted(set(sum(scans, [])))}
    event.remove(engine, "before_cursor_execute", grab)
    return results


def _scan_types(node):
    out = [node["Node Type"]] if "Scan" in node["Node Type"] else []
    for ch in node.get("Plans", []):
        out += _scan_types(ch)
    return out


def sample_plan(engine, optimised):
    sql = ("SELECT COUNT(DISTINCT user_id) FROM mv_user_day WHERE event_date BETWEEN '2025-03-01' AND '2025-03-31'" if optimised else
           "SELECT COUNT(DISTINCT user_id) FROM events e WHERE DATE(e.event_timestamp) BETWEEN '2025-03-01' AND '2025-03-31'")
    with engine.connect() as c:
        return "\n".join(r[0] for r in c.execute(text("EXPLAIN (ANALYZE, BUFFERS) " + sql)))


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--runs", type=int, default=7); ap.add_argument("--url", default="http://localhost:8000")
    a = ap.parse_args()
    eng = db.get_engine()
    client = httpx.Client(base_url=a.url, timeout=60)
    nc = {"Cache-Control": "no-cache"}

    db.run_sql_file(eng, "deoptimize.sql")
    before_http = timed_requests(client, "v1", a.runs)
    before_explain = explain_all(eng, V1Naive)
    before_plan = sample_plan(eng, False)

    db.run_sql_file(eng, "optimize.sql")
    after_http = timed_requests(client, "v2", a.runs, nc)
    client.get("/api/v2/overview")                              # prime cache
    warm = {}
    for page in PAGES:
        ts = []
        client.get(f"/api/v2/{page}")
        for _ in range(a.runs):
            t = time.perf_counter(); client.get(f"/api/v2/{page}"); ts.append((time.perf_counter() - t) * 1000)
        warm[page] = round(st.median(ts), 2)
    after_explain = explain_all(eng, V2Optimised)
    after_plan = sample_plan(eng, True)

    keys = list(before_http)
    sb, sa = sum(before_http[k]["median_ms"] for k in keys), sum(after_http[k]["median_ms"] for k in keys)
    per_page = {}
    for p in PAGES:
        b = sum(before_http[k]["median_ms"] for k in keys if k.startswith(p + "/"))
        af = sum(after_http[k]["median_ms"] for k in keys if k.startswith(p + "/"))
        per_page[p] = {"before_ms": round(b / len(SCENARIOS), 2), "after_ms": round(af / len(SCENARIOS), 2), "reduction_pct": round(100 * (1 - af / b), 1)}
    summary = {
        "runs_per_cell": a.runs, "scenarios": list(SCENARIOS),
        "dashboard_total_before_ms": round(sb / len(SCENARIOS), 1), "dashboard_total_after_ms": round(sa / len(SCENARIOS), 1),
        "endpoint_latency_reduction_pct_no_cache": round(100 * (1 - sa / sb), 1),
        "per_page": per_page,
        "warm_cache_median_ms": warm,
        "db_execution_ms_before": {k: v["execution_ms"] for k, v in before_explain.items()},
        "db_execution_ms_after": {k: v["execution_ms"] for k, v in after_explain.items()},
        "db_execution_reduction_pct": round(100 * (1 - sum(v["execution_ms"] for v in after_explain.values()) / sum(v["execution_ms"] for v in before_explain.values())), 1),
        "meets_35pct_target": (1 - sa / sb) >= 0.35,
        "note": "Measured on this machine against 120k events, localhost, single client. Absolute numbers will differ elsewhere.",
    }
    out = {"summary": summary, "http_before": before_http, "http_after": after_http, "explain_before": before_explain,
           "explain_after": after_explain, "plan_before": before_plan, "plan_after": after_plan}
    (ROOT / "analytics" / "benchmark_results.json").write_text(json.dumps(out, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
