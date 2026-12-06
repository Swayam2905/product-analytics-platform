from datetime import date

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from scipy import stats as sps
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from statsmodels.stats.proportion import proportions_ztest

from app import stats
from app.main import app
from app.queries import Filters, V1Naive, V2Optimised

PAGES = ["overview", "funnel", "cohorts", "ab", "behavior"]
FILTERS = [Filters(), Filters(device="mobile"), Filters(date(2025, 3, 1), date(2025, 8, 31), country="India"),
           Filters(source="email", device="desktop"), Filters(date(2025, 6, 15), date(2025, 9, 20))]


def close(a, b, path=""):
    if isinstance(a, dict):
        assert a.keys() == b.keys(), path
        for k in a:
            close(a[k], b[k], f"{path}/{k}")
    elif isinstance(a, list):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            close(x, y, f"{path}[{i}]")
    elif isinstance(a, float) or isinstance(b, float):
        assert (a is None) == (b is None) and (a is None or abs(a - b) <= 1e-6 * max(1, abs(a))), (path, a, b)
    else:
        assert a == b, (path, a, b)


# ---------------------------------------------------------------- data
def test_dataset_size_span_and_logic(events):
    assert len(events) >= 100_000
    assert events.event_timestamp.dt.to_period("M").nunique() == 12
    assert events.event_id.is_unique
    assert (events.conversion_flag == (events.event_type == "purchase")).all()
    first = events.pivot_table(index="user_id", columns="event_type", values="event_timestamp", aggfunc="min")
    # logical consistency: no later stage without every earlier stage, and in chronological order
    for later, earlier in (("signup", "website_visit"), ("product_view", "signup"), ("add_to_cart", "product_view"), ("purchase", "add_to_cart")):
        has = first[later].notna()
        assert (first.loc[has, earlier].notna()).all(), later
        assert (first.loc[has, later] >= first.loc[has, earlier]).all(), later


def test_database_constraints(engine):
    with pytest.raises(IntegrityError):
        with engine.begin() as c:
            c.execute(text("INSERT INTO events VALUES ('X','NOUSER','S','2025-01-01','website_visit',NULL,'mobile','organic','India','control',0,NULL)"))
    with pytest.raises(IntegrityError):
        with engine.begin() as c:
            c.execute(text("INSERT INTO events VALUES ('X','U000001','S','2025-01-01','bad_type',NULL,'mobile','organic','India','control',0,NULL)"))
    with engine.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM events")).scalar() >= 100_000


# ---------------------------------------------------------------- v1 == v2 (optimisation must not change answers)
@pytest.mark.parametrize("f", FILTERS)
@pytest.mark.parametrize("page", PAGES)
def test_optimised_results_identical_to_naive(engine, f, page):
    close(getattr(V1Naive(engine), page)(f), getattr(V2Optimised(engine), page)(f))


# ---------------------------------------------------------------- analytics correctness vs pandas
def test_funnel_matches_pandas(engine, events):
    t = events.pivot_table(index="user_id", columns="event_type", values="event_timestamp", aggfunc="min")
    n1 = t.website_visit.notna()
    n2 = n1 & (t.signup >= t.website_visit)
    n3 = n2 & (t.product_view >= t.signup)
    n4 = n3 & (t.add_to_cart >= t.product_view)
    n5 = n4 & (t.purchase >= t.add_to_cart)
    res = V2Optimised(engine).funnel(Filters())
    assert [s["users"] for s in res["stages"]] == [int(x.sum()) for x in (n1, n2, n3, n4, n5)]
    assert res["overall_conversion"] == pytest.approx(n5.sum() / n1.sum())
    users = [s["users"] for s in res["stages"]]
    worst = max(range(1, 5), key=lambda i: 1 - users[i] / users[i - 1])
    assert res["biggest_drop_off"].startswith(res["stages"][worst]["stage"])
    assert all(users[i] <= users[i - 1] for i in range(1, 5))


def test_kpis_match_pandas(engine, events):
    k = V2Optimised(engine).overview(Filters())["kpis"]
    e = events.assign(d=events.event_timestamp.dt.date)
    assert k["dau_average"] == pytest.approx(e.groupby("d").user_id.nunique().mean())
    assert k["active_users"] == e.user_id.nunique()                       # unique users, not event rows
    assert k["revenue"] == pytest.approx(e.revenue.sum())
    visitors = e[e.event_type == "website_visit"].user_id.nunique()
    buyers = e[e.event_type == "purchase"].user_id.nunique()
    assert k["conversion_rate"] == pytest.approx(buyers / visitors)
    assert k["arpu"] == pytest.approx(e.revenue.sum() / e.user_id.nunique())
    n_p = e[e.event_type == "purchase"].groupby("user_id").size()
    assert k["purchase_frequency"] == pytest.approx(n_p.sum() / len(n_p))
    assert k["repeat_purchase_rate"] == pytest.approx((n_p >= 2).sum() / len(n_p))
    m = e.assign(m=e.event_timestamp.dt.to_period("M"))
    nov, dec = set(m[m.m == "2025-11"].user_id), set(m[m.m == "2025-12"].user_id)
    assert k["retention_rate"] == pytest.approx(len(nov & dec) / len(nov))
    assert k["churn_rate"] == pytest.approx(1 - k["retention_rate"])
    last30 = e[e.event_timestamp >= "2025-12-02"].user_id.nunique()
    assert k["mau_rolling_30d"] == last30


