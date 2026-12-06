"""Generate the product-analytics demo dataset (SYNTHETIC, seed 11): 12 months of user events.

Journeys are logically ordered. Funnel: website_visit -> signup -> product_view -> add_to_cart -> purchase.
Visitors who do not sign up only produce website_visit events (the product is members-only), so a later
stage can never exist without every earlier stage. Purchases may happen in a later session (cart return).
Users return in later months with decaying probability, which produces real retention cohorts.
The experiment ("variant") has a built-in +15% relative lift on cart->purchase probability; whether the
A/B test DETECTS it is left to the statistics (it can legitimately miss it).
"""
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).resolve().parents[1] / "data"
DATA.mkdir(exist_ok=True)
SEED, N_USERS = 11, 20_000
START, END = pd.Timestamp("2025-01-01"), pd.Timestamp("2025-12-31")
COUNTRIES = ["India", "USA", "UK", "Germany", "UAE", "Brazil"]
DEVICES = ["mobile", "desktop", "tablet"]
SOURCES = ["organic", "paid_search", "social", "email", "direct"]


def build() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    rng = np.random.default_rng(SEED)
    products = pd.DataFrame({"product_id": [f"PR{i:02d}" for i in range(1, 31)],
                             "product_name": [f"Product {i}" for i in range(1, 31)],
                             "price": np.round(rng.uniform(12, 220, 30), 2)})
    pop = rng.lognormal(0, 0.7, 30); pop /= pop.sum()

    n_days = (END - START).days + 1
    month_w = np.linspace(0.6, 1.5, 12)                                   # growing acquisition
    month = rng.choice(12, N_USERS, p=month_w / month_w.sum())
    start_dates = []
    for m in range(12):
        first = pd.Timestamp(2025, m + 1, 1)
        dim = first.days_in_month
        k = int((month == m).sum())
        start_dates += list(first + pd.to_timedelta(rng.integers(0, dim, k), unit="D"))
    start_dates = pd.DatetimeIndex(start_dates)
    users = pd.DataFrame({
        "user_id": [f"U{i:06d}" for i in range(1, N_USERS + 1)],
        "first_seen_date": start_dates.sort_values(),
        "country": rng.choice(COUNTRIES, N_USERS, p=[.40, .20, .10, .10, .08, .12]),
        "device_type": rng.choice(DEVICES, N_USERS, p=[.56, .37, .07]),
        "traffic_source": rng.choice(SOURCES, N_USERS, p=[.30, .25, .20, .10, .15]),
        "experiment_group": rng.choice(["control", "variant"], N_USERS),
    })
    src_signup = users.traffic_source.map({"organic": .46, "paid_search": .40, "social": .30, "email": .62, "direct": .55})
    dev_buy = users.device_type.map({"mobile": .85, "desktop": 1.15, "tablet": 1.0})
    p_signup = src_signup.to_numpy()
    p_view = 0.82
    p_cart = 0.40
    p_buy = 0.42 * dev_buy.to_numpy() * np.where(users.experiment_group == "variant", 1.15, 1.0)

    rows = []
    sess_counter = 0

    def add(uid, sid, ts, etype, pid=None, rev=None):
        rows.append((uid, sid, ts, etype, pid, rev))

    for i, u in enumerate(users.itertuples(index=False)):
        base = pd.Timestamp(u.first_seen_date) + pd.Timedelta(hours=int(rng.integers(6, 23)),
                                                              minutes=int(rng.integers(0, 60)))
        sess_counter += 1
        sid = f"S{sess_counter:07d}"
        t = base
        add(u.user_id, sid, t, "website_visit")
        signed = rng.random() < p_signup[i]
        pending_cart = None
        if signed:
            t += pd.Timedelta(seconds=int(rng.integers(40, 240)))
            add(u.user_id, sid, t, "signup")
            if rng.random() < p_view:
                n_views = 1 + int(rng.geometric(0.45)) - 1
                carted = False
                for _ in range(n_views):
                    t += pd.Timedelta(seconds=int(rng.integers(20, 150)))
                    pid = products.product_id.iloc[rng.choice(30, p=pop)]
                    add(u.user_id, sid, t, "product_view", pid)
                    if not carted and rng.random() < p_cart:
                        carted = True
                        t += pd.Timedelta(seconds=int(rng.integers(15, 90)))
                        add(u.user_id, sid, t, "add_to_cart", pid)
                        pending_cart = pid
                if pending_cart and rng.random() < p_buy[i]:
                    later = rng.random() < 0.3                           # purchase in a later session
                    if later:
                        sess_counter += 1
                        sid2 = f"S{sess_counter:07d}"
                        t2 = t + pd.Timedelta(days=int(rng.integers(1, 6)), hours=int(rng.integers(0, 6)))
                        t2 = min(t2, END + pd.Timedelta(hours=23))
                        add(u.user_id, sid2, t2, "website_visit")
                        t2 += pd.Timedelta(seconds=int(rng.integers(20, 120)))
                        price = products.set_index("product_id").price[pending_cart]
                        add(u.user_id, sid2, t2, "purchase", pending_cart, round(price * int(rng.integers(1, 4)), 2))
                    else:
                        t += pd.Timedelta(seconds=int(rng.integers(30, 200)))
                        price = products.set_index("product_id").price[pending_cart]
                        add(u.user_id, sid, t, "purchase", pending_cart, round(price * int(rng.integers(1, 4)), 2))
        # returning months
        ret0 = 0.50 if signed else 0.12
        first_month = base.month - 1
        for m in range(first_month + 1, 12):
            age = m - first_month
            if rng.random() < ret0 * (0.78 ** (age - 1)):
                for _ in range(int(rng.integers(1, 4))):
                    d = pd.Timestamp(2025, m + 1, 1) + pd.Timedelta(days=int(rng.integers(0, pd.Timestamp(2025, m + 1, 1).days_in_month)),
                                                                   hours=int(rng.integers(6, 23)), minutes=int(rng.integers(0, 60)))
                    sess_counter += 1
                    sid = f"S{sess_counter:07d}"
                    add(u.user_id, sid, d, "website_visit")
                    if signed:
                        n_v = int(rng.integers(0, 4))
                        for _v in range(n_v):
                            d += pd.Timedelta(seconds=int(rng.integers(20, 150)))
                            pid = products.product_id.iloc[rng.choice(30, p=pop)]
                            add(u.user_id, sid, d, "product_view", pid)
                        if n_v > 0 and rng.random() < 0.10:      # a cart needs a product viewed in this session
                            d += pd.Timedelta(seconds=60)
                            add(u.user_id, sid, d, "add_to_cart", pid)
                            if rng.random() < 0.55 * dev_buy.iloc[i] * (1.15 if u.experiment_group == "variant" else 1):
                                d += pd.Timedelta(seconds=90)
                                price = products.set_index("product_id").price[pid]
                                add(u.user_id, sid, d, "purchase", pid, round(price * int(rng.integers(1, 3)), 2))
    ev = pd.DataFrame(rows, columns=["user_id", "session_id", "event_timestamp", "event_type", "product_id", "revenue"])
    ev = ev[ev.event_timestamp < END + pd.Timedelta(days=1)].sort_values(["event_timestamp", "user_id"]).reset_index(drop=True)
    ev.insert(0, "event_id", [f"E{i:08d}" for i in range(1, len(ev) + 1)])
    ev = ev.merge(users[["user_id", "device_type", "traffic_source", "country", "experiment_group"]], on="user_id")
    ev["conversion_flag"] = (ev.event_type == "purchase").astype(int)
    ev = ev.sort_values("event_id").reset_index(drop=True)
    users = users[users.user_id.isin(ev.user_id.unique())]
    return users, products, ev[["event_id", "user_id", "session_id", "event_timestamp", "event_type", "product_id",
                                "device_type", "traffic_source", "country", "experiment_group", "conversion_flag", "revenue"]]


if __name__ == "__main__":
    u, p, e = build()
    u.to_csv(DATA / "users.csv", index=False); p.to_csv(DATA / "products.csv", index=False)
    e.to_csv(DATA / "events.csv", index=False)
    print(len(u), "users;", len(e), "events;", e.event_timestamp.min(), "->", e.event_timestamp.max())
    print(e.event_type.value_counts().to_string())
