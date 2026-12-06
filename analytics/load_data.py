"""Create schema and bulk-load users, products and events with COPY (fast, transactional)."""
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app import db  # noqa: E402


def main(optimize: bool = False) -> None:
    eng = db.get_engine()
    db.run_sql_file(eng, "schema.sql")
    with eng.begin() as c:
        c.exec_driver_sql("TRUNCATE events, products, users CASCADE")
    raw = eng.raw_connection()
    try:
        cur = raw.cursor()
        for table, cols, f in (("users", None, "users.csv"), ("products", None, "products.csv"), ("events", None, "events.csv")):
            df = pd.read_csv(ROOT / "data" / f)
            df = df.astype(object).where(df.notna(), None)
            names = ", ".join(df.columns)
            with cur.copy(f"COPY {table} ({names}) FROM STDIN") as cp:
                for row in df.itertuples(index=False, name=None):
                    cp.write_row(row)
        raw.commit()
    finally:
        raw.close()
    if optimize:
        db.run_sql_file(eng, "optimize.sql")
    with eng.connect() as c:
        print("events:", c.exec_driver_sql("SELECT COUNT(*) FROM events").scalar())


if __name__ == "__main__":
    main(optimize="--optimize" in sys.argv)
