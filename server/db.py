import hashlib
import logging
import re
from contextlib import contextmanager
from pathlib import Path
from psycopg2 import Error as DBError
from psycopg2.extras import RealDictCursor      # rows come back as dicts: row['name']
from psycopg2.pool import ThreadedConnectionPool

__all__ = ['DBError', 'init_pool', 'run_migrations', 'transaction', 'fetch_one', 'fetch_all', 'execute']

logger = logging.getLogger(__name__)

# set by init_pool()
_pool = None

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
MIGRATION_NAME = re.compile(r"^\d{3}_[a-z0-9_]+\.sql$")     # three digits, then lowercase words, like 002_add_unread.sql
MIGRATION_LOCK_ID = 727001      # any fixed number, every server uses the same one


# psycopg2 doesn't understand "+psycopg2" in the url, so take it out
def _dsn(url):
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Add it to server/.env")
    return url.replace("postgresql+psycopg2://", "postgresql://", 1)


# opens the connection pool once at startup
def init_pool(url, minconn=1, maxconn=10):
    global _pool
    if _pool is None:
        _pool = ThreadedConnectionPool(minconn, maxconn, _dsn(url))


# Runs the .sql files in server/migrations/ that this database hasn't had yet, in order,
# and returns their names. Everything from one startup is saved together or not at all.
# Files can't use CREATE INDEX CONCURRENTLY because they run in a transaction.
def run_migrations(directory=None):
    # every .sql file in the folder, in number order
    files = sorted(Path(directory or MIGRATIONS_DIR).glob("*.sql"))
    # check every name before touching the database
    for path in files:
        if not MIGRATION_NAME.match(path.name):
            raise RuntimeError(f"Bad migration file name '{path.name}'. Use a name like 002_add_something.sql")

    ran = []
    with transaction() as cur:
        # one server at a time, the others wait here
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_ID,))
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                name       TEXT PRIMARY KEY,
                checksum   TEXT NOT NULL,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        # what has already been applied: {file name: checksum}
        cur.execute("SELECT name, checksum FROM schema_migrations")
        done = {row["name"]: row["checksum"] for row in cur.fetchall()}

        # a file that was applied before but is gone from the folder
        missing = sorted(set(done) - {path.name for path in files})
        if missing:
            raise RuntimeError(f"Migration file(s) already applied but now missing: {', '.join(missing)}")

        for path in files:
            # normalize the BOM and line endings so the checksum matches on Windows and Linux
            sql = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
            checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()

            # already applied: the file must still match what was run
            if path.name in done:
                if done[path.name] != checksum:
                    raise RuntimeError(
                        f"Migration {path.name} was edited after it was applied. "
                        "Undo the edit and put the change in a new migration file."
                    )
                continue

            # new file: run it, then record it
            cur.execute(sql)
            cur.execute(
                "INSERT INTO schema_migrations (name, checksum) VALUES (%s, %s)",
                (path.name, checksum)
            )
            ran.append(path.name)
            logger.info("Applied migration %s", path.name)

    return ran


# one transaction: saved if the block finishes, undone if it raises
@contextmanager
def transaction():
    conn = _pool.getconn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            yield cur
        conn.commit()
    except Exception:
        # something failed, so undo everything from this block
        conn.rollback()
        raise
    finally:
        # always hand the connection back
        _pool.putconn(conn)


# Pass values through params (%s), never f-strings, so user input can't run as SQL

# first matching row as a dict, or None
def fetch_one(sql, params=()):
    with transaction() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


# all matching rows as a list of dicts
def fetch_all(sql, params=()):
    with transaction() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


# INSERT, UPDATE or DELETE, returns how many rows changed
def execute(sql, params=()):
    with transaction() as cur:
        cur.execute(sql, params)
        return cur.rowcount