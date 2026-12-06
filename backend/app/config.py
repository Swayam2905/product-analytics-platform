import os
from urllib.parse import quote_plus

from dotenv import load_dotenv

load_dotenv()


def database_url() -> str:
    user, pwd = os.environ.get("PG_USER", "postgres"), os.environ.get("PG_PASSWORD", "")
    auth = quote_plus(user) + (":" + quote_plus(pwd) if pwd else "")
    return (f"postgresql+psycopg://{auth}@{os.environ.get('PG_HOST', 'localhost')}:"
            f"{os.environ.get('PG_PORT', '5432')}/{os.environ.get('PRODUCT_DB', 'product_analytics')}")
