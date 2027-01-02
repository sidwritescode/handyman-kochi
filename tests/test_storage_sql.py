"""storage_sql.py: the database backend, through its SQLite dialect (the same
SQL as MySQL and TiDB, with nothing to install and no server to reach).

Where it matters that MySQL differs (the running site never creates or
alters tables there) SQLite is told to behave the same, with
`like_mysql()`.
"""

import os
import sqlite3
import subprocess
import sys
import time
import unittest
import zlib
from unittest import mock

import helpers
from helpers import ANU, ANU_PHONE, ANU_WA, BEN, CAT, K, QUIET_ENV, ROOT, AccountCase, BoardCase, TempDirCase, a_post, \
    job_record, jpeg, needs_cipher, noise, photo, post, sign_in, \
    read_all, upload, wav

from handyman_kochi import storage_sql
from handyman_kochi.board import Board, Ranking, Settings, visitor_id
from handyman_kochi.cache import MemoryCache
from handyman_kochi import storage
from handyman_kochi.storage import CacheThrottle, MediaInUse, StorageError, make_profiles, make_storage

NOW = 1700000000

# The tables as the first database version of the site made them: no "owner"
# on the jobs, no "resolved" on the metadata, and no table of people.
TABLES_BEFORE_OWNER_RESOLVED_AND_PEOPLE = """
CREATE TABLE handyman_jobs (
  id VARCHAR(32) NOT NULL PRIMARY KEY, created BIGINT NOT NULL, title VARCHAR(255) NOT NULL, description TEXT NOT NULL,
  category VARCHAR(32) NOT NULL, area VARCHAR(255) NOT NULL, contact_name VARCHAR(255) NOT NULL,
  contact VARCHAR(255) NOT NULL, budget INT NULL);
CREATE TABLE handyman_job_meta (
  job_id VARCHAR(32) NOT NULL PRIMARY KEY, views INT NOT NULL DEFAULT 0, likes INT NOT NULL DEFAULT 0,
  dislikes INT NOT NULL DEFAULT 0, comment_count INT NOT NULL DEFAULT 0, updated BIGINT NOT NULL DEFAULT 0);
CREATE TABLE handyman_comments (
  job_id VARCHAR(32) NOT NULL, id VARCHAR(32) NOT NULL, seq BIGINT NOT NULL, created BIGINT NOT NULL,
  name VARCHAR(255) NOT NULL, body TEXT NOT NULL, PRIMARY KEY (job_id, id));
CREATE TABLE handyman_media (
  file_name VARCHAR(64) NOT NULL PRIMARY KEY, job_id VARCHAR(32) NULL, sort_order INT NOT NULL DEFAULT 0,
  kind VARCHAR(16) NOT NULL DEFAULT '', size INT NOT NULL, packed INT NOT NULL DEFAULT 0, created BIGINT NOT NULL,
  data BLOB NOT NULL);
INSERT INTO handyman_jobs VALUES ('1600000000000-000000aa', 1600000000, 'Old tap', '', 'plumbing', '', '', 'call after 6pm', NULL);
INSERT INTO handyman_jobs VALUES ('1650000000000-000000bb', 1650000000, 'Old gate', 'Needs paint', 'painting', 'Fort Kochi',
  'Ben', '9847000000', 1500);
INSERT INTO handyman_job_meta (job_id, views, likes, dislikes, comment_count, updated) VALUES ('1600000000000-000000aa', 0, 0, 0, 0, 1600000000);
INSERT INTO handyman_job_meta (job_id, views, likes, dislikes, comment_count, updated) VALUES ('1650000000000-000000bb', 9, 2, 1, 1, 1650000000);
INSERT INTO handyman_comments VALUES ('1650000000000-000000bb', 'old1', 1, 1650000100, 'Cat', 'Still needed?');
INSERT INTO handyman_media VALUES ('aaaaaaaaaaaaaaaaaaaaaaaa.jpg', '1600000000000-000000aa', 0, 'image', 5, 0, 1600000000, x'ffd8ffe078');
"""
OLD_TAP, OLD_GATE = "1600000000000-000000aa", "1650000000000-000000bb"


class SqlCase(BoardCase):
    KIND = "sqlite"

    def setUp(self):
        BoardCase.setUp(self)
        self.db_path = os.path.join(self.data_dir, "board.sqlite3")

    def raw(self, **env):
        """The database backend itself, with no cache in front of it."""
        jobs, media = storage_sql.make("sqlite", self.data_dir, env)
        self.addCleanup(jobs.close)
        return jobs, media

    def sql(self, statement, params=()):
        """Look into the database file directly."""
        connection = sqlite3.connect(self.db_path)
        try:
            rows = connection.execute(statement, params).fetchall()
            connection.commit()
            return rows
        finally:
            connection.close()

    def table_names(self):
        return sorted(row[0] for row in self.sql("SELECT name FROM sqlite_master WHERE type = 'table'"))

    def columns(self, table):
        return [row[1] for row in self.sql("PRAGMA table_info(%s)" % table)]

    def old_database(self):
        os.makedirs(self.data_dir)
        connection = sqlite3.connect(self.db_path)
        connection.executescript(TABLES_BEFORE_OWNER_RESOLVED_AND_PEOPLE)
        connection.commit()
        connection.close()

    def like_mysql(self):
        """From here on the running site may not create or alter tables."""
        patch = mock.patch.object(storage_sql.SQLiteDialect, "creates_tables_itself", False)
        patch.start()
        self.addCleanup(patch.stop)

    def command(self, *args, **env):
        """Run `python3 storage_sql.py <args>` as a person would. Returns (exit code, output, errors)."""
        settings = helpers.clean_environment(HANDYMAN_STORAGE="sqlite", HANDYMAN_DATA=self.data_dir)
        settings.update(env)
        done = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "storage_sql.py")] + list(args), cwd=ROOT,
                              env=dict((key, value) for key, value in settings.items() if value is not None),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        return done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8")


# ---- the tables ----------------------------------------------------------------

