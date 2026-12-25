import threading
import time

import pytest

from server.db import (
    DBError, MIGRATION_LOCK_ID, execute, fetch_all, fetch_one, run_migrations, transaction,
)


@pytest.fixture
def folder(tmp_path):
    # empty folder + empty checklist for each test, real migrations restored after
    execute("DROP TABLE IF EXISTS schema_migrations")
    yield tmp_path
    execute("DROP TABLE IF EXISTS schema_migrations, scratch_a, scratch_b CASCADE")
    run_migrations()


# creates a migration file in the temp folder
def write(folder, name, sql):
    (folder / name).write_text(sql, encoding="utf-8")


# to_regclass gives NULL when the table doesn't exist
def table_exists(name):
    return fetch_one("SELECT to_regclass(%s) AS found", (name,))["found"] is not None


# names of the migrations recorded as applied
def checklist():
    return [row["name"] for row in fetch_all("SELECT name FROM schema_migrations ORDER BY name")]


# ---- normal behavior ----
def test_new_files_run_in_order_and_are_recorded(folder):
    write(folder, "001_make_a.sql", "CREATE TABLE scratch_a (id int);")
    write(folder, "002_add_note.sql", "ALTER TABLE scratch_a ADD COLUMN note text;")   # needs 001 to run first
    assert run_migrations(folder) == ["001_make_a.sql", "002_add_note.sql"]
    assert checklist() == ["001_make_a.sql", "002_add_note.sql"]
    row = fetch_one("SELECT checksum FROM schema_migrations WHERE name = '001_make_a.sql'")
    assert len(row["checksum"]) == 64


def test_a_second_start_does_nothing(folder):
    write(folder, "001_make_a.sql", "CREATE TABLE scratch_a (id int);")   # would fail if run twice
    run_migrations(folder)
    assert run_migrations(folder) == []
    assert checklist() == ["001_make_a.sql"]


def test_only_the_new_file_runs_on_a_later_start(folder):
    write(folder, "001_make_a.sql", "CREATE TABLE scratch_a (id int);")
    run_migrations(folder)
    write(folder, "002_make_b.sql", "CREATE TABLE scratch_b (id int);")
    assert run_migrations(folder) == ["002_make_b.sql"]
    assert table_exists("scratch_b")


def test_existing_data_survives_a_new_step(folder):
    write(folder, "001_make_a.sql", "CREATE TABLE scratch_a (id int);")
    run_migrations(folder)
    execute("INSERT INTO scratch_a (id) VALUES (7)")
    write(folder, "002_add_note.sql", "ALTER TABLE scratch_a ADD COLUMN note text DEFAULT 'hi';")
    run_migrations(folder)
    assert fetch_one("SELECT id, note FROM scratch_a") == {"id": 7, "note": "hi"}


# ---- safety ----
def test_editing_an_applied_file_is_refused(folder):
    write(folder, "001_make_a.sql", "CREATE TABLE scratch_a (id int);")
    run_migrations(folder)
    # change a file after it was applied
    write(folder, "001_make_a.sql", "CREATE TABLE scratch_a (id int, sneaky text);")
    write(folder, "002_make_b.sql", "CREATE TABLE scratch_b (id int);")
    with pytest.raises(RuntimeError, match="edited after it was applied"):
        run_migrations(folder)
    # nothing new was applied, not even 002
    assert not table_exists("scratch_b")
    assert checklist() == ["001_make_a.sql"]


def test_a_broken_step_undoes_everything_from_that_start(folder):
    write(folder, "001_make_a.sql", "CREATE TABLE scratch_a (id int);")
    write(folder, "002_broken.sql", "CREATE TABLE scratch_b (id int); SELECT FROM WHERE nonsense;")
    with pytest.raises(DBError):
        run_migrations(folder)
    # the whole run is undone, even the good file
    assert not table_exists("scratch_a") and not table_exists("scratch_b")
    assert not table_exists("schema_migrations")
    # fix the file and try again
    write(folder, "002_broken.sql", "CREATE TABLE scratch_b (id int);")
    assert run_migrations(folder) == ["001_make_a.sql", "002_broken.sql"]


