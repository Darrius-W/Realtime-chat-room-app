from contextlib import contextmanager
from pathlib import Path
from psycopg2 import Error as DBError
from psycopg2.extras import RealDictCursor      # rows come back as dicts: row['name']
from psycopg2.pool import ThreadedConnectionPool

__all__ = ['DBError', 'init_pool', 'init_schema', 'transaction', 'fetch_one', 'fetch_all', 'execute']

_pool = None


# psycopg2 doesn't understand the "+psycopg2" part of the URL in .env, so remove it
def _dsn(url):
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Add it to server/.env")
    return url.replace("postgresql+psycopg2://", "postgresql://", 1)


# Opens a few database connections once at startup and reuses them for every query
def init_pool(url, minconn=1, maxconn=10):
    global _pool
    if _pool is None:
        _pool = ThreadedConnectionPool(minconn, maxconn, _dsn(url))


# Creates any missing tables from schema.sql (existing tables and data are left alone)
def init_schema():
    sql = (Path(__file__).parent / "schema.sql").read_text()
    with transaction() as cur:
        cur.execute(sql)


# Borrows a connection for one `with` block: saves the changes if it finishes cleanly,
# undoes them if an error is raised, and always returns the connection to the pool
@contextmanager
def transaction():
    conn = _pool.getconn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _pool.putconn(conn)


# Pass values through `params` (the %s marks), never f-strings, so user input can't run as SQL

# The first matching row as a dict, or None
def fetch_one(sql, params=()):
    with transaction() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


# Every matching row, as a list of dicts
def fetch_all(sql, params=()):
    with transaction() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


# For INSERT, UPDATE and DELETE; returns how many rows changed
def execute(sql, params=()):
    with transaction() as cur:
        cur.execute(sql, params)
        return cur.rowcount