class Tables(SqlCase):
    ALL = ["handyman_cache", "handyman_comments", "handyman_job_meta", "handyman_jobs", "handyman_media",
           "handyman_profiles", "handyman_sessions", "handyman_users"]

    def test_sqlite_makes_its_tables_when_it_starts(self):
        jobs, media = self.raw()
        self.assertEqual(self.table_names(), self.ALL)
        self.assertEqual((jobs.count_jobs(), jobs.list_jobs(), media.entries(), jobs.attached_media()), (0, [], [], set()))
        self.assertIn("owner", self.columns("handyman_jobs"))
        self.assertIn("resolved", self.columns("handyman_job_meta"))
        indexes = sorted(row[0] for row in self.sql("SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'handyman%'"))
        self.assertEqual(indexes, ["handyman_comments_job", "handyman_media_job", "handyman_media_listing"])
        self.assertEqual(os.listdir(self.data_dir), ["board.sqlite3"])

    def test_starting_again_changes_nothing(self):
        jobs, _ = self.raw()
        jobs.add_job(job_record(1, NOW))
        again, _ = self.raw()
        self.assertEqual((again.count_jobs(), self.table_names()), (1, self.ALL))

    def test_the_table_prefix_and_the_file_can_be_set(self):
        elsewhere = self.path("elsewhere", "kochi.db")
        jobs, _ = self.raw(HANDYMAN_TABLE_PREFIX="kochi_", HANDYMAN_SQLITE_FILE=elsewhere)
        jobs.add_job(job_record(1, NOW))
        self.db_path = elsewhere
        self.assertEqual(self.table_names(), ["kochi_cache", "kochi_comments", "kochi_job_meta", "kochi_jobs", "kochi_media",
                                              "kochi_profiles", "kochi_sessions", "kochi_users"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM kochi_jobs"), [(1,)])
        self.assertFalse(os.path.exists(os.path.join(self.data_dir, "board.sqlite3")))

    def test_a_prefix_that_could_change_the_sql_is_refused(self):
        for prefix in ("jobs; DROP TABLE x; --", "a b", "a-b", "x" * 25, "a.b", "`a`"):
            with self.assertRaises(StorageError):
                storage_sql.table_names({"HANDYMAN_TABLE_PREFIX": prefix})
        self.assertEqual(storage_sql.table_names({})["jobs"], "handyman_jobs")
        self.assertEqual(storage_sql.table_names({"HANDYMAN_TABLE_PREFIX": ""})["meta"], "job_meta")

    def test_like_mysql_the_site_does_not_start_without_its_tables_and_says_how_to_make_them(self):
        self.like_mysql()
        for start in (lambda: storage_sql.make("sqlite", self.data_dir, {}),
                      lambda: make_storage("sqlite", self.data_dir, dict(QUIET_ENV))):
            with self.assertRaises(StorageError) as refused:
                start()
            message = str(refused.exception)
            self.assertIn("python3 storage_sql.py create-tables", message)
            for name in ("handyman_jobs", "handyman_job_meta", "handyman_comments", "handyman_media"):
                self.assertIn(name, message)
            self.assertNotIn("handyman_profiles", message)   # the site runs without that one
        self.assertEqual(self.table_names(), [])

    def test_only_mysql_and_sqlite(self):
        with self.assertRaises(StorageError):
            storage_sql.open_database("postgres", self.data_dir, {})

    def test_mysql_without_its_settings_or_its_driver_says_what_is_missing_and_connects_nowhere(self):
        with self.assertRaises(StorageError) as refused:
            storage_sql.open_database("mysql", self.data_dir, {})
        message = str(refused.exception)
        self.assertTrue("PyMySQL" in message or "HANDYMAN_MYSQL_HOST, HANDYMAN_MYSQL_USER, HANDYMAN_MYSQL_DATABASE" in message, message)
        with self.assertRaises(StorageError):
            make_storage("mysql", self.data_dir, dict(QUIET_ENV))
        self.assertFalse(os.path.exists(self.data_dir))


# ---- the commands --------------------------------------------------------------

class Commands(SqlCase):
    def lines(self, output):
        return [" ".join(line.split()) for line in output.splitlines() if line.strip()]

    def test_schema_prints_sql_that_makes_the_tables(self):
        code, output, errors = self.command("schema")
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(output.count("CREATE TABLE IF NOT EXISTS"), 8)
        self.assertEqual(output.count("CREATE INDEX IF NOT EXISTS"), 3)
        self.assertFalse(os.path.exists(self.data_dir))          # printing touches nothing
        connection = sqlite3.connect(":memory:")
        connection.executescript(output)
        connection.executescript(output)                        # and can be run twice
        made = sorted(row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'"))
        connection.close()
        self.assertEqual(made, Tables.ALL)

    def test_schema_for_mysql_is_the_default_and_needs_no_driver(self):
        code, output, errors = self.command("schema", HANDYMAN_STORAGE=None)
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(output.count("CREATE TABLE IF NOT EXISTS"), 8)
        self.assertEqual(output.count("ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"), 8)
        self.assertIn("MEDIUMBLOB", output)
        self.assertIn("KEY handyman_comments_job (job_id, seq)", output)
        self.assertIn("KEY handyman_media_job (job_id)", output)
        self.assertNotIn("CREATE INDEX", output)
        for column in ("owner VARCHAR(64) NOT NULL DEFAULT ''", "resolved BIGINT NOT NULL DEFAULT 0"):
            self.assertIn(column, " ".join(output.split()))

    def test_schema_uses_the_prefix(self):
        code, output, _ = self.command("schema", HANDYMAN_TABLE_PREFIX="kochi_")
        self.assertEqual(code, 0)
        self.assertIn("CREATE TABLE IF NOT EXISTS kochi_jobs", output)
        self.assertNotIn("handyman_", output)

    def test_a_bad_prefix_or_no_command(self):
        code, output, errors = self.command("schema", HANDYMAN_TABLE_PREFIX="x; DROP")
        self.assertEqual((code, output), (1, ""))
        self.assertIn("HANDYMAN_TABLE_PREFIX may only contain", errors)
        self.assertNotIn("Traceback", errors)
        for args in ((), ("drop-tables",), ("--help",)):
            code, output, errors = self.command(*args)
            self.assertEqual((code, output, errors), (2, "", "usage: python3 storage_sql.py create-tables | schema | check\n"))

    def test_check_on_an_empty_database(self):
        code, output, errors = self.command("check")
        self.assertEqual((code, errors), (1, ""))
        lines = self.lines(output)
        self.assertEqual(lines[:8], ["handyman_cache MISSING (the site runs without it; run create-tables)",
                                     "handyman_comments MISSING", "handyman_job_meta MISSING", "handyman_jobs MISSING",
                                     "handyman_media MISSING",
                                     "handyman_profiles MISSING (the site runs without it; run create-tables)",
                                     "handyman_sessions MISSING (the site runs without it; run create-tables)",
                                     "handyman_users MISSING (the site runs without it; run create-tables)"])
        self.assertEqual(lines[8], "sqlite database at %s: tables missing" % self.db_path)
        self.assertEqual(self.table_names(), [])                # looking creates nothing

    def test_create_tables_then_check(self):
        code, output, errors = self.command("create-tables")
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(self.lines(output), ["%s created" % name for name in Tables.ALL]
                         + ["sqlite database at %s: all tables present" % self.db_path])
        self.assertEqual(self.table_names(), Tables.ALL)
        code, output, errors = self.command("check")
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(self.lines(output), ["%s present" % name for name in Tables.ALL]
                         + ["sqlite database at %s: all tables present" % self.db_path])

    def test_create_tables_twice_leaves_everything_as_it_is(self):
        self.command("create-tables")
        jobs, media = self.raw()
        name = media.put("0123456789abcdef01234567.jpg", [jpeg()])
        jobs.add_job(job_record(1, NOW, owner="someone", resolved=NOW + 5, media=[{"file": name, "kind": "image"}],
                                comments=[{"id": "c1", "created": NOW, "name": "Cat", "text": "hello"}]))
        before = jobs.get_job(jobs.list_jobs()[0]["id"])
        code, output, errors = self.command("create-tables")
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(self.lines(output), ["%s already there, left as it is" % name for name in Tables.ALL]
                         + ["sqlite database at %s: all tables present" % self.db_path])
        self.assertEqual(jobs.get_job(before["id"]), before)
        self.assertEqual(self.sql("SELECT COUNT(*) FROM handyman_media"), [(1,)])

    def test_the_site_then_starts_on_tables_made_by_the_command(self):
        self.command("create-tables")
        self.like_mysql()
        board = self.board()
        job = post(board)
        self.assertTrue(board.resolve_job(job["id"], ANU, "c")["resolved"])
        self.assertEqual(self.logged(), "")                     # nothing missing, nothing to say

    def test_mysql_commands_without_settings_say_what_is_missing(self):
        for command in ("check", "create-tables"):
            code, output, errors = self.command(command, HANDYMAN_STORAGE="mysql")
            self.assertEqual((code, output), (1, ""))
            self.assertTrue("PyMySQL" in errors or "HANDYMAN_MYSQL_HOST" in errors, errors)
            self.assertNotIn("Traceback", errors)
            self.assertEqual(len(errors.strip().splitlines()), 1)


# ---- a database from before accounts ------------------------------------------

class AccountsInADatabaseFromBefore(SqlCase, AccountCase):
    """Rule 1: a database made before accounts existed. The site runs on it
    as it is, with signing in switched off, until someone runs create-tables."""

    def setUp(self):
        SqlCase.setUp(self)
        self.old_database()
        self.like_mysql()

    def test_nobody_can_sign_in_and_everything_else_works(self):
        board = self.board()
        self.assertEqual(board.me(ANU), {"sign_in": False, "signed_in": False})
        self.refused(404, board.start_sign_in, ANU, "c")
        job = post(board, "Tap", visitor=ANU)
        self.assertEqual([j["title"] for j in board.list_jobs(ANU) if j["mine"]], ["Tap"])
        board.remove_job(job["id"], ANU)
        self.assertNotIn("handyman_users", self.table_names())      # the running site made nothing
        log = self.logged()
        self.assertIn("the database has no handyman_users table yet", log)
        self.assertIn("the database has no handyman_sessions table yet", log)

    def test_create_tables_switches_it_on_without_a_restart(self):
        board = self.board()
        self.assertFalse(board.sign_in_offered())
        self.assertEqual(self.command("create-tables")[0], 0)
        self.assertFalse(board.sign_in_offered())                    # not looked again yet: once a minute
        board.users.backend.looked = 0
        self.assertTrue(board.sign_in_offered())
        sign_in(board, ANU)
        self.assertEqual(board.me(ANU)["name"], "Anu Varghese")
        self.assertEqual(self.sql("SELECT wa, phone, name FROM handyman_users"), [(ANU_WA, ANU_PHONE, "Anu Varghese")])
        self.assertEqual(self.sql("SELECT browser, active FROM handyman_sessions"), [(visitor_id(ANU), 1)])


# ---- a database from before accounts could be sealed -----------------------------

# The table of users as the site made it until January 2027, with someone in it.
USERS_BEFORE_SEALS = """
DROP TABLE handyman_users;
CREATE TABLE handyman_users (
  id VARCHAR(64) NOT NULL PRIMARY KEY, wa VARCHAR(64) NOT NULL DEFAULT '', phone VARCHAR(32) NOT NULL DEFAULT '',
  name VARCHAR(255) NOT NULL DEFAULT '', created BIGINT NOT NULL DEFAULT 0, last_seen BIGINT NOT NULL DEFAULT 0);
INSERT INTO handyman_users VALUES ('%s', 'IN.1111', '919847012345', 'Anu Varghese', 1790000000, 1790000500);
INSERT INTO handyman_sessions (browser, user_id, active, created, used) VALUES ('%s', '%s', 1, 1790000000, %d);
""" % ("a" * 64, visitor_id(ANU), "a" * 64, time.time())   # used just now: a sign-in left unused for an hour is signed out
KEPT_UNDER = "made-up-for-these-tests-" + "k" * 24
WITH = {"HANDYMAN_SECRET": KEPT_UNDER}
SEALED_ON = {"on": True, "waiting": 0, "unreadable": 0}


class AccountsInADatabaseFromBeforeSeals(SqlCase, AccountCase):
    """Rule 1: the table of users has no column for a seal until
    create-tables has added it (on Vercel, the build of the deployment that
    brings this code). Until then the site runs on it as it is, with or
    without a secret, and nothing is sealed."""

    def setUp(self):
        SqlCase.setUp(self)
        self.assertEqual(self.command("create-tables")[0], 0)
        connection = sqlite3.connect(self.db_path)
        connection.executescript(USERS_BEFORE_SEALS)
        connection.commit()
        connection.close()

    def users(self):
        return self.sql("SELECT * FROM handyman_users ORDER BY created")

    def test_check_says_what_is_missing_and_that_the_site_can_run(self):
        code, output, errors = self.command("check")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("handyman_users column 'sealed' MISSING (run create-tables)", " ".join(output.split()))
        self.assertNotIn("sealed", self.columns("handyman_users"))   # looking changes nothing

    def test_the_site_runs_on_it_as_it_is(self):
        self.like_mysql()
        for env in ({}, WITH):
            board = self.board(env=env)
            self.assertEqual(board.me(ANU), {"sign_in": True, "signed_in": True, "name": "Anu Varghese", "contact": "9847012345",
                                             "phone": u"\u2022\u2022\u2022\u2022\u2022\u2022 2345"})
            sign_in(board, BEN)                                       # found by what is stored, plain as it is
            self.assertEqual(board.rename(BEN, {"name": "Anu"}, "c")["name"], "Anu")
            board.rename(BEN, {"name": "Anu Varghese"}, "c")
            self.assertEqual(self.users(), [("a" * 64, "IN.1111", "919847012345", "Anu Varghese", 1790000000,
                                             self.users()[0][5])])
            # With a secret and nowhere to keep a seal, health says who is waiting, and for what.
            why_not = ("the database has no column for it yet: run create-tables" if storage.seal_cipher()
                       else "the cryptography package is not installed")
            self.assertEqual(board.health().get("sealing"),
                             {"on": False, "waiting": 1, "unreadable": 0, "off_because": why_not} if env else None)
            board.close()
        self.assertNotIn("sealed", self.columns("handyman_users"))   # the running site altered nothing
        self.assertIn("the handyman_users table has no 'sealed' column yet", self.logged())

    @needs_cipher
    def test_create_tables_adds_the_column_and_the_site_then_seals_without_a_restart(self):
        self.like_mysql()
        board = self.board(env=WITH)
        before = self.users()
        code, output, errors = self.command("create-tables")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("handyman_users column 'sealed' added", " ".join(output.split()))
        self.assertEqual(self.users(), [before[0] + ("",)])           # who was there is there, as they were
        board.users.backend.db.looked = 0                             # it looks again once a minute
        board.users._load()                                           # and reads everyone again as often
        (user,) = self.users()
        self.assertEqual((user[:5], user[6][:3]), (("a" * 64, "", "", "", 1790000000), "g1."))
        self.assertEqual(board.health()["sealing"], SEALED_ON)
        self.assertEqual((board.me(ANU)["name"], board.me(ANU)["contact"]), ("Anu Varghese", "9847012345"))
        # The version before this one, still running against the same database, is not in the way of the column.
        self.assertEqual(self.command("create-tables")[1].count("added"), 0)

    @needs_cipher
    def test_sqlite_brings_its_own_table_up_to_date_and_seals_as_it_starts(self):
        board = self.board(env=WITH)
        self.assertEqual(self.columns("handyman_users")[-1], "sealed")
        self.assertEqual([(user[1], user[2], user[3], user[6][:3]) for user in self.users()], [("", "", "", "g1.")])
        self.assertEqual((board.me(ANU)["name"], board.health()["sealing"]), ("Anu Varghese", SEALED_ON))

    def test_the_column_is_the_same_for_mysql(self):
        code, output, errors = self.command("schema", HANDYMAN_STORAGE=None)
        self.assertEqual((code, errors), (0, ""))
        users = " ".join(output.split()).split("CREATE TABLE IF NOT EXISTS handyman_users")[1].split(";")[0]
        self.assertIn("sealed VARCHAR(1024) NOT NULL DEFAULT ''", users)
        self.assertIn(("users", "sealed", "VARCHAR(1024) NOT NULL DEFAULT ''"), storage_sql.ADDED_COLUMNS)
        self.assertEqual(storage_sql.SqlUserStorage.WIDEST, {"sealed": 1024})

    @needs_cipher
    def test_a_seal_is_kept_whole_however_long_the_name(self):
        board = self.board(env=WITH)
        longest = u"\u0d05" * 80
        self.assertEqual(board.rename(ANU, {"name": longest}, "c")["name"], longest)
        self.assertGreater(len(self.users()[0][6]), 255)              # longer than any other text column holds
        self.assertEqual(self.restarted(board, env=WITH).me(ANU)["name"], longest)


# ---- tables made by an older version -------------------------------------------

class TablesFromBeforeOwnerResolvedAndPeople(SqlCase):
    """Rule 1: tables that exist are never altered by a release. The site
    runs on them as they are, with only what needs the missing column or
    table switched off, until someone runs create-tables."""

    def setUp(self):
        SqlCase.setUp(self)
        self.old_database()

    def test_check_says_what_is_missing_and_that_the_site_can_run(self):
        code, output, errors = self.command("check")
        self.assertEqual((code, errors), (0, ""))
        lines = [" ".join(line.split()) for line in output.splitlines()]
        self.assertEqual(lines, [
            "handyman_jobs column 'owner' MISSING (run create-tables)",
            "handyman_job_meta column 'resolved' MISSING (run create-tables)",
            "handyman_media index 'handyman_media_listing' MISSING (the site runs without it, more slowly; run create-tables)",
            "handyman_cache MISSING (the site runs without it; run create-tables)",
            "handyman_comments present", "handyman_job_meta present", "handyman_jobs present", "handyman_media present",
            "handyman_profiles MISSING (the site runs without it; run create-tables)",
            "handyman_sessions MISSING (the site runs without it; run create-tables)",
            "handyman_users MISSING (the site runs without it; run create-tables)",
            "sqlite database at %s: the tables the site needs are present" % self.db_path])
        self.assertNotIn("owner", self.columns("handyman_jobs"))    # looking changes nothing

    def test_create_tables_adds_what_is_missing_and_nothing_else(self):
        rows_before = [self.sql("SELECT * FROM %s ORDER BY 1, 2" % table) for table in
                       ("handyman_comments", "handyman_media")]
        code, output, errors = self.command("create-tables")
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual([" ".join(line.split()) for line in output.splitlines()], [
            "handyman_cache created",
            "handyman_comments already there, left as it is", "handyman_job_meta already there, left as it is",
            "handyman_jobs already there, left as it is", "handyman_media already there, left as it is",
            "handyman_profiles created", "handyman_sessions created", "handyman_users created",
            "handyman_jobs column 'owner' added", "handyman_job_meta column 'resolved' added",
            "handyman_media index 'handyman_media_listing' added",
            "sqlite database at %s: all tables present" % self.db_path])
        self.assertEqual(self.columns("handyman_jobs")[-1], "owner")
        self.assertEqual(self.columns("handyman_job_meta")[-1], "resolved")
        self.assertEqual(self.sql("SELECT id, title, owner FROM handyman_jobs ORDER BY id"),
                         [(OLD_TAP, "Old tap", ""), (OLD_GATE, "Old gate", "")])
        self.assertEqual(self.sql("SELECT job_id, views, likes, dislikes, comment_count, resolved FROM handyman_job_meta ORDER BY job_id"),
                         [(OLD_TAP, 0, 0, 0, 0, 0), (OLD_GATE, 9, 2, 1, 1, 0)])
        self.assertEqual([self.sql("SELECT * FROM %s ORDER BY 1, 2" % table) for table in
                          ("handyman_comments", "handyman_media")], rows_before)
        code, output, errors = self.command("create-tables")          # and once more: nothing left to add
        self.assertEqual((code, errors), (0, ""))
        self.assertNotIn("column", output)
        self.assertNotIn("created", output)
        self.assertEqual(self.command("check")[0], 0)

    def test_sqlite_brings_its_own_tables_up_to_date_when_it_starts(self):
        board = self.board()
        self.assertIn("owner", self.columns("handyman_jobs"))
        self.assertIn("resolved", self.columns("handyman_job_meta"))
        self.assertIn("handyman_profiles", self.table_names())
        self.assertEqual([job["title"] for job in board.list_jobs()], ["Old gate", "Old tap"])
        job = post(board, visitor=ANU)
        self.assertTrue(board.resolve_job(job["id"], ANU, "c")["resolved"])
        self.assertEqual(board.list_people(ANU)["you"]["posts"], 1)

    def test_the_old_jobs_load_and_display(self):
        self.like_mysql()
        board = self.board()
        gate, tap = board.list_jobs(ANU)
        self.assertEqual((gate["title"], gate["views"], gate["likes"], gate["dislikes"], gate["comment_count"],
                          gate["budget"], gate["resolved"], gate["mine"]), ("Old gate", 9, 2, 1, 1, 1500, 0, False))
        self.assertEqual((tap["title"], tap["description"], tap["area"], tap["budget"], tap["contact"], tap["media"]),
                         ("Old tap", "", "", None, "call after 6pm", [{"file": "aaaaaaaaaaaaaaaaaaaaaaaa.jpg", "kind": "image"}]))
        self.assertEqual(board.get_job(OLD_GATE)["comments"], [{"id": "old1", "created": 1650000100, "name": "Cat", "text": "Still needed?"}])
        self.assertEqual(read_all(board, "aaaaaaaaaaaaaaaaaaaaaaaa.jpg"), (b"\xff\xd8\xff\xe0\x78", "image/jpeg", 5))
        self.assertNotIn("owner", self.columns("handyman_jobs"))     # the running site altered nothing
        self.assertNotIn("handyman_profiles", self.table_names())
        log = self.logged()
        self.assertIn("the database has no handyman_profiles table yet", log)
        self.assertIn("the handyman_jobs table has no 'owner' column yet", log)
        self.assertIn("the handyman_job_meta table has no 'resolved' column yet", log)

    def test_everything_else_keeps_working(self):
        self.like_mysql()
        board = self.board()
        job = post(board, "New on old tables", visitor=ANU, media=[upload(board, jpeg())["file"]])
        self.assertTrue(board.react(job["id"], "like", "fan", BEN)[1])
        self.assertEqual(board.react(OLD_TAP, "view", "fan")[0]["views"], 1)
        self.assertEqual(board.comment(OLD_GATE, {"text": "I can paint it"}, "c", CAT)[0]["comment_count"], 2)
        board.jobs.refresh()
        board = self.restarted(board)
        self.assertEqual([(j["title"], j["likes"], j["views"], j["comment_count"]) for j in board.list_jobs()],
                         [("New on old tables", 1, 0, 0), ("Old gate", 2, 9, 2), ("Old tap", 0, 1, 0)])
        self.assertEqual(len(board.get_job(job["id"])["media"]), 1)
        # rollover too
        tight = self.restarted(board, max_jobs=2)
        post(tight, "Newest")
        self.assertEqual(sorted(j["title"] for j in tight.list_jobs()), ["New on old tables", "Newest"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM handyman_media"), [(1,)])

    def test_without_the_owner_column_nobody_owns_a_job(self):
        self.like_mysql()
        board = self.board()
        job = post(board, visitor=ANU)
        board = self.restarted(board)
        self.assertEqual([j["mine"] for j in board.list_jobs(ANU)], [False, False, False])
        for job_id in (job["id"], OLD_TAP):
            self.assertIn("posted before removal was possible", self.refused(403, board.remove_job, job_id, ANU))
            self.assertIn("cannot be marked resolved", self.refused(403, board.resolve_job, job_id, ANU, "c"))
        self.assertEqual(board.health()["jobs"], 3)

    def test_without_the_resolved_column_only_the_marking_is_refused(self):
        self.like_mysql()
        board = self.board()
        job = post(board, visitor=ANU)     # this process still knows who posted it
        with self.assertRaises(StorageError) as refused:
            board.resolve_job(job["id"], ANU, "c")
        self.assertIn("no 'resolved' column yet", str(refused.exception))
        self.assertIn("python3 storage_sql.py create-tables", str(refused.exception))
        self.assertEqual([(j["title"], j["resolved"]) for j in board.list_jobs()],
                         [(job["title"], 0), ("Old gate", 0), ("Old tap", 0)])
        self.assertTrue(board.react(job["id"], "like", "fan")[1])

    def test_without_the_table_of_people_they_are_known_by_their_jobs(self):
        self.like_mysql()
        board = self.board()
        self.assertFalse(board.profiles.ready())
        job = post(board, visitor=ANU, contact_name="Anu")
        board.comment(job["id"], {"text": "hello", "name": "Cat"}, "c", CAT)
        board.react(job["id"], "like", "c", CAT)
        self.assertEqual(board.profiles.all_profiles(), [])
        listing = board.list_people(ANU)
        self.assertEqual([(p["name"], p["posts"], p["score"]) for p in listing["people"]], [("Anu", 1, 10)])
        board.profiles.refresh()
        board.close()                       # nothing to write, and nothing fails
        self.assertNotIn("handyman_profiles", self.table_names())

    def test_create_tables_switches_everything_on_without_a_restart(self):
        self.like_mysql()
        board = self.board()
        first = post(board, "Posted before the columns", visitor=ANU)
        with self.assertRaises(StorageError):
            board.resolve_job(first["id"], ANU, "c")

        self.assertEqual(self.command("create-tables")[0], 0)

        # marking resolved works at once
        self.assertTrue(board.resolve_job(first["id"], ANU, "c")["resolved"])
        # the site looks again for the columns whenever it re-reads the counters (every minute),
        # and for the table of people once a minute
        board.jobs.refresh()
        board.profiles.backend.looked = 0
        self.assertTrue(board.profiles.ready())
        second = post(board, "Posted after", visitor=BEN, contact_name="Ben")
        board.comment(second["id"], {"text": "hello", "name": "Cat"}, "c", CAT)
        self.assertEqual(self.logged().count("could not"), 0)

        board = self.restarted(board)
        listed = dict((job["title"], job) for job in board.list_jobs(BEN))
        self.assertTrue(listed["Posted after"]["mine"])
        self.assertFalse(listed["Posted before the columns"]["mine"])      # its owner was never stored
        self.assertTrue(listed["Posted before the columns"]["resolved"])
        self.assertEqual(sorted((p["name"], p["posts"], p["comments"]) for p in board.list_people()["people"]),
                         [("Ben", 1, 0), ("Cat", 0, 1)])
        self.assertIsNone(board.remove_job(second["id"], BEN))
        self.assertIn("posted before removal was possible", self.refused(403, board.remove_job, first["id"], ANU))

    def test_another_running_site_sees_a_job_resolved_after_its_next_refresh(self):
        self.like_mysql()
        self.command("create-tables")
        one, other = self.board(), self.board()
        job = post(one, visitor=ANU)
        other.jobs.refresh()
        self.assertEqual(other.get_job(job["id"])["resolved"], 0)
        done = one.resolve_job(job["id"], ANU, "c")
        other.jobs.refresh()
        self.assertEqual(other.get_job(job["id"])["resolved"], done["resolved"])


# ---- switching from files to a database ----------------------------------------

class ImportFromFiles(SqlCase):
    """A database that starts empty is filled once from the files beside it."""

    def a_board_on_files(self):
        self.KIND = "file"
        try:
            board = self.board(people=False)
            picture, clip = photo(60 * K), wav(80 * K)
            names = [upload(board, picture)["file"], upload(board, clip)["file"]]
            first = post(board, "From the files era \u0d15\u0d4a\u0d1a\u0d4d\u0d1a\u0d3f", media=names, visitor=ANU, contact_name="Anu",
                         description="Two\nlines", budget=750, category="painting", area="Fort Kochi")
            second = post(board, "Second old job", visitor=BEN)
            post(board, "Nobody's", visitor="")
            for number in range(5):
                board.react(first["id"], "like", "fan%d" % number)
            board.react(first["id"], "dislike", "critic")
            board.react(second["id"], "view", "passer-by")
            board.comment(first["id"], {"name": "Cat", "text": "first"}, "c1")
            board.comment(first["id"], {"text": "second"}, "c2")
            board.resolve_job(second["id"], BEN, "c")
            shown = [board.get_job(job["id"], ANU) for job in board.list_jobs()]
            board.close()
            return shown, {names[0]: picture, names[1]: clip}
        finally:
            self.KIND = "sqlite"

    def files(self):
        found = {}
        for folder in ("jobs", "uploads"):
            for name in os.listdir(os.path.join(self.data_dir, folder)):
                with open(os.path.join(self.data_dir, folder, name), "rb") as handle:
                    found[folder + "/" + name] = handle.read()
        return found

    def test_everything_posted_is_copied_and_the_files_are_left_as_they_were(self):
        shown, attachments = self.a_board_on_files()
        files_before = self.files()
        self.assertEqual(len(files_before), 5)

        board = self.board()
        self.assertIn("copied 3 job(s)", self.logged())
        self.assertIn("files left in place", self.logged())
        self.assertEqual([board.get_job(job["id"], ANU) for job in board.list_jobs()], shown)
        for name, body in attachments.items():
            self.assertEqual(read_all(board, name)[0], body)
        self.assertEqual(self.files(), files_before)
        # who posted what came along: Anu can still remove hers, and nobody else can
        self.refused(403, board.remove_job, shown[0]["id"], BEN)
        self.assertEqual([job["mine"] for job in board.list_jobs(BEN)], [job["title"] == "Second old job" for job in shown])
        self.assertIsNone(board.remove_job([job for job in shown if job["mine"]][0]["id"], ANU))
        self.assertEqual(self.files(), files_before)            # the way back is still there

    def test_it_happens_once(self):
        self.a_board_on_files()
        board = self.board()
        post(board, "Posted on the database")
        board.close()
        log_before = self.logged()
        board = self.board()
        self.assertEqual(self.logged().count("copied"), log_before.count("copied"))
        self.assertEqual(sorted(job["title"] for job in board.list_jobs())[-2:], ["Posted on the database", "Second old job"])
        self.assertEqual(board.health()["jobs"], 4)

    def test_a_database_that_already_has_jobs_is_left_alone(self):
        board = self.board()
        post(board, "Already in the database")
        board.close()
        os.rename(self.db_path, self.path("kept.sqlite3"))
        self.a_board_on_files()
        os.rename(self.path("kept.sqlite3"), self.db_path)
        board = self.board()
        self.assertEqual([job["title"] for job in board.list_jobs()], ["Already in the database"])
        self.assertNotIn("copied", self.logged())

    def test_nothing_to_copy(self):
        os.makedirs(os.path.join(self.data_dir, "jobs"))
        self.assertEqual(self.board().list_jobs(), [])
        self.assertNotIn("copied", self.logged())

    def test_a_job_whose_attachment_file_is_gone_is_kept_without_it(self):
        shown, attachments = self.a_board_on_files()
        gone = sorted(attachments)[0]
        os.remove(os.path.join(self.data_dir, "uploads", gone))
        board = self.board()
        job = [job for job in board.list_jobs() if job["media"]][0]
        self.assertEqual([item["file"] for item in job["media"]], sorted(attachments)[1:])
        self.assertEqual(board.health()["jobs"], 3)

    def test_of_several_workers_starting_together_only_one_copies(self):
        self.a_board_on_files()
        cache = MemoryCache()
        self.assertTrue(cache.add("board:importing", 12345, ttl=900))     # another worker got there first
        jobs, _ = self.storage(cache=cache)
        self.addCleanup(jobs.close)
        self.assertEqual(jobs.count_jobs(), 0)
        self.assertNotIn("copied", self.logged())
        cache.delete("board:importing")
        jobs, _ = self.storage(cache=cache)
        self.addCleanup(jobs.close)
        self.assertEqual(jobs.count_jobs(), 3)
        self.assertEqual(cache.get("board:importing"), os.getpid())

    def two_workers_starting_together(self):
        """Worker A takes the copying upon itself; worker B starts while A
        is still at it and finds nothing yet; then A finishes."""
        self.a_board_on_files()
        shared = MemoryCache()
        shared.add("board:importing", 12345, ttl=900)     # A holds the entry...
        waiting, _ = self.storage(cache=shared)           # ...B starts: no jobs in the database yet
        self.addCleanup(waiting.close)
        self.assertEqual(waiting.count_jobs(), 0)
        shared.delete("board:importing")                  # (so that the next line can stand for A doing its copy)
        copying, _ = self.storage(cache=shared)
        self.addCleanup(copying.close)
        self.assertEqual(copying.count_jobs(), 3)
        return waiting

    def test_a_worker_that_looked_while_another_was_copying_has_everything_after_its_next_refresh(self):
        waiting = self.two_workers_starting_together()
        waiting.refresh()                                 # what its keeper does every HANDYMAN_CACHE_REFRESH_SECONDS
        self.assertEqual(waiting.count_jobs(), 3)

    @unittest.expectedFailure
    def test_a_worker_that_looked_while_another_was_copying_is_told_when_the_copy_is_done(self):
        # BUG, small and self-healing (storage.make_storage): the one-time copy
        # from files goes straight into the database backend, before the
        # cache that would announce a change is built, so the shared
        # "something changed" number never moves. A worker that started while
        # another was copying keeps the incomplete board it saw (and answers
        # 404 for the jobs it lacks) until its next timed refresh, a minute
        # by default, or until any worker posts, comments or flushes a click.
        # Seen only on the first start with HANDYMAN_WORKERS above 1 on an
        # empty database beside a folder of job files.
        # Expected: a second later (the next look at the shared cache) the
        # waiting worker lists all 3 jobs. Actual: it still lists 0.
        waiting = self.two_workers_starting_together()
        waiting.last_check -= waiting.CHECK_SECONDS       # a second passes
        self.assertEqual(waiting.count_jobs(), 3)

    def test_job_files_from_older_versions_are_copied_and_display(self):
        helpers.write_old_job_files(self.data_dir)
        board = self.board()
        self.assertEqual([job["title"] for job in board.list_jobs()], ["Old gate", "Old tap <b>", "Bare"])
        gate = board.get_job(helpers.OLD_SECOND["id"])
        self.assertEqual((gate["views"], gate["likes"], gate["dislikes"], gate["budget"], gate["contact"], gate["mine"]),
                         (9, 2, 1, 1500, "", False))
        self.assertEqual(gate["comments"], helpers.OLD_SECOND["comments"])
        tap = board.get_job(helpers.OLD_FIRST["id"])
        self.assertEqual((tap["budget"], tap["contact"], tap["description"], tap["media"], tap["likes"]),
                         (None, "call after 6pm, ask for Anu", "", helpers.OLD_FIRST["media"], 0))
        bare = board.get_job(helpers.OLD_BARE["id"])
        self.assertEqual((bare["title"], bare["created"], bare["category"], bare["media"], bare["comments"], bare["budget"]),
                         ("Bare", 1550000000, "other", [], [], None))
        self.assertEqual(read_all(board, helpers.OLD_PHOTO)[0], jpeg(5000))
        self.assertNotIn("delete_hash", repr([board.get_job(job["id"]) for job in board.list_jobs()]))
        self.assertIn("posted before removal was possible", self.refused(403, board.remove_job, gate["id"], ANU))


# ---- photos and audio in the database ------------------------------------------

class Blobs(SqlCase):
    def stored(self, name):
        return self.sql("SELECT size, packed, LENGTH(data) FROM handyman_media WHERE file_name = ?", (name,))[0]

    def back(self, media, name):
        reader = media.reader(name)
        try:
            return reader.read(0, reader.size)
        finally:
            reader.close()

    def test_what_shrinks_is_stored_compressed_and_comes_back_exactly(self):
        _, media = self.raw()
        body = wav(200 * K)
        name = media.put("0123456789abcdef01234567.wav", [body[:70000], body[70000:]])
        size, packed, held = self.stored(name)
        self.assertEqual((size, packed), (len(body), 1))
        self.assertLess(held, len(body) // 10)
        self.assertEqual(self.back(media, name), body)
        reader = media.reader(name)
        try:
            self.assertEqual(reader.size, len(body))                    # of the original, which is what is served
            self.assertEqual(reader.read(123456, 1000), body[123456:124456])
            self.assertEqual(reader.read(len(body) - 5, 99), body[-5:])
            self.assertEqual(reader.read(len(body), 10), b"")
        finally:
            reader.close()

    def test_what_does_not_shrink_is_stored_as_it_is(self):
        _, media = self.raw()
        body = photo(150 * K)
        name = media.put("0123456789abcdef01234567.jpg", [body])
        self.assertEqual(self.stored(name), (len(body), 0, len(body)))
        self.assertEqual(self.back(media, name), body)
        reader = media.reader(name)
        try:
            self.assertEqual(reader.read(100000, 2000), body[100000:102000])
            self.assertEqual(reader.read(len(body) - 5, 99), body[-5:])
            self.assertEqual(reader.read(len(body) + 10, 10), b"")
        finally:
            reader.close()

    def test_compression_is_kept_only_when_it_saves_at_least_five_percent(self):
        _, media = self.raw()
        saves_three = noise(20000) + b"\x00" * 600       # the zeros squeeze to nothing: about 3% smaller
        saves_nine = noise(20000) + b"\x00" * 2000       # about 9% smaller
        for number, body, kept in ((1, saves_three, 0), (2, saves_nine, 1)):
            squeezed = len(zlib.compress(body, 1))
            self.assertEqual(1 if squeezed <= len(body) * 0.95 else 0, kept)     # the bodies are what they claim
            name = media.put("%024x.wav" % number, [body])
            self.assertEqual(self.stored(name), (len(body), kept, squeezed if kept else len(body)))
            self.assertEqual(self.back(media, name), body)
        self.assertEqual((storage_sql.COMPRESS_MUST_SAVE, storage_sql.COMPRESS_LEVEL), (0.05, 1))

    def test_sizes_are_those_of_the_originals(self):
        _, media = self.raw()
        media.put("%024x.wav" % 1, [wav(100 * K)], created=NOW)
        media.put("%024x.jpg" % 2, [photo(50 * K)], created=NOW + 1)
        self.assertEqual(sorted(media.entries()), [("%024x.wav" % 1, 100 * K, NOW), ("%024x.jpg" % 2, 50 * K, NOW + 1)])
        held, original = media.stored_bytes()
        self.assertEqual(original, 150 * K)
        self.assertTrue(50 * K < held < 60 * K, held)

    def test_a_blob_sent_in_pieces_is_whole_again(self):
        # MySQL has a packet limit, so a large blob goes in pieces that the
        # database joins (CONCAT). SQLite never needs to, so this path cannot
        # run as it does in production; what is checked here is the cutting
        # into pieces. SQLite's own joining ("data || ?", never used, since
        # its piece size is None) would turn the blob into text, hence the CAST.
        jobs, media = self.raw()
        self.assertIsNone(jobs.db.blob_piece)
        jobs.db._blob_piece = 1000
        jobs.db.dialect.append_blob = "data = CAST(data || %s AS BLOB)"
        for number, body in ((1, photo(10 * K + 17)), (2, wav(300 * K)), (3, photo(1000)), (4, photo(999))):
            name = media.put("%024x.jpg" % number, [body])
            self.assertEqual(self.back(media, name), body, number)
            self.assertEqual(self.stored(name)[0], len(body))

    def test_a_damaged_blob_is_a_storage_error_not_wrong_bytes(self):
        _, media = self.raw()
        name = media.put("%024x.wav" % 1, [wav(50 * K)])
        self.sql("UPDATE handyman_media SET data = x'00112233445566778899' WHERE file_name = ?", (name,))
        reader = media.reader(name)
        with self.assertRaises(StorageError) as damaged:
            reader.read(0, 10)
        self.assertIn("is damaged", str(damaged.exception))

    def test_exists_delete_and_what_is_not_there(self):
        _, media = self.raw()
        name = media.save("jpg", [jpeg()])
        self.assertRegex(name, r"^[0-9a-f]{24}\.jpg$")
        self.assertTrue(media.exists(name))
        self.assertEqual((media.exists("ffffffffffffffffffffffff.jpg"), media.reader("ffffffffffffffffffffffff.jpg")), (False, None))
        self.assertEqual((media.exists("' OR '1'='1"), media.reader("' OR '1'='1")), (False, None))
        media.delete(name)
        media.delete(name)
        self.assertEqual((media.exists(name), media.entries()), (False, []))

    def test_storing_under_the_same_name_again_replaces_an_unattached_upload(self):
        _, media = self.raw()
        media.put("%024x.jpg" % 1, [jpeg(100)])
        media.put("%024x.jpg" % 1, [jpeg(300)])
        self.assertEqual(media.entries()[0][1], 300)
        self.assertEqual(len(media.entries()), 1)

    def test_sweep_deletes_only_old_uploads_that_no_job_carries(self):
        jobs, media = self.raw()
        long_ago = int(time.time()) - 7200
        old_stray = media.put("%024x.jpg" % 1, [jpeg()], created=long_ago)
        old_attached = media.put("%024x.jpg" % 2, [jpeg()], created=long_ago)
        new_stray = media.put("%024x.jpg" % 3, [jpeg()])
        jobs.add_job(job_record(1, NOW, media=[{"file": old_attached, "kind": "image"}]))
        media.sweep(set(), 3600)       # `keep` is not needed: the table knows what is attached
        self.assertEqual(sorted(name for name, _, _ in media.entries()), sorted([old_attached, new_stray]))
        self.assertFalse(media.exists(old_stray))

    def test_an_empty_database_holds_nothing(self):
        _, media = self.raw()
        self.assertEqual(media.stored_bytes(), (0, 0))


# ---- jobs and comments in the database -----------------------------------------

class JobsInTheDatabase(SqlCase):
    def test_a_job_round_trips(self):
        jobs, media = self.raw()
        names = [media.put("%024x.jpg" % 1, [jpeg()]), media.put("%024x.wav" % 2, [wav()])]
        record = job_record(1, NOW, title="\u0d15\u0d4a\u0d1a\u0d4d\u0d1a\u0d3f \U0001f527", description="Two\nlines", category="painting",
                            area="Fort Kochi", contact_name="Anu", contact="anu@gmail.com", budget=750,
                            owner=visitor_id(ANU), resolved=NOW + 9, views=3, likes=2, dislikes=1,
                            media=[{"file": names[1], "kind": "audio"}, {"file": names[0], "kind": "image"}],
                            comments=[{"id": "c1", "created": NOW + 1, "name": "Cat", "text": "one"},
                                      {"id": "c2", "created": NOW + 2, "name": "", "text": "two"}])
        jobs.add_job(record)
        self.assertEqual(jobs.get_job(record["id"]), dict(record, comment_count=2))
        self.assertEqual(jobs.list_jobs(), [dict((key, value) for key, value in dict(record, comment_count=2).items()
                                                 if key != "comments")])
        self.assertEqual((jobs.count_jobs(), jobs.attached_media(), jobs.get_job("nope")), (1, set(names), None))

    def test_text_is_data_never_sql(self):
        jobs, _ = self.raw()
        nasty = "Robert'); DROP TABLE handyman_jobs;-- \" \\ % _ ? %s {jobs}"
        record = job_record(1, NOW, title=nasty, description=nasty, area=nasty, contact_name=nasty, contact=nasty)
        jobs.add_job(record)
        jobs.add_comment(record["id"], {"id": "c1", "created": NOW, "name": nasty, "text": nasty}, 5)
        got = jobs.get_job(record["id"])
        self.assertEqual((got["title"], got["description"], got["area"], got["contact_name"], got["contact"]), (nasty,) * 5)
        self.assertEqual((got["comments"][0]["name"], got["comments"][0]["text"]), (nasty, nasty))
        self.assertIsNone(jobs.get_job("x' OR '1'='1"))
        self.assertIsNone(jobs.delete_job("x' OR '1'='1"))
        self.assertEqual(jobs.count_jobs(), 1)

    def test_adding_a_job_is_all_or_nothing(self):
        jobs, media = self.raw()
        free = media.put("%024x.jpg" % 1, [jpeg()])
        taken = media.put("%024x.jpg" % 2, [jpeg()])
        jobs.add_job(job_record(1, NOW, media=[{"file": taken, "kind": "image"}]))
        for wanted in ([free, taken], [free, "ffffffffffffffffffffffff.jpg"]):
            with self.assertRaises(MediaInUse):
                jobs.add_job(job_record(2, NOW, media=[{"file": name, "kind": "image"} for name in wanted]))
            self.assertEqual(jobs.count_jobs(), 1)
            self.assertEqual(self.sql("SELECT job_id FROM handyman_media WHERE file_name = ?", (free,)), [(None,)])
            self.assertEqual(self.sql("SELECT COUNT(*) FROM handyman_job_meta"), [(1,)])
        jobs.add_job(job_record(2, NOW, media=[{"file": free, "kind": "image"}]))     # still free for a job that is whole

    def test_deleting_a_job_removes_every_row_of_it(self):
        jobs, media = self.raw()
        name = media.put("%024x.jpg" % 1, [jpeg()])
        record = job_record(1, NOW, media=[{"file": name, "kind": "image"}])
        jobs.add_job(record)
        jobs.add_job(job_record(2, NOW))
        jobs.add_comment(record["id"], {"id": "c1", "created": NOW, "name": "Cat", "text": "hi"}, 5)
        removed = jobs.delete_job(record["id"])
        self.assertEqual((removed["id"], removed["media"], [c["text"] for c in removed["comments"]]), (record["id"], record["media"], ["hi"]))
        self.assertEqual([self.sql("SELECT COUNT(*) FROM handyman_%s" % table)[0][0] for table in
                          ("jobs", "job_meta", "comments", "media")], [1, 1, 0, 0])
        self.assertIsNone(jobs.delete_job(record["id"]))

    def test_counters_add_up_and_stop_at_the_limit_in_the_database_itself(self):
        jobs, _ = self.raw()
        record = job_record(1, NOW)
        jobs.add_job(record)
        self.assertEqual(jobs.bump(record["id"], "views")["views"], 1)
        self.assertEqual(jobs.bump(record["id"], "views", 41)["views"], 42)
        self.assertEqual(jobs.bump(record["id"], "likes", 60, limit=101)["likes"], 60)
        self.assertEqual(jobs.bump(record["id"], "likes", 60, limit=101)["likes"], 101)     # two workers' batches: 120, held at 101
        self.assertEqual(jobs.bump(record["id"], "likes", 1, limit=101)["likes"], 101)
        self.assertEqual(jobs.bump(record["id"], "dislikes", 500, limit=101)["dislikes"], 101)
        self.assertNotIn("comments", jobs.bump(record["id"], "views", 0))
        self.assertIsNone(jobs.bump("1700000000000-ffffffff", "views"))
        self.assertEqual(jobs.counters(), {record["id"]: {"views": 42, "likes": 101, "dislikes": 101, "comment_count": 0, "resolved": 0}})

    def test_only_the_three_counters_can_be_bumped(self):
        jobs, _ = self.raw()
        record = job_record(1, NOW)
        jobs.add_job(record)
        for field in ("title", "comment_count", "resolved", "views = 99, likes", "views; DROP TABLE handyman_jobs", ""):
            with self.assertRaises(ValueError):
                jobs.bump(record["id"], field)
        self.assertEqual(jobs.get_job(record["id"])["views"], 0)

    def test_comments_keep_their_order_and_the_newest(self):
        jobs, _ = self.raw()
        record = job_record(1, NOW)
        jobs.add_job(record)
        for number in range(7):
            job = jobs.add_comment(record["id"], {"id": "c%d" % number, "created": NOW, "name": "n", "text": "comment %d" % number}, 3)
            self.assertEqual(job["comment_count"], min(number + 1, 3))
        self.assertEqual([c["text"] for c in job["comments"]], ["comment 4", "comment 5", "comment 6"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM handyman_comments"), [(3,)])
        self.assertEqual(jobs.list_jobs()[0]["comment_count"], 3)
        self.assertNotIn("comments", jobs.list_jobs()[0])
        self.assertIsNone(jobs.add_comment("1700000000000-ffffffff", {"id": "x", "created": NOW, "text": "lost"}, 3))

    def test_comments_copied_in_without_ids_get_one_each(self):
        jobs, _ = self.raw()
        record = job_record(1, NOW, comments=[{"created": NOW, "name": "a", "text": "one"}, {"text": "two"}])
        jobs.add_job(record)
        comments = jobs.get_job(record["id"])["comments"]
        self.assertEqual([c["text"] for c in comments], ["one", "two"])
        self.assertEqual(len(set(c["id"] for c in comments)), 2)

    def test_resolved(self):
        jobs, _ = self.raw()
        record = job_record(1, NOW)
        jobs.add_job(record)
        self.assertEqual(jobs.get_job(record["id"])["resolved"], 0)
        self.assertEqual(jobs.set_resolved(record["id"], NOW + 5)["resolved"], NOW + 5)
        self.assertEqual((jobs.get_job(record["id"])["resolved"], jobs.list_jobs()[0]["resolved"]), (NOW + 5, NOW + 5))
        self.assertEqual(jobs.set_resolved(record["id"], 0)["resolved"], 0)
        self.assertIsNone(jobs.set_resolved("1700000000000-ffffffff", NOW))

    def test_the_database_orders_the_board_by_the_same_formula(self):
        jobs, _ = self.raw()
        records = helpers.varied_jobs(NOW)
        for record in records:
            jobs.add_job(record)
        for ranking in (Ranking(), Ranking(hours_per_doubling=1), Ranking(view_weight=0, like_weight=1, comment_weight=1),
                        Ranking(hours_per_doubling=0)):
            in_python = sorted(records, key=lambda job: (ranking.score(job), job["id"]), reverse=True)
            self.assertEqual([job["id"] for job in jobs.list_ranked(ranking)], [job["id"] for job in in_python])
        self.assertEqual([job["id"] for job in jobs.list_jobs()], sorted((r["id"] for r in records), reverse=True))

    def test_two_backends_on_one_database_see_each_other_at_once(self):
        one, _ = self.raw()
        other, _ = self.raw()
        record = job_record(1, NOW)
        one.add_job(record)
        other.bump(record["id"], "likes", 2)
        self.assertEqual(one.get_job(record["id"])["likes"], 2)


class PeopleInTheDatabase(SqlCase):
    def people(self):
        people = storage_sql.make_profiles("sqlite", self.data_dir, {})
        self.addCleanup(people.db.close)
        return people

    def test_activity_adds_up(self):
        people = self.people()
        self.assertEqual((people.ready(), people.all_profiles()), (True, []))
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW), ("ben", "", {"likes": 1, "dislikes": 2}, NOW + 5)])
        people.add_activity([("anu", "", {"comments": 2, "posts": 1}, NOW + 9)])
        by_id = dict((record["id"], record) for record in people.all_profiles())
        self.assertEqual(by_id["anu"], {"id": "anu", "name": "Anu", "posts": 2, "comments": 2, "likes": 0, "dislikes": 0,
                                        "first_seen": NOW, "last_seen": NOW + 9})
        self.assertEqual(by_id["ben"], {"id": "ben", "name": "", "posts": 0, "comments": 0, "likes": 1, "dislikes": 2,
                                        "first_seen": NOW + 5, "last_seen": NOW + 5})
        people.add_activity([("anu", "Anu Mathew", {"likes": 1}, NOW + 10), ("cat", "Cat", {}, NOW)])
        by_id = dict((record["id"], record) for record in people.all_profiles())
        self.assertEqual((by_id["anu"]["name"], by_id["anu"]["likes"], sorted(by_id)), ("Anu Mathew", 1, ["anu", "ben"]))
        people.remove_profiles(["ben", "nobody"])
        people.remove_profiles([])
        self.assertEqual([record["id"] for record in people.all_profiles()], ["anu"])

    def test_it_borrows_the_connections_of_the_jobs(self):
        jobs, _ = self.storage()
        self.addCleanup(jobs.close)
        people = make_profiles("sqlite", self.data_dir, dict(QUIET_ENV), jobs=jobs)
        self.assertIs(people.backend.db, jobs.backend.db)

    def test_without_its_table_nothing_is_kept_and_nothing_fails(self):
        self.old_database()
        self.like_mysql()
        people = self.people()
        self.assertFalse(people.ready())
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW)])
        people.remove_profiles(["anu"])
        self.assertEqual(people.all_profiles(), [])
        self.command("create-tables")
        self.assertFalse(people.ready())           # it looks again once a minute, not on every call
        people.db.looked -= people.db.LOOK_AGAIN_SECONDS
        self.assertTrue(people.ready())
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW)])
        self.assertEqual([record["posts"] for record in people.all_profiles()], [1])


