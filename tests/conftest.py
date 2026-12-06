import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
os.environ["PRODUCT_DB"] = "product_test"
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "analytics"))

import psycopg  # noqa: E402

from app import db  # noqa: E402
from app.config import database_url  # noqa: E402


@pytest.fixture(scope="session")
def engine():
    admin = database_url().replace("postgresql+psycopg", "postgresql").rsplit("/", 1)[0] + "/postgres"
    with psycopg.connect(admin, autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname='product_test'").fetchone():
            c.execute("CREATE DATABASE product_test")
    import load_data
    db.run_sql_file(db.get_engine(), "deoptimize.sql") if False else None
    load_data.main(optimize=True)
    db.run_sql_file(db.get_engine(), "refresh.sql")
    return db.get_engine()


@pytest.fixture(scope="session")
def events():
    import pandas as pd
    return pd.read_csv(ROOT / "data" / "events.csv", parse_dates=["event_timestamp"])