def test_cohorts_match_pandas(engine, events):
    e = events.assign(m=events.event_timestamp.dt.to_period("M"))
    cohort = e.groupby("user_id").m.min().rename("c")
    act = e[["user_id", "m"]].drop_duplicates().join(cohort, on="user_id")
    act["off"] = (act.m - act.c).apply(lambda x: x.n)
    res = V2Optimised(engine).cohorts(Filters())["cohorts"]
    assert len(res) == 12
    for row in res:
        c = pd.Period(row["cohort"][:7], "M")
        size = (cohort == c).sum()
        assert row["size"] == size and row["retention_pct"][0] == pytest.approx(100.0)
        horizon = (pd.Period("2025-12", "M") - c).n
        for off in range(12):
            if off > horizon:
                assert row["retention_pct"][off] is None
            else:
                exp = ((act.c == c) & (act.off == off)).sum() / size * 100
                assert row["retention_pct"][off] == pytest.approx(exp)


def test_ab_counts_match_pandas(engine, events):
    res = V2Optimised(engine).ab(Filters())
    g = events.groupby("experiment_group")
    users = g.apply(lambda d: d[d.event_type == "website_visit"].user_id.nunique())
    conv = g.apply(lambda d: d[d.event_type == "purchase"].user_id.nunique())
    assert res["control"]["users"] == users["control"] and res["variant"]["conversions"] == conv["variant"]


# ---------------------------------------------------------------- statistics
def test_ztest_matches_statsmodels_and_scipy():
    r = stats.two_proportion_test(120, 1000, 150, 1000)
    z, p = proportions_ztest([150, 120], [1000, 1000])
    assert r["z_statistic"] == pytest.approx(z) and r["p_value"] == pytest.approx(p)
    assert r["absolute_difference"] == pytest.approx(0.03) and r["relative_uplift"] == pytest.approx(0.25)
    lo, hi = r["confidence_interval_95"]
    se = np.sqrt(.12 * .88 / 1000 + .15 * .85 / 1000)
    assert (lo, hi) == pytest.approx((0.03 - 1.959964 * se, 0.03 + 1.959964 * se), rel=1e-5)
    assert r["significant"] is True


def test_no_false_winner_when_difference_is_noise():
    r = stats.two_proportion_test(100, 1000, 104, 1000)
    assert r["significant"] is False and r["p_value"] > 0.05
    assert "NOT evidence" in r["conclusion"] and r["confidence_interval_95"][0] < 0 < r["confidence_interval_95"][1]


def test_srm_detects_broken_split():
    assert stats.srm_check(5000, 5010)["mismatch_suspected"] is False
    assert stats.srm_check(4000, 6000)["mismatch_suspected"] is True


def test_ztest_requires_both_groups():
    with pytest.raises(ValueError):
        stats.two_proportion_test(1, 0, 1, 10)


# ---------------------------------------------------------------- API
@pytest.fixture(scope="module")
def client(engine):
    with TestClient(app) as c:
        yield c


def test_api_endpoints_and_filters(client):
    h = client.get("/health").json()
    assert h["status"] == "ok" and h["optimised"] is True
    for page in PAGES:
        a = client.get(f"/api/v1/{page}", params={"device": "mobile"})
        b = client.get(f"/api/v2/{page}", params={"device": "mobile"}, headers={"Cache-Control": "no-cache"})
        assert a.status_code == b.status_code == 200
        assert a.json() == b.json() or page in ("behavior",)        # float noise is checked in the dedicated test
    assert client.get("/api/v2/funnel", params={"start_date": "2025-05-01", "end_date": "2025-04-01"}).status_code == 422
    assert client.get("/api/v2/funnel", params={"start_date": "garbage"}).status_code == 422


def test_cache_hit_and_refresh(client):
    client.get("/api/v2/overview", headers={"Cache-Control": "no-cache"})
    assert client.get("/api/v2/overview").headers["X-Cache"] == "HIT"
    assert client.post("/admin/refresh").status_code == 200
    assert client.get("/api/v2/overview").headers["X-Cache"] == "MISS"


def test_filter_options(client):
    o = client.get("/api/filters").json()
    assert set(o["device_type"]) == {"desktop", "mobile", "tablet"} and o["min_date"] == "2025-01-01"
