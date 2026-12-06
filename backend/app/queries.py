"""Dashboard queries in two implementations that MUST return identical results.

V1Naive : reads the raw events table. Non-sargable date predicates (DATE(event_timestamp)), COUNT(DISTINCT)
          over raw events, one scan per funnel stage. Representative of a first-draft implementation.
V2Optimised : reads indexes/materialised views from database/optimize.sql, sargable predicates, one pass per question.
Shared assembly code (below) turns raw rows into the API payload so any difference is purely SQL performance.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from . import stats

STAGES = ["Website Visit", "Signup", "Product View", "Add to Cart", "Purchase"]


@dataclass(frozen=True)
class Filters:
    start: date = date(2025, 1, 1)
    end: date = date(2025, 12, 31)
    device: str | None = None
    country: str | None = None
    source: str | None = None

    def params(self) -> dict:
        p: dict[str, Any] = {"s": self.start, "e": self.end}
        for k, v in (("device", self.device), ("country", self.country), ("source", self.source)):
            if v:
                p[k] = v
        return p

    def attr_sql(self, alias: str = "") -> str:
        a = alias + "." if alias else ""
        out = ""
        if self.device:
            out += f" AND {a}device_type = :device"
        if self.country:
            out += f" AND {a}country = :country"
        if self.source:
            out += f" AND {a}traffic_source = :source"
        return out


def _f(v):
    return float(v) if hasattr(v, "as_tuple") else v


def run(engine: Engine, sql: str, params: dict) -> list[dict]:
    with engine.connect() as c:
        return [{k: _f(v) for k, v in r._mapping.items()} for r in c.execute(text(sql), params)]


def one(engine, sql, params) -> dict:
    return run(engine, sql, params)[0]


def _last_complete_months(f: Filters) -> tuple[date, date]:
    """(previous month start, latest complete month start) inside the range."""
    last_day = calendar.monthrange(f.end.year, f.end.month)[1]
    m = date(f.end.year, f.end.month, 1) if f.end.day == last_day else (date(f.end.year, f.end.month, 1) - timedelta(days=1)).replace(day=1)
    prev = (m - timedelta(days=1)).replace(day=1)
    return prev, m


def _month_end(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


# ------------------------------------------------------------------ shared assembly
def assemble_overview(daily, tot, repeaters, mau, churn, sess) -> dict:
    visitors, purchasers = tot["visitors"] or 0, tot["purchasers"] or 0
    active = tot["active_users"] or 0
    prev_active = churn["prev_active"] or 0
    return {
        "kpis": {
            "dau_average": (sum(d["dau"] for d in daily) / len(daily)) if daily else 0,
            "dau_last_day": daily[-1]["dau"] if daily else 0,
            "mau_rolling_30d": mau["mau"] or 0,
            "active_users": active,
            "revenue": tot["revenue"] or 0.0,
            "conversion_rate": purchasers / visitors if visitors else None,
            "retention_rate": (churn["retained"] / prev_active) if prev_active else None,
            "churn_rate": (1 - churn["retained"] / prev_active) if prev_active else None,
            "avg_session_duration_s": sess["avg_duration"],
            "arpu": (tot["revenue"] or 0) / active if active else None,
            "purchase_frequency": (tot["purchases"] / purchasers) if purchasers else None,
            "repeat_purchase_rate": (repeaters["repeaters"] / purchasers) if purchasers else None,
        },
        "engagement_trend": [{"date": str(d["d"]), "dau": d["dau"], "events": d["events"], "purchases": d["purchases"],
                              "revenue": d["revenue"] or 0.0} for d in daily],
        "definitions": {
            "dau": "distinct users with >=1 event on a day (averaged over the range)",
            "mau_rolling_30d": "distinct users with >=1 event in the last 30 days of the range",
            "conversion_rate": "users with >=1 purchase / users with >=1 website_visit in range",
            "retention_rate": "of users active in month M-1, share also active in month M (latest complete month in range)",
            "churn_rate": "1 - retention_rate",
            "arpu": "revenue / distinct active users in range",
            "purchase_frequency": "purchases / purchasing users",
            "repeat_purchase_rate": "users with >=2 purchases / purchasing users",
            "avg_session_duration_s": "mean (last event - first event) over sessions with >=2 events",
        },
    }


def assemble_funnel(rows) -> dict:
    n = [sum(r[f"n{i}"] or 0 for r in rows) for i in range(1, 6)]
    steps = []
    for i, name in enumerate(STAGES):
        steps.append({"stage": name, "users": n[i],
                      "conversion_from_previous": (n[i] / n[i - 1]) if i and n[i - 1] else None,
                      "drop_off_from_previous": (1 - n[i] / n[i - 1]) if i and n[i - 1] else None,
                      "conversion_from_top": n[i] / n[0] if n[0] else None})
    drops = [(s["drop_off_from_previous"], s["stage"]) for s in steps[1:] if s["drop_off_from_previous"] is not None]
    return {"stages": steps,
            "overall_conversion": n[4] / n[0] if n[0] else None,
            "biggest_drop_off": (max(drops)[1] + " (from previous stage)") if drops else None,
            "biggest_drop_off_rate": max(drops)[0] if drops else None,
            "monthly_trend": [{"month": str(r["m"]), "entrants": r["n1"], "purchasers": r["n5"],
                               "conversion": (r["n5"] / r["n1"]) if r["n1"] else None} for r in rows],
            "definition": "Users whose FIRST website_visit is in the range; a user reaches stage k only if events for stages 1..k "
                          "occurred in chronological order (first occurrence of each stage)."}


def assemble_cohorts(rows) -> dict:
    by: dict[str, dict[int, int]] = {}
    for r in rows:
        by.setdefault(str(r["cohort"]), {})[int(r["off"])] = int(r["users"])
    cohorts = []
    max_month = max((int(r["maxoff"]) for r in rows), default=0)
    for c in sorted(by):
        size = by[c][0]
        retention = [(by[c].get(o, 0) / size * 100 if o <= max_month_for(c, rows) else None) for o in range(12)]
        cohorts.append({"cohort": c, "size": size, "active_users": [by[c].get(o, 0) if o <= max_month_for(c, rows) else None for o in range(12)],
                        "retention_pct": retention})
    return {"cohorts": cohorts,
            "definition": "Cohort = calendar month of a user's first event. Month k = distinct users from the cohort with >=1 event in "
                          "cohort month + k, divided by cohort size. Cells beyond the data end are blank (not zero)."}


def max_month_for(cohort: str, rows) -> int:
    for r in rows:
        if str(r["cohort"]) == cohort:
            return int(r["maxoff"])
    return 0


def assemble_ab(rows) -> dict:
    g = {r["experiment_group"]: r for r in rows}
    if "control" not in g or "variant" not in g:
        return {"error": "Both control and variant groups are required in the filtered data"}
    return stats.two_proportion_test(int(g["control"]["converters"]), int(g["control"]["users"]),
                                     int(g["variant"]["converters"]), int(g["variant"]["users"]))


# ------------------------------------------------------------------ V1: naive
class V1Naive:
    name = "v1_naive"

    def __init__(self, engine: Engine):
        self.e = engine

    def _w(self, f: Filters) -> str:
        return "WHERE DATE(e.event_timestamp) BETWEEN :s AND :e" + f.attr_sql("e")

    def overview(self, f: Filters) -> dict:
        p, w = f.params(), self._w(f)
        daily = run(self.e, f"""SELECT DATE(e.event_timestamp) AS d, COUNT(DISTINCT e.user_id) AS dau, COUNT(*) AS events,
                COUNT(*) FILTER (WHERE e.event_type='purchase') AS purchases, SUM(e.revenue) AS revenue
                FROM events e {w} GROUP BY 1 ORDER BY 1""", p)
        tot = one(self.e, f"""SELECT COUNT(DISTINCT e.user_id) AS active_users,
                COUNT(DISTINCT e.user_id) FILTER (WHERE e.event_type='website_visit') AS visitors,
                COUNT(DISTINCT e.user_id) FILTER (WHERE e.event_type='purchase') AS purchasers,
                COUNT(*) FILTER (WHERE e.event_type='purchase') AS purchases, COALESCE(SUM(e.revenue),0) AS revenue
                FROM events e {w}""", p)
        rep = one(self.e, f"""SELECT COUNT(*) AS repeaters FROM (SELECT e.user_id FROM events e {w} AND e.event_type='purchase'
                GROUP BY e.user_id HAVING COUNT(*) >= 2) t""", p)
        mp = {**p, "m0": max(f.start, f.end - timedelta(days=29))}
        mau = one(self.e, f"""SELECT COUNT(DISTINCT e.user_id) AS mau FROM events e WHERE DATE(e.event_timestamp) BETWEEN :m0 AND :e{f.attr_sql('e')}""", mp)
        prev, cur = _last_complete_months(f)
        cp = {**p, "p0": max(prev, f.start), "p1": min(_month_end(prev), f.end), "c0": max(cur, f.start), "c1": min(_month_end(cur), f.end)}
        churn = one(self.e, f"""SELECT (SELECT COUNT(DISTINCT e.user_id) FROM events e WHERE DATE(e.event_timestamp) BETWEEN :p0 AND :p1{f.attr_sql('e')}) AS prev_active,
                (SELECT COUNT(*) FROM (SELECT DISTINCT e.user_id FROM events e WHERE DATE(e.event_timestamp) BETWEEN :p0 AND :p1{f.attr_sql('e')}) a
                 WHERE EXISTS (SELECT 1 FROM events x WHERE x.user_id = a.user_id AND DATE(x.event_timestamp) BETWEEN :c0 AND :c1)) AS retained""", cp)
        sess = one(self.e, f"""SELECT AVG(dur) AS avg_duration FROM (SELECT e.session_id, EXTRACT(EPOCH FROM MAX(e.event_timestamp)-MIN(e.event_timestamp)) AS dur
                FROM events e WHERE true{f.attr_sql('e')} GROUP BY e.session_id
                HAVING COUNT(*) > 1 AND DATE(MIN(e.event_timestamp)) BETWEEN :s AND :e) t""", p)
        return assemble_overview(daily, tot, rep, mau, churn, sess)

    def funnel(self, f: Filters) -> dict:
        a = f.attr_sql("e")
        stage = lambda t: f"SELECT e.user_id, MIN(e.event_timestamp) AS t FROM events e WHERE e.event_type='{t}'{a} GROUP BY e.user_id"
        rows = run(self.e, f"""WITH v AS (SELECT * FROM ({stage('website_visit')}) q WHERE DATE(t) BETWEEN :s AND :e),
            s AS ({stage('signup')}), p AS ({stage('product_view')}), c AS ({stage('add_to_cart')}), b AS ({stage('purchase')})
            SELECT date_trunc('month', v.t)::date AS m, COUNT(*) AS n1,
              COUNT(*) FILTER (WHERE s.t >= v.t) AS n2,
              COUNT(*) FILTER (WHERE s.t >= v.t AND p.t >= s.t) AS n3,
              COUNT(*) FILTER (WHERE s.t >= v.t AND p.t >= s.t AND c.t >= p.t) AS n4,
              COUNT(*) FILTER (WHERE s.t >= v.t AND p.t >= s.t AND c.t >= p.t AND b.t >= c.t) AS n5
            FROM v LEFT JOIN s USING (user_id) LEFT JOIN p USING (user_id) LEFT JOIN c USING (user_id) LEFT JOIN b USING (user_id)
            GROUP BY 1 ORDER BY 1""", f.params())
        return assemble_funnel(rows)

    def cohorts(self, f: Filters) -> dict:
        a = f.attr_sql("e")
        rows = run(self.e, f"""WITH first AS (SELECT e.user_id, date_trunc('month', MIN(e.event_timestamp))::date AS cm FROM events e WHERE true{a} GROUP BY e.user_id),
            act AS (SELECT DISTINCT e.user_id, date_trunc('month', e.event_timestamp)::date AS am FROM events e WHERE DATE(e.event_timestamp) <= :e{a}),
            mx AS (SELECT date_trunc('month', MAX(event_timestamp))::date AS lm FROM events)
            SELECT first.cm AS cohort,
                   ((EXTRACT(YEAR FROM act.am)*12 + EXTRACT(MONTH FROM act.am)) - (EXTRACT(YEAR FROM first.cm)*12 + EXTRACT(MONTH FROM first.cm)))::int AS off,
                   COUNT(*) AS users,
                   ((EXTRACT(YEAR FROM (SELECT lm FROM mx))*12 + EXTRACT(MONTH FROM (SELECT lm FROM mx))) - (EXTRACT(YEAR FROM first.cm)*12 + EXTRACT(MONTH FROM first.cm)))::int AS maxoff
            FROM first JOIN act USING (user_id)
            WHERE DATE(first.cm) BETWEEN date_trunc('month', CAST(:s AS date)) AND :e
            GROUP BY 1, 2, 4 ORDER BY 1, 2""", f.params())
        return assemble_cohorts(rows)

    def ab(self, f: Filters) -> dict:
        rows = run(self.e, f"""SELECT e.experiment_group, COUNT(DISTINCT e.user_id) FILTER (WHERE e.event_type='website_visit') AS users,
                COUNT(DISTINCT e.user_id) FILTER (WHERE e.event_type='purchase') AS converters
                FROM events e {self._w(f)} GROUP BY 1""", f.params())
        return assemble_ab(rows)

    def behavior(self, f: Filters) -> dict:
        p, w = f.params(), self._w(f)
        dims = {}
        for key, col in (("device", "device_type"), ("traffic_source", "traffic_source"), ("country", "country")):
            dims[key] = run(self.e, f"""SELECT e.{col} AS name, COUNT(DISTINCT e.user_id) AS users,
                COUNT(DISTINCT e.user_id) FILTER (WHERE e.event_type='website_visit') AS visitors,
                COUNT(DISTINCT e.user_id) FILTER (WHERE e.event_type='purchase') AS purchasers, COUNT(*) AS events,
                COALESCE(SUM(e.revenue),0) AS revenue FROM events e {w} GROUP BY 1 ORDER BY 2 DESC""", p)
        sess = run(self.e, f"""SELECT COUNT(*) AS sessions, COUNT(DISTINCT user_id) AS users, AVG(n) AS avg_events, AVG(dur) FILTER (WHERE n > 1) AS avg_duration,
                COUNT(*) FILTER (WHERE n > 1 AND dur < 60) AS b1, COUNT(*) FILTER (WHERE n > 1 AND dur >= 60 AND dur < 180) AS b2,
                COUNT(*) FILTER (WHERE n > 1 AND dur >= 180 AND dur < 600) AS b3, COUNT(*) FILTER (WHERE n > 1 AND dur >= 600) AS b4
                FROM (SELECT e.session_id, e.user_id, COUNT(*) AS n, EXTRACT(EPOCH FROM MAX(e.event_timestamp)-MIN(e.event_timestamp)) AS dur
                      FROM events e WHERE true{f.attr_sql('e')} GROUP BY e.session_id, e.user_id
                      HAVING DATE(MIN(e.event_timestamp)) BETWEEN :s AND :e) t""", p)[0]
        prod = run(self.e, f"""SELECT date_trunc('month', e.event_timestamp)::date AS m, e.product_id,
                COUNT(*) FILTER (WHERE e.event_type='product_view') AS views, COUNT(*) FILTER (WHERE e.event_type='add_to_cart') AS carts,
                COUNT(*) FILTER (WHERE e.event_type='purchase') AS purchases
                FROM events e {w} AND e.product_id IS NOT NULL GROUP BY 1, 2""", p)
        return assemble_behavior(dims, sess, prod)


def assemble_behavior(dims, sess, prod) -> dict:
    def clean(rows):
        return [{"name": r["name"], "users": r["users"], "visitors": r["visitors"], "purchasers": r["purchasers"], "events": r["events"],
                 "revenue": r["revenue"], "conversion_rate": (r["purchasers"] / r["visitors"]) if r["visitors"] else None}
                for r in sorted(rows, key=lambda r: (-r["users"], r["name"]))]
    totals: dict[str, float] = {}
    for r in prod:
        totals[r["product_id"]] = totals.get(r["product_id"], 0) + r["views"]
    top = [k for k, _ in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))[:5]]
    trend = sorted(({"month": str(r["m"]), "product_id": r["product_id"], "views": r["views"], "carts": r["carts"], "purchases": r["purchases"]}
                    for r in prod if r["product_id"] in top), key=lambda r: (r["month"], r["product_id"]))
    return {"device": clean(dims["device"]), "traffic_source": clean(dims["traffic_source"]), "country": clean(dims["country"]),
            "sessions": {"sessions": sess["sessions"], "users": sess["users"],
                         "sessions_per_user": sess["sessions"] / sess["users"] if sess["users"] else None,
                         "avg_events_per_session": sess["avg_events"], "avg_duration_s": sess["avg_duration"],
                         "duration_buckets": {"<1 min": sess["b1"], "1-3 min": sess["b2"], "3-10 min": sess["b3"], ">10 min": sess["b4"]}},
            "product_trend": trend, "top_products": top}


# ------------------------------------------------------------------ V2: optimised
class V2Optimised:
    name = "v2_optimised"

    def __init__(self, engine: Engine):
        self.e = engine

    def _w(self, f: Filters, col: str = "event_date") -> str:
        return f"WHERE {col} BETWEEN :s AND :e" + f.attr_sql()

    def overview(self, f: Filters) -> dict:
        p, w = f.params(), self._w(f)
        daily = run(self.e, f"""SELECT event_date AS d, COUNT(*) AS dau, SUM(events)::int AS events, SUM(purchases)::int AS purchases, SUM(revenue) AS revenue
                FROM mv_user_day {w} GROUP BY 1 ORDER BY 1""", p)
        tot = one(self.e, f"""SELECT COUNT(DISTINCT user_id) AS active_users, COUNT(DISTINCT user_id) FILTER (WHERE visits > 0) AS visitors,
                COUNT(DISTINCT user_id) FILTER (WHERE purchases > 0) AS purchasers, COALESCE(SUM(purchases),0)::int AS purchases,
                COALESCE(SUM(revenue),0) AS revenue FROM mv_user_day {w}""", p)
        rep = one(self.e, f"""SELECT COUNT(*) AS repeaters FROM (SELECT user_id FROM mv_user_day {w} GROUP BY user_id HAVING SUM(purchases) >= 2) t""", p)
        mp = {**p, "m0": max(f.start, f.end - timedelta(days=29))}
        mau = one(self.e, f"SELECT COUNT(DISTINCT user_id) AS mau FROM mv_user_day WHERE event_date BETWEEN :m0 AND :e{f.attr_sql()}", mp)
        prev, cur = _last_complete_months(f)
        cp = {**p, "p0": max(prev, f.start), "p1": min(_month_end(prev), f.end), "c0": max(cur, f.start), "c1": min(_month_end(cur), f.end)}
        churn = one(self.e, f"""WITH a AS (SELECT DISTINCT user_id FROM mv_user_day WHERE event_date BETWEEN :p0 AND :p1{f.attr_sql()}),
                b AS (SELECT DISTINCT user_id FROM mv_user_day WHERE event_date BETWEEN :c0 AND :c1)
                SELECT (SELECT COUNT(*) FROM a) AS prev_active, (SELECT COUNT(*) FROM a JOIN b USING (user_id)) AS retained""", cp)
        sess = one(self.e, f"""SELECT AVG(duration_s) AS avg_duration FROM mv_session
                WHERE n_events > 1 AND started_at >= :s AND started_at < CAST(:e AS date) + 1{f.attr_sql()}""", p)
        return assemble_overview(daily, tot, rep, mau, churn, sess)

    def funnel(self, f: Filters) -> dict:
        rows = run(self.e, f"""SELECT date_trunc('month', t_visit)::date AS m, COUNT(*) AS n1,
              COUNT(*) FILTER (WHERE t_signup >= t_visit) AS n2,
              COUNT(*) FILTER (WHERE t_signup >= t_visit AND t_view >= t_signup) AS n3,
              COUNT(*) FILTER (WHERE t_signup >= t_visit AND t_view >= t_signup AND t_cart >= t_view) AS n4,
              COUNT(*) FILTER (WHERE t_signup >= t_visit AND t_view >= t_signup AND t_cart >= t_view AND t_purchase >= t_cart) AS n5
            FROM mv_user_stage WHERE t_visit >= :s AND t_visit < CAST(:e AS date) + 1{f.attr_sql()} GROUP BY 1 ORDER BY 1""", f.params())
        return assemble_funnel(rows)

    def cohorts(self, f: Filters) -> dict:
        a = f.attr_sql()
        rows = run(self.e, f"""WITH first AS (SELECT user_id, date_trunc('month', t_first)::date AS cm FROM mv_user_stage WHERE true{a}),
            act AS (SELECT DISTINCT user_id, date_trunc('month', event_date)::date AS am FROM mv_user_day WHERE event_date <= :e{a}),
            mx AS (SELECT date_trunc('month', MAX(event_date))::date AS lm FROM mv_user_day)
            SELECT first.cm AS cohort,
                   ((EXTRACT(YEAR FROM act.am)*12 + EXTRACT(MONTH FROM act.am)) - (EXTRACT(YEAR FROM first.cm)*12 + EXTRACT(MONTH FROM first.cm)))::int AS off,
                   COUNT(*) AS users,
                   ((EXTRACT(YEAR FROM (SELECT lm FROM mx))*12 + EXTRACT(MONTH FROM (SELECT lm FROM mx))) - (EXTRACT(YEAR FROM first.cm)*12 + EXTRACT(MONTH FROM first.cm)))::int AS maxoff
            FROM first JOIN act USING (user_id)
            WHERE first.cm BETWEEN date_trunc('month', CAST(:s AS date)) AND :e
            GROUP BY 1, 2, 4 ORDER BY 1, 2""", f.params())
        return assemble_cohorts(rows)

    def ab(self, f: Filters) -> dict:
        rows = run(self.e, f"""SELECT experiment_group, COUNT(DISTINCT user_id) FILTER (WHERE visits > 0) AS users,
                COUNT(DISTINCT user_id) FILTER (WHERE purchases > 0) AS converters FROM mv_user_day {self._w(f)} GROUP BY 1""", f.params())
        return assemble_ab(rows)

    def behavior(self, f: Filters) -> dict:
        p, w = f.params(), self._w(f)
        dims = {}
        for key, col in (("device", "device_type"), ("traffic_source", "traffic_source"), ("country", "country")):
            dims[key] = run(self.e, f"""SELECT {col} AS name, COUNT(DISTINCT user_id) AS users, COUNT(DISTINCT user_id) FILTER (WHERE visits > 0) AS visitors,
                COUNT(DISTINCT user_id) FILTER (WHERE purchases > 0) AS purchasers, SUM(events)::int AS events, COALESCE(SUM(revenue),0) AS revenue
                FROM mv_user_day {w} GROUP BY 1 ORDER BY 2 DESC""", p)
        sess = run(self.e, f"""SELECT COUNT(*) AS sessions, COUNT(DISTINCT user_id) AS users, AVG(n_events) AS avg_events,
                AVG(duration_s) FILTER (WHERE n_events > 1) AS avg_duration,
                COUNT(*) FILTER (WHERE n_events > 1 AND duration_s < 60) AS b1, COUNT(*) FILTER (WHERE n_events > 1 AND duration_s >= 60 AND duration_s < 180) AS b2,
                COUNT(*) FILTER (WHERE n_events > 1 AND duration_s >= 180 AND duration_s < 600) AS b3, COUNT(*) FILTER (WHERE n_events > 1 AND duration_s >= 600) AS b4
                FROM mv_session WHERE started_at >= :s AND started_at < CAST(:e AS date) + 1{f.attr_sql()}""", p)[0]
        prod = run(self.e, f"""SELECT date_trunc('month', event_date)::date AS m, product_id, SUM(views)::int AS views, SUM(carts)::int AS carts,
                SUM(purchases)::int AS purchases FROM mv_product_day {w} GROUP BY 1, 2""", p)
        return assemble_behavior(dims, sess, prod)