# ---- connections ---------------------------------------------------------------

class Lost(Exception):
    """Stands for the driver saying the connection has gone away."""


class DialectWhoseConnectionsCanBeLost(storage_sql.SQLiteDialect):
    lost = (Lost,)

    def __init__(self, env, data_dir):
        storage_sql.SQLiteDialect.__init__(self, env, data_dir)
        self.lost = (Lost,)
        self.connections = 0

    def connect(self):
        self.connections += 1
        return storage_sql.SQLiteDialect.connect(self)


class Connections(SqlCase):
    def database(self):
        database = storage_sql.Database(DialectWhoseConnectionsCanBeLost({}, self.data_dir), storage_sql.table_names({}))
        database.create_tables()
        self.addCleanup(database.close)
        return database

    def count(self, database):
        return database.run(lambda x: x("SELECT COUNT(*) FROM {jobs}").fetchone()[0])

    def insert(self, x, number):
        x("INSERT INTO {jobs} (id, created, title, description, category, area, contact_name, contact)"
          " VALUES (%s, 1, 't', '', 'other', '', '', '')", ("job%d" % number,))

    def test_work_that_fails_leaves_nothing_behind(self):
        database = self.database()

        def work(x):
            self.insert(x, 1)
            raise ValueError("changed my mind")
        with self.assertRaises(ValueError):
            database.run(work)
        self.assertEqual(self.count(database), 0)
        database.run(lambda x: self.insert(x, 1))
        self.assertEqual(self.count(database), 1)

    def test_what_the_database_refuses_is_a_storage_error_in_one_line(self):
        database = self.database()

        def work(x):
            self.insert(x, 1)
            x("SELECT * FROM no_such_table\nWHERE nothing")
        with self.assertRaises(StorageError) as refused:
            database.run(work)
        message = str(refused.exception)
        self.assertTrue(message.startswith("The database refused: "), message)
        self.assertEqual(len(message.splitlines()), 1)
        self.assertLessEqual(len(message), 330)
        self.assertEqual(self.count(database), 0)        # and the insert before it was rolled back

    def test_a_connection_that_died_is_replaced_and_the_work_tried_once_more(self):
        database = self.database()
        before = database.dialect.connections
        tries = []

        def work(x):
            tries.append(1)
            if len(tries) == 1:
                raise Lost("server has gone away")
            return x("SELECT 41 + 1").fetchone()[0]
        self.assertEqual(database.run(work), 42)
        self.assertEqual((len(tries), database.dialect.connections - before), (2, 1))

    def test_a_database_that_stays_away_is_a_storage_error(self):
        database = self.database()
        tries = []

        def work(x):
            tries.append(1)
            raise Lost("server\nhas gone away")
        with self.assertRaises(StorageError) as gone:
            database.run(work)
        self.assertEqual(str(gone.exception), "The database cannot be reached: server has gone away")
        self.assertEqual(len(tries), 2)
        self.assertEqual(self.count(database), 0)        # and it works again when the database is back

    def test_one_connection_is_reused(self):
        database = self.database()
        before = database.dialect.connections
        for _ in range(20):
            self.count(database)
        self.assertLessEqual(database.dialect.connections - before, 1)