def test_a_missing_applied_file_is_refused(folder):
    write(folder, "001_make_a.sql", "CREATE TABLE scratch_a (id int);")
    run_migrations(folder)
    (folder / "001_make_a.sql").unlink()
    with pytest.raises(RuntimeError, match="missing"):
        run_migrations(folder)


@pytest.mark.parametrize("bad_name", ["1_make_a.sql", "001-make-a.sql", "make_a.sql", "001_Make_A.sql"])
def test_badly_named_files_are_refused(folder, bad_name):
    write(folder, bad_name, "CREATE TABLE scratch_a (id int);")
    with pytest.raises(RuntimeError, match="Bad migration file name"):
        run_migrations(folder)
    assert not table_exists("scratch_a")


def test_windows_line_endings_and_a_bom_do_not_count_as_an_edit(folder):
    sql = "CREATE TABLE scratch_a (\n    id int\n);\n"
    write(folder, "001_make_a.sql", sql)
    run_migrations(folder)

    # same file as another machine might check it out: BOM and Windows line endings
    (folder / "001_make_a.sql").write_bytes(b"\xef\xbb\xbf" + sql.replace("\n", "\r\n").encode("utf-8"))
    assert run_migrations(folder) == []


# ---- two servers at once ----
def test_a_server_waits_while_another_is_running_migrations(folder):
    write(folder, "001_make_a.sql", "CREATE TABLE scratch_a (id int);")
    results, errors = [], []

    def start():
        try:
            results.append(run_migrations(folder))
        except Exception as error:
            errors.append(error)

    with transaction() as cur:
        # pretend another server is in the middle of its migrations
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_ID,))
        waiting = threading.Thread(target=start)
        waiting.start()
        time.sleep(0.5)
        assert waiting.is_alive()                   # it is held up, not running its steps
        assert not table_exists("scratch_a")
    waiting.join(timeout=30)                        # the other server finished, so the lock is free
    assert not waiting.is_alive()
    assert errors == []
    assert results == [["001_make_a.sql"]]


def test_two_servers_starting_together_run_a_step_once(folder):
    write(folder, "001_make_a.sql", "CREATE TABLE scratch_a (id int);")   # fails if run twice
    results, errors = [], []

    def start():
        try:
            results.append(run_migrations(folder))
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=start) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert sorted(results) == [[], ["001_make_a.sql"]]


# ---- the real migrations ----
def test_an_existing_database_with_no_checklist_is_adopted_without_losing_data(folder):
    # like a database from before migrations existed: tables there, no checklist
    run_migrations()
    execute("DROP TABLE schema_migrations")
    execute("INSERT INTO users (name, password) VALUES ('Legacy1', 'x')")
    assert run_migrations() == ["001_init.sql"]
    assert fetch_one("SELECT name FROM users")["name"] == "Legacy1"
    assert checklist() == ["001_init.sql"]


def test_real_migrations_have_already_run_and_do_not_repeat():
    assert checklist() == ["001_init.sql"]
    assert run_migrations() == []


def test_real_migrations_build_the_expected_schema():
    tables = {row["tablename"] for row in fetch_all("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    assert {"users", "messages", "chats", "group_members", "schema_migrations"} <= tables
    indexes = {row["indexname"] for row in fetch_all("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")}
    assert {"users_name_lower_idx", "ix_messages_room_id", "chats_user_a_idx",
            "chats_user_b_idx", "group_members_username_idx"} <= indexes
    default = lambda table, column: fetch_one(
        "SELECT column_default AS d FROM information_schema.columns WHERE table_name = %s AND column_name = %s",
        (table, column),
    )["d"]
    assert "now()" in default("messages", "created_at")
    assert "now()" in default("chats", "created_at")
    assert "pending" in default("chats", "status")
    # status can only be 'pending' or 'active'
    with pytest.raises(DBError):
        execute("INSERT INTO chats (room, user_a, user_b, requester, status) VALUES ('r', 'a', 'b', 'a', 'weird')")