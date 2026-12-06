import logging
from functools import lru_cache
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from .config import database_url

log = logging.getLogger("product.db")
SQL_DIR = Path(__file__).resolve().parents[2] / "database"


@lru_cache
def get_engine() -> Engine:
    return create_engine(database_url(), pool_size=5, max_overflow=5, pool_pre_ping=True)


def run_sql_file(engine: Engine, name: str) -> None:
    with engine.begin() as c:
        c.exec_driver_sql((SQL_DIR / name).read_text())


def optimised(engine: Engine) -> bool:
    with engine.connect() as c:
        return bool(c.execute(text("SELECT to_regclass('public.mv_user_day') IS NOT NULL")).scalar())