# ---- the same visit on files and on the database -------------------------------

class SameOnFilesAndDatabase(TempDirCase):
    """One scripted visit, played against both backends, must look the same."""

    def visit(self, kind):
        data_dir = self.path(kind)
        jobs, media = make_storage(kind, data_dir, env=dict(QUIET_ENV))
        board = Board(jobs, media, CacheThrottle(MemoryCache()), Settings(max_jobs=4, max_comments_per_job=3, counter_cap=2),
                      storage_kind=kind, profiles=make_profiles(kind, data_dir, env=dict(QUIET_ENV), jobs=jobs))
        self.addCleanup(board.close)
        seen = []

        def look():
            people = board.list_people(CAT)
            seen.append(([(job["title"], job["description"], job["category"], job["area"], job["budget"], job["contact_name"],
                           job["contact"], [item["kind"] for item in job["media"]], job["views"], job["likes"],
                           job["dislikes"], job["comment_count"], bool(job["resolved"]), job["mine"],
                           [(c["name"], c["text"]) for c in board.get_job(job["id"])["comments"]])
                          for job in board.list_jobs(BEN)],
                         [(p["rank"], p["name"], p["score"], p["posts"], p["comments"], p["likes"], p["dislikes"],
                           p["views"], p["you"]) for p in people["people"]],
                         people["total"], people["you"] and people["you"]["rank"], board.health()))

        attachments = [upload(board, body)["file"] for body in (jpeg(30 * K), wav(40 * K))]
        tap = post(board, "Tap \u0d15\u0d4a\u0d1a\u0d4d\u0d1a\u0d3f", visitor=ANU, contact_name="Anu", media=attachments, budget="750.5",
                   description="Drips\n\n\n\n\nall night", category="plumbing", area="  Kaloor ")
        gate = post(board, "Gate", visitor=BEN, contact=" 9847054321 ", category="nonsense")
        look()
        for number in range(5):
            board.react(tap["id"], "like", "fan%d" % number, CAT if number == 0 else "")
            board.comment(gate["id"], {"text": "comment %d" % number, "name": "Cat" if number == 0 else ""}, "c%d" % number, CAT)
        board.react(tap["id"], "dislike", "fan0", CAT)
        board.react(gate["id"], "view", "passer-by")
        board.resolve_job(gate["id"], BEN, "c")
        look()
        for title in ("Third", "Fourth", "Fifth"):      # the fifth pushes the tap, and its attachments, off
            post(board, title, visitor="")
        board.remove_job(gate["id"], BEN)
        look()
        seen.append(sorted((size for _, size, _ in board.media.entries())))
        refusals = []
        for call in (lambda: board.create_job(a_post(title=""), "x", ANU), lambda: board.get_job(tap["id"]),
                     lambda: board.remove_job(gate["id"], BEN), lambda: board.react("nonsense", "like", "x"),
                     lambda: board.create_job(a_post(media=attachments), "x", ANU)):
            try:
                call()
                refusals.append("accepted")
            except Exception as refused:
                refusals.append((type(refused).__name__, getattr(refused, "status", None), str(refused)))
        seen.append(refusals)
        board.close()
        jobs, media = make_storage(kind, data_dir, env=dict(QUIET_ENV))
        board = Board(jobs, media, CacheThrottle(MemoryCache()), Settings(max_jobs=4, max_comments_per_job=3, counter_cap=2),
                      storage_kind=kind, profiles=make_profiles(kind, data_dir, env=dict(QUIET_ENV), jobs=jobs))
        self.addCleanup(board.close)
        look()
        return [repr(item).replace(repr(kind), "<backend>") for item in seen]

    def test_the_same_visit_looks_the_same(self):
        on_files, on_database = self.visit("file"), self.visit("sqlite")
        self.assertEqual(len(on_files), 6)
        for step, (one, other) in enumerate(zip(on_files, on_database)):
            self.assertEqual(one, other, "step %d" % step)
        self.assertIn("Cat", on_files[1])


if __name__ == "__main__":
    unittest.main()
