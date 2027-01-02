#!/usr/bin/env python3
"""SQL storage for Handyman Kochi: everything in four database tables.

  <prefix>jobs       one row per job: the post itself, which never changes
  <prefix>job_meta   one row per job: what does change, the counters
                     (views, likes, dislikes, comment_count)
  <prefix>comments   one row per comment
  <prefix>media      one row per photo or audio clip, holding the bytes
                     (compressed when that makes them smaller: packed = 1)

Selected with HANDYMAN_STORAGE:

  mysql    MySQL or MariaDB, through the PyMySQL driver (the one thing in this
           project that is not in the standard library). Connection details
           come from the environment and are never written anywhere else:
             HANDYMAN_MYSQL_HOST       required
             HANDYMAN_MYSQL_PORT       default 3306
             HANDYMAN_MYSQL_USER       required
             HANDYMAN_MYSQL_PASSWORD
             HANDYMAN_MYSQL_DATABASE   required
             HANDYMAN_MYSQL_SSL        "1" to require TLS and check the
                                       server's certificate
             HANDYMAN_MYSQL_POOL       connections kept open, default 4
  sqlite   a single local file, standard library only:
             HANDYMAN_SQLITE_FILE      default <data dir>/board.sqlite3

  HANDYMAN_TABLE_PREFIX applies to both, default "handyman_".

The SQL is shared; the two dialects differ only in the few places marked
below. With MySQL the tables are NOT created by the running site, so its
database user needs no more than SELECT, INSERT, UPDATE and DELETE. Create
them once, with a user that may (on Vercel, where the live site runs, the
build of each production deployment does this itself: build() in wsgi.py):

  python3 storage_sql.py create-tables     create the tables that are missing,
                                           and add any column or index added
                                           since; safe to run again
  python3 storage_sql.py schema            print the SQL instead
  python3 storage_sql.py check             connect and say which tables exist

The database may be far away, so what counts here is how often it is asked
and how much comes back, more than what it costs the database to answer:

  - A statement on its own is sent on its own (Database.ask, read, write).
    Only work that must happen together is wrapped in a transaction
    (Database.run), which costs two more trips, BEGIN and COMMIT.
  - Many rows are changed by one statement, not one statement each.
  - Nothing but the fetching of an attachment may touch the rows that hold
    the bytes. Some databases (TiDB) keep the bytes inside the row, so a
    query that reads a row to learn its size has read megabytes. The
    "listing" index holds everything about an attachment except its bytes,
    and the queries below are answered from it alone.
"""

import hashlib
import json
import math
import os
import queue
import re
import sys
import threading
import time
import zlib

from . import default_data_dir
from .storage import (JobStorage, MediaInUse, MediaStorage, PROFILE_COUNTS, ProfileStorage, SEALED_FIELDS, SEALED_MOST,
                      StorageError, UserStorage)

COUNTERS = ("views", "likes", "dislikes")
# A job is read as its post joined to its counters.
JOB_SELECT = ("SELECT j.id, j.created, j.title, j.description, j.category, j.area, j.contact_name, "
              "j.contact, j.budget, COALESCE(m.views, 0), COALESCE(m.likes, 0), COALESCE(m.dislikes, 0), "
              "COALESCE(m.comment_count, 0) FROM {jobs} j LEFT JOIN {meta} m ON m.job_id = j.id")
READ_PIECE = 1024 * 1024   # a blob too big to fetch whole is read back in pieces of this size
WHOLE_BLOB = 8 * 1024 * 1024   # up to this size an attachment is fetched in one statement and held in memory
MAX_FETCHES = 4            # attachments held in memory at once while they are fetched
PARAMETERS = 900           # values given to one statement: older SQLite takes no more than 999
IN_ONE_LIST = PARAMETERS // 2   # values in one IN (...), which some statements carry twice
# Columns added after the tables first existed: (table, column, definition).
# New installs get them from CREATE TABLE; older ones from create-tables,
# which adds what is missing. Until then the site runs without them, so
# every use of such a column must cope with it not being there.
ADDED_COLUMNS = (
    ("jobs", "owner", "VARCHAR(64) NOT NULL DEFAULT ''"),   # who may remove the job
    ("meta", "resolved", "BIGINT NOT NULL DEFAULT 0"),      # when its poster marked it resolved
    # An account's WhatsApp id, number and name, sealed: only on a site that was given a secret (Seals in storage.py)
    ("users", "sealed", "VARCHAR(%d) NOT NULL DEFAULT ''" % SEALED_MOST),
    # When a signed-in browser last used the board: a sign-in left unused too long is signed out (storage.py)
    ("sessions", "used", "BIGINT NOT NULL DEFAULT 0"),
)
# Tables added after the first four. The site runs without them, with what
# needs them switched off, until create-tables has made them.
OPTIONAL_TABLES = ("profiles", "users", "sessions", "cache")
# Every index besides the primary keys: (table, name after the table's own,
# columns). New installs get them with their tables.
FIRST_INDEXES = (
    ("comments", "job", "job_id, seq"),
    ("media", "job", "job_id"),
)
# Indexes added after the tables first existed. Older installs get them from
# create-tables. Until then the site runs without them, only more slowly:
# nothing may depend on one being there.
ADDED_INDEXES = (
    # Everything about an attachment except its bytes, in the order the board
    # reads it. Which attachments a job has, how big they are and which are
    # not attached to anything are then answered from this index alone.
    ("media", "listing", "job_id, sort_order, file_name, kind, size, created"),
)
MAX_BUFFERED_UPLOADS = 4   # uploads held in memory at once before they are written
# Blobs are stored compressed when that makes them smaller. Photos and most
# audio are already compressed (JPEG, WebP, MP3, M4A, Opus), so a second pass
# gains nothing and they are stored as they are; uncompressed audio (WAV) and
# the odd image do shrink. Level 1 is the fast end of zlib. The lossy
# shrinking that really saves space happens in the page, before upload.
COMPRESS_LEVEL = 1
COMPRESS_MUST_SAVE = 0.05   # keep the compressed form only if at least 5% smaller


# ---- dialects: the only places where MySQL and SQLite differ ----------------

class MySQLDialect(object):
    name = "mysql"
    blob = "MEDIUMBLOB"                 # up to 16 MB per attachment
    table_options = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
    creates_tables_itself = False
    # A statement outside a transaction commits by itself, so nothing more
    # is sent after it. A transaction is opened with BEGIN.
    autocommit = True
    # Hosted databases close connections that sit unused (TiDB Cloud after
    # 340 seconds) or have been open long (30 minutes), sometimes without a
    # word, so that the next statement waits out a timeout. A connection
    # older than this is replaced before it is used rather than after.
    idle_seconds = 240
    life_seconds = 1500

    def __init__(self, env):
        try:
            import pymysql
        except ImportError:
            raise StorageError(
                "HANDYMAN_STORAGE=mysql needs the PyMySQL driver. "
                "On Debian or Ubuntu: sudo apt-get install python3-pymysql")
        missing = [name for name in ("HOST", "USER", "DATABASE") if not env.get("HANDYMAN_MYSQL_" + name)]
        if missing:
            raise StorageError("HANDYMAN_STORAGE=mysql needs " + ", ".join("HANDYMAN_MYSQL_" + m for m in missing))
        self.driver = pymysql
        self.errors = (pymysql.MySQLError,)
        self.lost = (pymysql.err.OperationalError, pymysql.err.InterfaceError)
        self.pool_size = max(1, int(env.get("HANDYMAN_MYSQL_POOL", "4")))
        self.settings = dict(
            host=env["HANDYMAN_MYSQL_HOST"],
            port=int(env.get("HANDYMAN_MYSQL_PORT") or 3306),
            user=env["HANDYMAN_MYSQL_USER"],
            password=env.get("HANDYMAN_MYSQL_PASSWORD", ""),
            database=env["HANDYMAN_MYSQL_DATABASE"],
            charset="utf8mb4", autocommit=True,
            connect_timeout=10, read_timeout=60, write_timeout=60,
            max_allowed_packet=64 * 1024 * 1024,
        )
        if env.get("HANDYMAN_MYSQL_SSL", "").strip().lower() in ("1", "true", "yes", "on", "required"):
            import ssl
            self.settings["ssl"] = ssl.create_default_context()
        self.where = "%s@%s:%s/%s" % (self.settings["user"], self.settings["host"],
                                      self.settings["port"], self.settings["database"])

    def connect(self):
        return self.driver.connect(**self.settings)

    def begin(self, connection):
        connection.begin()

    def be_patient(self, seconds):
        """Allow one statement this long: building an index over a large
        table takes minutes, and giving up on it part way must not happen."""
        self.settings["read_timeout"] = seconds

    def sql(self, text):
        return text

    def inline_index(self, name, columns):
        return ", KEY %s (%s)" % (name, columns)

    def separate_index(self, name, table, columns):
        return None

    def index_hint(self, name):
        # Said outright, because the planner may not know how much heavier
        # the rows are than the index when they carry megabytes each.
        return " FORCE INDEX (%s)" % name

    append_blob = "data = CONCAT(data, %s)"
    # Each of these finishes "SELECT <something> ..." and finds a row if the thing is there.
    table_exists = "FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = %s"
    column_exists = ("FROM information_schema.columns WHERE table_schema = DATABASE()"
                     " AND table_name = %s AND column_name = %s")
    index_exists = ("FROM information_schema.statistics WHERE table_schema = DATABASE()"
                    " AND table_name = %s AND index_name = %s")
    # INSERT ... <this> col = ...: change the row that is already there instead.
    on_conflict = " ON DUPLICATE KEY UPDATE "

    def incoming(self, column):
        """The value the INSERT wanted to store, inside on_conflict."""
        return "VALUES(%s)" % column

    def blob_piece(self, read):
        """How much of a blob to send in one statement.

        A whole blob in one INSERT is best (a server such as TiDB rewrites the
        entire row on every change), so pieces are as large as the server's
        packet limit safely allows, leaving room for escaping.
        """
        try:
            limit = int(read("SELECT @@max_allowed_packet")[0][0])
        except (StorageError, TypeError, ValueError, IndexError):
            limit = 4 * 1024 * 1024
        return max(64 * 1024, int(min(limit, 64 * 1024 * 1024) / 2.2))


class SQLiteDialect(object):
    name = "sqlite"
    blob = "BLOB"
    table_options = ""
    creates_tables_itself = True
    pool_size = 1                       # SQLite allows one writer; keep it simple
    # The sqlite3 module opens a transaction by itself before a change, and
    # it stays open until commit: so there is nothing to begin, and there is
    # a commit to make after a statement on its own.
    autocommit = False
    idle_seconds = life_seconds = None  # a local file does not hang up

    def __init__(self, env, data_dir):
        import sqlite3
        self.driver = sqlite3
        self.errors = (sqlite3.Error,)
        self.lost = ()
        self.path = env.get("HANDYMAN_SQLITE_FILE") or os.path.join(data_dir, "board.sqlite3")
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        self.where = self.path
        if sqlite3.sqlite_version_info < (3, 24, 0):
            self.on_conflict = None     # too old for it: rows are then changed one by one

    def connect(self):
        connection = self.driver.connect(self.path, timeout=30, check_same_thread=False)
        connection.create_function("LOG2", 1, lambda x: math.log(x, 2) if x and x > 0 else 0.0)
        return connection

    def begin(self, connection):
        pass

    def be_patient(self, seconds):
        pass

    def sql(self, text):
        return text.replace("%s", "?")

    def inline_index(self, name, columns):
        return ""

    def separate_index(self, name, table, columns):
        return "CREATE INDEX IF NOT EXISTS %s ON %s (%s)" % (name, table, columns)

    def index_hint(self, name):
        return ""   # SQLite reads from an index that has every column asked for without being told

    append_blob = "data = data || %s"
    table_exists = "FROM sqlite_master WHERE type = 'table' AND name = %s"
    column_exists = "FROM pragma_table_info(%s) WHERE name = %s"
    index_exists = "FROM sqlite_master WHERE type = 'index' AND tbl_name = %s AND name = %s"
    on_conflict = " ON CONFLICT (id) DO UPDATE SET "

    def incoming(self, column):
        return "excluded.%s" % column

    def blob_piece(self, read):
        return None   # no packet limit: always the whole blob in one statement


def table_names(env):
    prefix = env.get("HANDYMAN_TABLE_PREFIX", "handyman_")
    if not re.match(r"^[A-Za-z0-9_]{0,24}$", prefix):
        raise StorageError("HANDYMAN_TABLE_PREFIX may only contain letters, digits and underscores.")
    return {"jobs": prefix + "jobs", "meta": prefix + "job_meta",
            "comments": prefix + "comments", "media": prefix + "media",
            "profiles": prefix + "profiles",
            "users": prefix + "users", "sessions": prefix + "sessions", "cache": prefix + "cache"}


def schema(dialect, tables):
    """The tables, as CREATE TABLE IF NOT EXISTS statements.

    Columns are wider than the board's current limits on purpose, so raising a
    limit in the board never needs a change to the tables.
    """
    names = dict(tables, blob=dialect.blob, options=dialect.table_options)
    for table in ("comments", "media"):
        names[table + "_indexes"] = "".join(dialect.inline_index(index_name(tables, table, name), columns)
                                            for owner, name, columns in FIRST_INDEXES + ADDED_INDEXES if owner == table)
    statements = [
        """CREATE TABLE IF NOT EXISTS {jobs} (
  id            VARCHAR(32)  NOT NULL PRIMARY KEY,
  created       BIGINT       NOT NULL,
  title         VARCHAR(255) NOT NULL,
  description   TEXT         NOT NULL,
  category      VARCHAR(32)  NOT NULL,
  area          VARCHAR(255) NOT NULL,
  contact_name  VARCHAR(255) NOT NULL,
  contact       VARCHAR(255) NOT NULL,
  budget        INT          NULL,
  owner         VARCHAR(64)  NOT NULL DEFAULT ''
){options}""",
        """CREATE TABLE IF NOT EXISTS {meta} (
  job_id        VARCHAR(32)  NOT NULL PRIMARY KEY,
  views         INT          NOT NULL DEFAULT 0,
  likes         INT          NOT NULL DEFAULT 0,
  dislikes      INT          NOT NULL DEFAULT 0,
  comment_count INT          NOT NULL DEFAULT 0,
  updated       BIGINT       NOT NULL DEFAULT 0,
  resolved      BIGINT       NOT NULL DEFAULT 0
){options}""",
        """CREATE TABLE IF NOT EXISTS {comments} (
  job_id   VARCHAR(32)  NOT NULL,
  id       VARCHAR(32)  NOT NULL,
  seq      BIGINT       NOT NULL,
  created  BIGINT       NOT NULL,
  name     VARCHAR(255) NOT NULL,
  body     TEXT         NOT NULL,
  PRIMARY KEY (job_id, id){comments_indexes}
){options}""",
        """CREATE TABLE IF NOT EXISTS {media} (
  file_name VARCHAR(64) NOT NULL PRIMARY KEY,
  job_id    VARCHAR(32) NULL,
  sort_order INT        NOT NULL DEFAULT 0,
  kind      VARCHAR(16) NOT NULL DEFAULT '',
  size      INT         NOT NULL,
  packed    INT         NOT NULL DEFAULT 0,
  created   BIGINT      NOT NULL,
  data      {blob}  NOT NULL{media_indexes}
){options}""",
        """CREATE TABLE IF NOT EXISTS {profiles} (
  id         VARCHAR(64)  NOT NULL PRIMARY KEY,
  name       VARCHAR(255) NOT NULL DEFAULT '',
  posts      INT          NOT NULL DEFAULT 0,
  comments   INT          NOT NULL DEFAULT 0,
  likes      INT          NOT NULL DEFAULT 0,
  dislikes   INT          NOT NULL DEFAULT 0,
  first_seen BIGINT       NOT NULL DEFAULT 0,
  last_seen  BIGINT       NOT NULL DEFAULT 0
){options}""",
        """CREATE TABLE IF NOT EXISTS {users} (
  id         VARCHAR(64)  NOT NULL PRIMARY KEY,
  wa         VARCHAR(64)  NOT NULL DEFAULT '',
  phone      VARCHAR(32)  NOT NULL DEFAULT '',
  name       VARCHAR(255) NOT NULL DEFAULT '',
  created    BIGINT       NOT NULL DEFAULT 0,
  last_seen  BIGINT       NOT NULL DEFAULT 0,
  sealed     VARCHAR(%d) NOT NULL DEFAULT ''
){options}""" % SEALED_MOST,
        """CREATE TABLE IF NOT EXISTS {sessions} (
  browser    VARCHAR(64)  NOT NULL PRIMARY KEY,
  user_id    VARCHAR(64)  NOT NULL,
  active     INT          NOT NULL DEFAULT 1,
  created    BIGINT       NOT NULL DEFAULT 0,
  used       BIGINT       NOT NULL DEFAULT 0
){options}""",
        """CREATE TABLE IF NOT EXISTS {cache} (
  k          VARCHAR(64)  NOT NULL PRIMARY KEY,
  v          TEXT         NULL,
  n          BIGINT       NOT NULL DEFAULT 0,
  e          DOUBLE       NULL
){options}""",
    ]
    separate = [dialect.separate_index(index_name(tables, table, name), tables[table], columns)
                for table, name, columns in FIRST_INDEXES + ADDED_INDEXES]
    return [statement.format(**names) for statement in statements] + [statement for statement in separate if statement]


def index_name(tables, table, name):
    """Index names carry their table's name: in SQLite they are one namespace."""
    return "%s_%s" % (tables[table], name)


# ---- connections ---------------------------------------------------------------

class Refused(StorageError):
    """The database was reached and would not do what it was asked."""


class Alone(object):
    """Work that needs no transaction around it: see Database.ask."""

    def __init__(self, work):
        self.work = work

    def __call__(self, execute):
        return self.work(execute)


class Database(object):
    """A small pool of connections, and two ways to use them: run(work) for
    what must happen together, ask(work) for everything else. Both go
    through run, which is therefore the one door to the database."""

    LOOK_AGAIN_SECONDS = 60    # how often to look for something create-tables has yet to add
    WAIT_AFTER_FAILURE = 5     # seconds before trying to connect again once that has failed

    def __init__(self, dialect, tables):
        self.dialect = dialect
        self.tables = tables
        self.idle = queue.LifoQueue()   # (connection, when it was opened, when it was last used)
        self.slots = threading.BoundedSemaphore(dialect.pool_size)
        self._blob_piece = False   # not asked yet
        # What create-tables has yet to add to this database. Until looked for
        # (see look), nothing optional is taken to be there.
        self.absent = set()        # (table, column) from ADDED_COLUMNS
        self.absent_tables = set(OPTIONAL_TABLES)
        self.absent_indexes = set((table, name) for table, name, _ in ADDED_INDEXES)
        self.lacking = set()       # every table that is not there, optional or not
        self.looked = 0.0
        self.hints = True          # until the database refuses one
        self.looks_one_by_one = False   # until it refuses to be asked everything in one statement
        self.down_until = 0.0
        self.down_reason = ""

    @property
    def blob_piece(self):
        if self._blob_piece is False:
            self._blob_piece = self.dialect.blob_piece(self.read)
        return self._blob_piece

    def q(self, text, hints=True):
        """Fill in the table names and adapt the placeholders.

        "{media_by_listing}" is the media table read through its listing
        index: the table's name and, once that index is there, the dialect's
        way of saying so. Before that it is simply the table.
        """
        names = self.tables
        if "_by_" in text:
            names = dict(names)
            for table, name, _ in ADDED_INDEXES:
                there = hints and self.hints and (table, name) not in self.absent_indexes
                names["%s_by_%s" % (table, name)] = self.tables[table] + (
                    self.dialect.index_hint(index_name(self.tables, table, name)) if there else "")
        return self.dialect.sql(text.format(**names))

    def run(self, work):
        """Call work(execute) inside one transaction and return what it returns.

        execute(sql, params) returns a cursor. The transaction is committed if
        work returns and rolled back if it raises. A connection that turns out
        to be dead is replaced and the work is tried once more, so work must
        be safe to run twice.

        Work wrapped in Alone gets no transaction: see ask.
        """
        return self._use(work, not isinstance(work, Alone))

    def ask(self, work):
        """Call work(execute) with no transaction around it: each statement
        stands on its own and sees the latest data. For reading, and for a
        single change. Tried once more on a dead connection, like run."""
        return self.run(Alone(work))

    def read(self, sql, params=()):
        """One statement on its own; returns all its rows."""
        return self.ask(lambda x: x(sql, params).fetchall())

    def write(self, sql, params=()):
        """One statement on its own; returns how many rows it changed."""
        return self.ask(lambda x: x(sql, params).rowcount)

    def _use(self, work, transaction):
        if not self.slots.acquire(timeout=20):
            raise StorageError("The database is busy.")
        pooled, unhinted = True, None
        try:
            for attempt in (1, 2):
                connection, born = self._idle_connection() if pooled else (None, 0.0)
                reused = connection is not None
                if connection is None:
                    connection, born = self._open(), time.time()
                cursors, hinted = [], []
                try:
                    def execute(sql, params=()):
                        text = self.q(sql)
                        if "_by_" in sql and text != self.q(sql, hints=False):
                            hinted.append(sql)
                        cursor = connection.cursor()
                        cursors.append(cursor)
                        cursor.execute(text, params)
                        return cursor

                    if transaction:
                        self.dialect.begin(connection)
                    result = work(execute)
                    if transaction or not self.dialect.autocommit:
                        connection.commit()
                    for cursor in cursors:
                        cursor.close()
                    self.idle.put((connection, born, time.time()))
                    if unhinted:
                        sys.stderr.write("the database refused an index hint (%s); going on without them\n" % unhinted)
                        unhinted = None
                    return result
                except self.dialect.lost as exc:
                    self._discard(connection)
                    if reused:
                        self._discard_idle()   # the others have sat unused at least as long
                    if attempt == 2:
                        raise StorageError("The database cannot be reached: %s" % _brief(exc))
                    pooled = False             # next time on a connection made for the purpose
                except self.dialect.errors as exc:
                    self._roll_back(connection, born)
                    if hinted and self.hints and attempt == 1:
                        # Naming the index is a help, never a need. Should the
                        # database not take it, the plain statement is tried,
                        # and if that works no index is named again.
                        self.hints, unhinted = False, _brief(exc)
                        continue
                    raise Refused("The database refused: %s" % _brief(exc))
                except Exception:
                    self._roll_back(connection, born)
                    raise
        finally:
            if unhinted:
                self.hints = True   # the plain statement fared no better: it was not the hint
            self.slots.release()

    def _open(self):
        """A new connection. Once the database cannot be reached, the next
        few seconds' callers are told so at once instead of each waiting out
        its own timeout."""
        if time.time() < self.down_until:
            raise StorageError("The database cannot be reached: %s" % self.down_reason)
        for attempt in (1, 2):
            started = time.time()
            try:
                return self.dialect.connect()
            except self.dialect.errors as exc:
                if not isinstance(exc, self.dialect.lost):
                    raise Refused("The database refused: %s" % _brief(exc))
                if attempt == 1 and time.time() - started < 1:
                    continue   # turned away at once: a hiccup more often than an outage
                self.down_reason = _brief(exc)
                self.down_until = time.time() + self.WAIT_AFTER_FAILURE
                raise StorageError("The database cannot be reached: %s" % self.down_reason)

    def _idle_connection(self):
        """A connection waiting to be used again, unless it has waited too long."""
        while True:
            try:
                connection, born, used = self.idle.get_nowait()
            except queue.Empty:
                return None, 0.0
            now = time.time()
            if ((self.dialect.idle_seconds and now - used > self.dialect.idle_seconds)
                    or (self.dialect.life_seconds and now - born > self.dialect.life_seconds)):
                self._discard(connection)
                continue
            return connection, born

    def _roll_back(self, connection, born):
        try:
            connection.rollback()
            self.idle.put((connection, born, time.time()))
        except Exception:
            self._discard(connection)

    def _discard(self, connection):
        try:
            if connection is not None:
                connection.close()
        except Exception:
            pass

    def _discard_idle(self):
        while True:
            try:
                self._discard(self.idle.get_nowait()[0])
            except queue.Empty:
                return

    # ---- what this database has, and what create-tables has yet to add ---------

    def look(self):
        """Find out, in one statement, which tables are there and which of
        the columns and indexes added later. Remembered, so the rest of the
        backend knows what it can use. Returns the keys of the missing tables."""
        probes = [(("table", key), self.dialect.table_exists, (name,)) for key, name in sorted(self.tables.items())]
        probes += [(("column", (table, column)), self.dialect.column_exists, (self.tables[table], column))
                   for table, column, _ in ADDED_COLUMNS]
        probes += [(("index", (table, name)), self.dialect.index_exists,
                    (self.tables[table], index_name(self.tables, table, name))) for table, name, _ in ADDED_INDEXES]
        found = None
        if not self.looks_one_by_one:
            try:
                rows = self.read(" UNION ALL ".join("SELECT %d %s" % (number, probe[1]) for number, probe in enumerate(probes)),
                                 tuple(value for probe in probes for value in probe[2]))
                found = set(probes[int(row[0])][0] for row in rows)
            except Refused:
                self.looks_one_by_one = True   # this database wants its questions singly
        if found is None:
            found = set()
            for what, where, params in probes:
                try:
                    if self.read("SELECT 1 " + where, params):
                        found.add(what)
                except Refused:
                    if what[0] != "index":   # an index it cannot tell us about is one we do without
                        raise
        gone = set(key for key in self.tables if ("table", key) not in found)
        self.lacking = gone
        self.absent_tables = gone & set(OPTIONAL_TABLES)
        self.absent = set((table, column) for table, column, _ in ADDED_COLUMNS
                          if table not in gone and ("column", (table, column)) not in found)
        self.absent_indexes = set((table, name) for table, name, _ in ADDED_INDEXES
                                  if ("index", (table, name)) not in found)
        self.looked = time.time()
        return gone

    def look_again(self, force=False):
        """If something was missing at the last look, look again: it may have
        been added while the site was running. At most once a minute, unless
        forced, and never the reason anything else fails."""
        if not (self.absent or self.absent_tables or self.absent_indexes):
            return
        if not force and time.time() - self.looked < self.LOOK_AGAIN_SECONDS:
            return
        self.looked = time.time()
        try:
            self.look()
        except StorageError:
            pass

    def missing_tables(self, optional=False):
        """The names of the tables this database lacks: those the site cannot
        run without, or with `optional` every one. Looks first."""
        self.look()
        return self.lacking_tables(optional)

    def lacking_tables(self, optional=False):
        """As missing_tables, from the last look."""
        return sorted(self.tables[key] for key in self.lacking if optional or key not in OPTIONAL_TABLES)

    def has_table(self, key):
        return key not in self.absent_tables

    def missing_columns(self):
        """Which of ADDED_COLUMNS this database does not have yet. Looks first."""
        self.look()
        return sorted(self.absent)

    def has(self, table, column):
        return (table, column) not in self.absent

    def missing_indexes(self):
        """Which of ADDED_INDEXES are not there yet, on tables that are. From the last look."""
        return sorted(pair for pair in self.absent_indexes if pair[0] not in self.lacking)

    def create_tables(self):
        """Create the tables that are missing, then add the columns and the
        indexes that are missing. Never changes or removes anything that is
        already there, so it can be run any number of times.

        Returns the columns it added to tables that were there before, as
        (table, column); the indexes it added to them are left in
        self.added_indexes, as (table, name), and those it could not add in
        self.refused_indexes, as (table, name, why). An index is a help and
        never a need, so failing to add one does not stop the rest.
        """
        self.look()
        without_index = set(self.missing_indexes())   # on tables that are already there
        self.ask(lambda x: [x(statement.replace("{", "{{").replace("}", "}}"))
                            for statement in schema(self.dialect, self.tables)] and None)
        self.look()
        added = sorted(self.absent)
        for table, column in added:
            definition = [d for t, c, d in ADDED_COLUMNS if (t, c) == (table, column)][0]
            self.write("ALTER TABLE " + self.tables[table] + " ADD COLUMN " + column + " " + definition)
        self.refused_indexes = []
        for table, name in self.missing_indexes():
            columns = [c for t, n, c in ADDED_INDEXES if (t, n) == (table, name)][0]
            try:
                self.write("CREATE INDEX %s ON %s (%s)" % (index_name(self.tables, table, name), self.tables[table], columns))
            except Refused as exc:
                self.refused_indexes.append((table, name, str(exc)))
        self.look()
        self.added_indexes = sorted(without_index - self.absent_indexes)
        return added

    def close(self):
        self._discard_idle()


def _brief(exc):
    """A database error as one short line, for the log."""
    return " ".join(str(exc).split())[:300]


# ---- jobs and comments ---------------------------------------------------------

def _pieces(items, size):
    """`items` as lists of at most `size`."""
    items = list(items)
    return [items[start:start + size] for start in range(0, len(items), size)]


def _marks(values):
    """One placeholder for each of `values`, for IN (...) and VALUES (...)."""
    return ", ".join(["%s"] * len(values))


def _send(db, statements):
    """Changes as (sql, params): one goes on its own, several go together or not at all."""
    if len(statements) == 1:
        db.write(*statements[0])
    elif statements:
        db.run(lambda x: [x(sql, params) for sql, params in statements] and None)


class SqlJobStorage(JobStorage):
    """Jobs, counters and comments in the database. Nothing is kept in memory."""

    def __init__(self, db):
        self.db = db

    @property
    def select(self):
        # "owner" and "resolved" joined the tables later. Where one is not
        # there yet a constant stands in, so the columns keep their places.
        owner = "j.owner" if self.db.has("jobs", "owner") else "''"
        resolved = "COALESCE(m.resolved, 0)" if self.db.has("meta", "resolved") else "0"
        return JOB_SELECT.replace(" FROM {jobs} j", ", %s, %s FROM {jobs} j" % (owner, resolved))

    @staticmethod
    def _job(row, media):
        return {
            "owner": row[13] or "",
            "resolved": int(row[14] or 0),
            "id": row[0], "created": int(row[1]), "title": row[2], "description": row[3],
            "category": row[4], "area": row[5], "contact_name": row[6], "contact": row[7],
            "budget": None if row[8] is None else int(row[8]),
            "media": media,
            "views": int(row[9]), "likes": int(row[10]), "dislikes": int(row[11]),
            "comment_count": int(row[12]),
        }

    @staticmethod
    def _media(x, where, params=()):
        """{job id: its attachments in order}, read from the listing index:
        the rows themselves, which hold the bytes, are not touched."""
        media = {}
        for job_id, name, kind in x("SELECT job_id, file_name, kind FROM {media_by_listing} WHERE " + where
                                    + " ORDER BY job_id, sort_order", params).fetchall():
            media.setdefault(job_id, []).append({"file": name, "kind": kind})
        return media

    @staticmethod
    def _comments(rows):
        return [{"id": row[0], "created": int(row[1]), "name": row[2], "text": row[3]} for row in rows]

    def _list(self, order, params=()):
        def work(x):
            rows = x(self.select + " ORDER BY " + order, params).fetchall()
            media = self._media(x, "job_id IS NOT NULL")
            return [self._job(row, media.get(row[0], [])) for row in rows]
        return self.db.ask(work)

    def _get(self, x, job_id, with_comments=True):
        row = x(self.select + " WHERE j.id = %s", (job_id,)).fetchone()
        if row is None:
            return None
        job = self._job(row, self._media(x, "job_id = %s", (job_id,)).get(job_id, []))
        if with_comments:
            job["comments"] = self._comments(x(
                "SELECT id, created, name, body FROM {comments} WHERE job_id = %s ORDER BY seq, id", (job_id,)).fetchall())
        return job

    def list_jobs(self):
        return self._list("j.id DESC")

    def list_ranked(self, ranking):
        # The board's ordering, done by the database. The numbers come from
        # board.Ranking; the formula must stay the same as Ranking.score.
        return self._list(
            "j.created + 3600 * %s * LOG2(1 + %s * COALESCE(m.views, 0) + %s * COALESCE(m.likes, 0)"
            " + %s * COALESCE(m.comment_count, 0)) DESC, j.id DESC",
            (float(ranking.hours_per_doubling), float(ranking.view_weight),
             float(ranking.like_weight), float(ranking.comment_weight)))

    def count_jobs(self):
        return int(self.db.read("SELECT COUNT(*) FROM {jobs}")[0][0])

    def get_job(self, job_id):
        return self.db.ask(lambda x: self._get(x, job_id))

    def peek_job(self, job_id):
        return self.db.ask(lambda x: self._get(x, job_id, with_comments=False))

    def get_jobs(self, job_ids):
        found = []
        for some in _pieces(job_ids, IN_ONE_LIST):
            def work(x, some=some):
                rows = x(self.select + " WHERE j.id IN (" + _marks(some) + ")", some).fetchall()
                media = self._media(x, "job_id IN (" + _marks(some) + ")", some) if rows else {}
                return [self._job(row, media.get(row[0], [])) for row in rows]
            found.extend(self.db.ask(work))
        return found

    def get_comments(self, job_id):
        return self._comments(self.db.read(
            "SELECT id, created, name, body FROM {comments} WHERE job_id = %s ORDER BY seq, id", (job_id,)))

    def add_job(self, job):
        comments = list(job.get("comments") or [])
        media = list(job.get("media") or [])
        post = [("id", job["id"]), ("created", int(job.get("created") or time.time())), ("title", job.get("title") or ""),
                ("description", job.get("description") or ""), ("category", job.get("category") or "other"),
                ("area", job.get("area") or ""), ("contact_name", job.get("contact_name") or ""),
                ("contact", job.get("contact") or ""), ("budget", job.get("budget"))]
        if self.db.has("jobs", "owner") and job.get("owner"):
            post.append(("owner", str(job["owner"])[:64]))
        meta = [("job_id", job["id"]), ("views", int(job.get("views") or 0)), ("likes", int(job.get("likes") or 0)),
                ("dislikes", int(job.get("dislikes") or 0)), ("comment_count", len(comments)), ("updated", int(time.time()))]
        if self.db.has("meta", "resolved") and job.get("resolved"):
            meta.append(("resolved", int(job["resolved"])))

        def insert(x, table, pairs):
            x("INSERT INTO {%s} (%s) VALUES (%s)" % (table, ", ".join(name for name, _ in pairs), _marks(pairs)),
              tuple(value for _, value in pairs))

        def work(x):
            insert(x, "jobs", post)
            insert(x, "meta", meta)
            if media:
                # All of them in one statement. Each must be there and free:
                # one that is already on another job, or gone, is not changed,
                # and the count comes up short.
                names = [item["file"] for item in media]
                order = " ".join(["WHEN %s THEN %s"] * len(media))
                claimed = x("UPDATE {media} SET job_id = %s, sort_order = CASE file_name " + order + " ELSE sort_order END,"
                            " kind = CASE file_name " + order + " ELSE kind END"
                            " WHERE file_name IN (" + _marks(names) + ") AND job_id IS NULL",
                            (job["id"],) + tuple(value for position, name in enumerate(names) for value in (name, position))
                            + tuple(value for item in media for value in (item["file"], item.get("kind") or ""))
                            + tuple(names))
                if claimed.rowcount != len(media):
                    raise MediaInUse()
            rows = [("%s-%d" % (job["id"][-8:], seq) if not comment.get("id") else str(comment["id"])[:32],
                     job["id"], seq, int(comment.get("created") or 0), comment.get("name") or "", comment.get("text") or "")
                    for seq, comment in enumerate(comments, 1)]
            for some in _pieces(rows, PARAMETERS // 6):
                x("INSERT INTO {comments} (id, job_id, seq, created, name, body) VALUES "
                  + ", ".join(["(%s, %s, %s, %s, %s, %s)"] * len(some)), tuple(value for row in some for value in row))
        self.db.run(work)

    @staticmethod
    def _delete(x, job_id):
        x("DELETE FROM {comments} WHERE job_id = %s", (job_id,))
        x("DELETE FROM {media} WHERE job_id = %s", (job_id,))
        x("DELETE FROM {meta} WHERE job_id = %s", (job_id,))
        return x("DELETE FROM {jobs} WHERE id = %s", (job_id,)).rowcount

    def delete_job(self, job_id):
        def work(x):
            job = self._get(x, job_id)
            if job is None:
                return None
            self._delete(x, job_id)
            return job
        return self.db.run(work)

    def drop_job(self, job_id):
        return self.db.run(lambda x: self._delete(x, job_id)) > 0

    def attached_media(self):
        return set(row[0] for row in self.db.read("SELECT file_name FROM {media_by_listing} WHERE job_id IS NOT NULL"))

    @staticmethod
    def _raised(field, limit):
        """SQL for `field` raised by an amount: (text, how its parameters follow from the amount)."""
        if limit is None:
            return field + " + %s", lambda amount: (int(amount),)
        # One statement, so the cap holds however many clicks arrive at once.
        # A counter that has reached it is left as it is.
        return ("CASE WHEN %(f)s >= %%s THEN %(f)s WHEN %(f)s + %%s > %%s THEN %%s ELSE %(f)s + %%s END" % {"f": field},
                lambda amount: (int(limit), int(amount), int(limit), int(limit), int(amount)))

    def bump(self, job_id, field, amount=1, limit=None):
        if field not in COUNTERS:
            raise ValueError("not a counter: %r" % (field,))
        raised, values = self._raised(field, limit)
        self.db.write("UPDATE {meta} SET " + field + " = " + raised + ", updated = %s WHERE job_id = %s"
                      + ("" if limit is None else " AND " + field + " < %s"),
                      values(amount) + (int(time.time()), job_id) + (() if limit is None else (int(limit),)))
        return self.peek_job(job_id)

    def bump_many(self, changes):
        """Every counter of many jobs in one statement:

          UPDATE meta SET views = CASE job_id WHEN 'a' THEN views + 2 WHEN 'b' THEN views + 1 ELSE views END,
                          likes = CASE job_id WHEN 'a' THEN <likes raised, up to its cap> ELSE likes END, ...
          WHERE job_id IN ('a', 'b')

        One statement is sent on its own. If there are too many jobs for
        one, the statements go together in a transaction, so a failure
        leaves none of them written.
        """
        wanted = {}   # (job id, field) -> [amount, limit]: a counter named twice is raised by the sum
        for job_id, field, amount, limit in changes:
            if field not in COUNTERS:
                raise ValueError("not a counter: %r" % (field,))
            before = wanted.setdefault((job_id, field), [0, limit])
            if before[1] != limit:
                return JobStorage.bump_many(self, changes)   # two caps on one counter: one after the other, then
            before[0] += amount
        cases = {}    # job id -> [(field, "WHEN %s THEN ...", its parameters)]
        for (job_id, field), (amount, limit) in wanted.items():
            raised, values = self._raised(field, limit)
            cases.setdefault(job_id, []).append((field, "WHEN %s THEN " + raised, (job_id,) + values(amount)))
        batches, room = [], 0
        for job_id in sorted(cases):
            needs = 1 + sum(len(params) for _, _, params in cases[job_id])
            if not batches or room < needs:
                batches.append([])
                room = PARAMETERS - 1
            batches[-1].append(job_id)
            room -= needs
        now = int(time.time())
        statements = []
        for some in batches:
            sets, params = [], []
            for field in COUNTERS:
                whens = [(when, values) for job_id in some for changed, when, values in cases[job_id] if changed == field]
                if whens:
                    sets.append("%s = CASE job_id %s ELSE %s END" % (field, " ".join(when for when, _ in whens), field))
                    params.extend(value for _, values in whens for value in values)
            statements.append(("UPDATE {meta} SET " + ", ".join(sets) + ", updated = %s WHERE job_id IN (" + _marks(some) + ")",
                               tuple(params) + (now,) + tuple(some)))
        _send(self.db, statements)

    def counters(self, job_ids=None):
        # Only the small metadata table is read; the posts are not touched.
        self.db.look_again()   # a column may have been added since we last looked
        resolved = "resolved" if self.db.has("meta", "resolved") else "0"
        sql = "SELECT job_id, views, likes, dislikes, comment_count, " + resolved + " FROM {meta}"
        if job_ids is None:
            rows = self.db.read(sql)
        else:
            rows = [row for some in _pieces(job_ids, IN_ONE_LIST)
                    for row in self.db.read(sql + " WHERE job_id IN (" + _marks(some) + ")", some)]
        return dict((row[0], {"views": int(row[1]), "likes": int(row[2]), "dislikes": int(row[3]),
                              "comment_count": int(row[4]), "resolved": int(row[5] or 0)}) for row in rows)

    def totals(self):
        # The same table as counters(), added up by the database: one row
        # comes back instead of one for every job. This is asked once per
        # refresh, which makes it the moment to see whether create-tables
        # has been run since.
        self.db.look_again(force=True)
        resolved = "resolved" if self.db.has("meta", "resolved") else "0"
        row = self.db.read("SELECT COUNT(*), COALESCE(SUM(views), 0), COALESCE(SUM(likes), 0), COALESCE(SUM(dislikes), 0),"
                           " COALESCE(SUM(comment_count), 0), COALESCE(SUM(" + resolved + "), 0), COALESCE(MAX(job_id), '')"
                           " FROM {meta}")[0]
        return {"jobs": int(row[0]), "views": int(row[1]), "likes": int(row[2]), "dislikes": int(row[3]),
                "comment_count": int(row[4]), "resolved": int(row[5]), "newest": row[6] or ""}

    def set_resolved(self, job_id, when):
        if not self.db.has("meta", "resolved"):
            self.db.look_again(force=True)   # it may have been added while the site was running
        if not self.db.has("meta", "resolved"):
            raise StorageError("the %s table has no 'resolved' column yet; add it with: "
                               "python3 storage_sql.py create-tables" % self.db.tables["meta"])
        self.db.write("UPDATE {meta} SET resolved = %s, updated = %s WHERE job_id = %s", (int(when), int(time.time()), job_id))
        return self.peek_job(job_id)

    @staticmethod
    def _append(x, job_id, comment, keep):
        """Add a comment inside a transaction. Returns the job's comments as
        they then are, or None if there is no such job.

        The comments are read once, first, and everything else follows from
        them: the new one's place, which old ones to drop, the new count and
        the list to hand back.
        """
        rows = x("SELECT id, created, name, body, seq FROM {comments} WHERE job_id = %s ORDER BY seq, id", (job_id,)).fetchall()
        seq = (int(rows[-1][4]) if rows else 0) + 1
        # Stored only if the job is there: the row to copy from is the job's own.
        stored = x("INSERT INTO {comments} (id, job_id, seq, created, name, body) SELECT %s, id, %s, %s, %s, %s FROM {jobs} WHERE id = %s",
                   (comment["id"], seq, int(comment["created"]), comment.get("name") or "", comment["text"], job_id))
        if stored.rowcount != 1:
            return None
        rows = [tuple(row) for row in rows] + [(comment["id"], int(comment["created"]), comment.get("name") or "", comment["text"], seq)]
        if len(rows) > keep:
            # Keep the newest `keep`: find the first one past them, drop it and all before it.
            past = int(rows[-keep - 1][4])
            x("DELETE FROM {comments} WHERE job_id = %s AND seq <= %s", (job_id, past))
            rows = [row for row in rows if int(row[4]) > past]
        x("UPDATE {meta} SET comment_count = %s, updated = %s WHERE job_id = %s", (len(rows), int(time.time()), job_id))
        return SqlJobStorage._comments(rows)

    def add_comment(self, job_id, comment, keep):
        def work(x):
            comments = self._append(x, job_id, comment, keep)
            if comments is None:
                return None
            return dict(self._get(x, job_id, with_comments=False), comments=comments)
        return self.db.run(work)

    def append_comment(self, job_id, comment, keep):
        return self.db.run(lambda x: self._append(x, job_id, comment, keep))

    def close(self):
        self.db.close()


# ---- people ----------------------------------------------------------------------

class SqlProfileStorage(ProfileStorage):
    """One row per visitor in the profiles table.

    The table came after the first four, so a database may not have it yet.
    Until create-tables has made it nothing is kept here; whether it is
    there is looked up again once a minute, so no restart is needed.
    """

    FIELDS = ("id", "name") + PROFILE_COUNTS + ("first_seen", "last_seen")

    def __init__(self, db):
        self.db = db
        self.one_by_one = db.dialect.on_conflict is None   # or once the database has refused the other way

    def ready(self):
        if not self.db.has_table("profiles"):
            self.db.look_again()
        return self.db.has_table("profiles")

    def all_profiles(self):
        if not self.ready():
            return []
        rows = self.db.read("SELECT " + ", ".join(self.FIELDS) + " FROM {profiles}")
        return [dict((field, row[i] if field in ("id", "name") else int(row[i] or 0))
                     for i, field in enumerate(self.FIELDS)) for row in rows]

    def totals(self):
        if not self.ready():
            return None
        row = self.db.read("SELECT COUNT(*), " + ", ".join("COALESCE(SUM(%s), 0)" % field for field in PROFILE_COUNTS)
                           + " FROM {profiles}")[0]
        return dict([("people", int(row[0]))] + [(field, int(row[i])) for i, field in enumerate(PROFILE_COUNTS, 1)])

    def add_activity(self, changes):
        if not self.ready():
            return
        rows = [(profile_id, str(name or "")[:255]) + tuple(int(counts.get(field, 0)) for field in PROFILE_COUNTS) + (int(when), int(when))
                for profile_id, name, counts, when in changes]
        rows = [row for row in rows if any(row[2:2 + len(PROFILE_COUNTS)])]
        if not rows:
            return
        if not self.one_by_one:
            try:
                return self._all_at_once(rows)
            except Refused as exc:
                # It will not have this statement, which is written a little
                # differently for every database. The plain way works on all
                # of them and is kept from then on.
                self._one_by_one(rows)
                self.one_by_one = True
                sys.stderr.write("activity is written row by row from now on; all at once was refused: %s\n" % exc)
                return
        self._one_by_one(rows)

    def _all_at_once(self, rows):
        """Every visitor in one statement: a new row for a new visitor, and
        for one already there the counts added to theirs. How a database
        says "or else change the row that is there" is the dialect's."""
        new = self.db.dialect.incoming
        change = ", ".join(["name = CASE WHEN %s = '' THEN name ELSE %s END" % (new("name"), new("name"))]
                           + ["%s = %s + %s" % (field, field, new(field)) for field in PROFILE_COUNTS]
                           + ["last_seen = %s" % new("last_seen")])
        statements = [("INSERT INTO {profiles} (" + ", ".join(self.FIELDS) + ") VALUES "
                       + ", ".join(["(" + _marks(self.FIELDS) + ")"] * len(some)) + self.db.dialect.on_conflict + change,
                       tuple(value for row in some for value in row)) for some in _pieces(rows, PARAMETERS // len(self.FIELDS))]
        _send(self.db, statements)

    def _one_by_one(self, rows):
        adding = ", ".join("%s = %s + %%s" % (field, field) for field in PROFILE_COUNTS)

        def work(x):
            for row in rows:
                profile_id, name, amounts, when = row[0], row[1], row[2:2 + len(PROFILE_COUNTS)], row[-1]
                # UPDATE, then INSERT if there was nothing to update. Should
                # another process insert the same new visitor in between, the
                # INSERT fails, nothing of this batch is kept, and the caller
                # tries it again later.
                named = ", name = %s" if name else ""
                updated = x("UPDATE {profiles} SET " + adding + named + ", last_seen = %s WHERE id = %s",
                            tuple(amounts) + ((name,) if name else ()) + (when, profile_id))
                if updated.rowcount == 0:
                    x("INSERT INTO {profiles} (" + ", ".join(self.FIELDS) + ") VALUES (" + _marks(self.FIELDS) + ")", row)
        self.db.run(work)

    def remove_profiles(self, ids):
        if not ids or not self.ready():
            return
        _send(self.db, [("DELETE FROM {profiles} WHERE id IN (" + _marks(some) + ")", tuple(some))
                        for some in _pieces(ids, IN_ONE_LIST)])


def make_profiles(kind, data_dir, env, jobs=None):
    """Return the people backend. Called by storage.make_profiles.

    `jobs` is the job storage built by make(); its connections are shared
    rather than opening a second pool.
    """
    db = getattr(getattr(jobs, "backend", jobs), "db", None)
    if db is None:
        db = open_database(kind, data_dir, env)
        if db.dialect.creates_tables_itself:
            db.create_tables()
        else:
            db.look()
    return SqlProfileStorage(db)


# ---- accounts ----------------------------------------------------------------------

class SqlUserStorage(UserStorage):
    """Users and their sessions, one row each, in two tables.

    Like the profiles table these came later, so a database may not have
    them yet. Until create-tables has made them nobody can sign in; whether
    they are there is looked up again once a minute, so no restart is needed.
    """

    LOOK_AGAIN_SECONDS = 60
    USER_FIELDS = ("id", "wa", "phone", "name", "created", "last_seen")
    SESSION_FIELDS = ("browser", "user_id", "active", "created")
    NUMBERS = ("created", "last_seen", "active", "used")
    WIDEST = {"sealed": SEALED_MOST}   # every other text column holds 255 characters at most

    def __init__(self, db):
        self.db = db
        self.looked = 0.0

    def _there(self):
        return self.db.has_table("users") and self.db.has_table("sessions")

    def ready(self):
        if not self._there() and time.time() - self.looked >= self.LOOK_AGAIN_SECONDS:
            self.looked = time.time()
            try:
                self.db.missing_tables(optional=True)
            except StorageError:
                pass
        return self._there()

    def seals_kept(self):
        """The column for a user's seal came after the table, so a database
        may not have it yet. Looked for again once a minute, like the rest."""
        if not self.db.has("users", "sealed"):
            self.db.look_again()
        return self.db.has("users", "sealed")

    def _user_fields(self):
        return self.USER_FIELDS + (("sealed",) if self.seals_kept() else ())

    def uses_kept(self):
        """The column for when a session was last used came after the table,
        like the one for a user's seal."""
        if not self.db.has("sessions", "used"):
            self.db.look_again()
        return self.db.has("sessions", "used")

    def _session_fields(self):
        return self.SESSION_FIELDS + (("used",) if self.uses_kept() else ())

    def _rows(self, x, table, fields):
        rows = x("SELECT " + ", ".join(fields) + " FROM {" + table + "}").fetchall()
        return [dict((field, int(row[i] or 0) if field in self.NUMBERS else str(row[i] or ""))
                     for i, field in enumerate(fields)) for row in rows]

    def load(self):
        if not self.ready():
            return [], []
        fields, session_fields = self._user_fields(), self._session_fields()
        # Reading only: no transaction is needed, and each statement sees the latest.
        users, sessions = self.db.ask(lambda x: (self._rows(x, "users", fields),
                                                 self._rows(x, "sessions", session_fields)))
        for user in users:
            if not user.get("sealed"):
                user.pop("sealed", None)   # nothing sealed: the user as it always was
        for session in sessions:
            if not session.get("used"):
                session.pop("used", None)  # from before its use was kept: the session as it always was
        return users, sessions

    def _store(self, x, table, fields, record):
        """UPDATE-then-INSERT rather than an upsert, whose syntax differs between databases."""
        values = [int(record.get(f) or 0) if f in self.NUMBERS else str(record.get(f) or "")[:self.WIDEST.get(f, 255)]
                  for f in fields]
        changed = x("UPDATE {" + table + "} SET " + ", ".join("%s = %%s" % f for f in fields[1:])
                    + " WHERE " + fields[0] + " = %s", tuple(values[1:]) + (values[0],))
        # A row that exists but already says the same counts as unchanged on
        # some databases, so look before inserting.
        if changed.rowcount == 0 and x("SELECT 1 FROM {" + table + "} WHERE " + fields[0] + " = %s",
                                       (values[0],)).fetchone() is None:
            x("INSERT INTO {" + table + "} (" + ", ".join(fields) + ") VALUES ("
              + ", ".join(["%s"] * len(fields)) + ")", tuple(values))

    def save(self, users=(), sessions=()):
        if not self.ready():
            raise StorageError("the database has no tables for accounts yet")

        fields, session_fields = self._user_fields(), self._session_fields()

        def work(x):
            for user in users:
                self._store(x, "users", fields, user)
            for session in sessions:
                self._store(x, "sessions", session_fields, session)
        self.db.run(work)

    def replace_users(self, changes):
        """One statement a user, which changes the row only if it still is
        what it was read as: the database decides, so a copy of the site
        that changed the same user in between is not written over. (Some
        databases compare text without regard to case: there, a name that
        changed in nothing but its capitals at that very moment would be
        put back as it was. The seal, once there is one, differs every time.)"""
        if not changes or not self.ready() or not self.seals_kept():
            return 0
        fields = SEALED_FIELDS + ("sealed",)
        statement = ("UPDATE {users} SET " + ", ".join("%s = %%s" % f for f in fields)
                     + " WHERE id = %s AND " + " AND ".join("%s = %%s" % f for f in fields))

        def values(user):
            return tuple(str(user.get(f) or "")[:self.WIDEST.get(f, 255)] for f in fields)

        def work(x):
            return sum(x(statement, values(after) + (str(before["id"]),) + values(before)).rowcount
                       for before, after in changes)
        return self.db.run(work)

    def remove(self, user_ids=(), browsers=()):
        if not (user_ids or browsers) or not self.ready():
            return

        def work(x):
            for user_id in user_ids:
                x("DELETE FROM {sessions} WHERE user_id = %s", (user_id,))
                x("DELETE FROM {users} WHERE id = %s", (user_id,))
            for browser in browsers:
                x("DELETE FROM {sessions} WHERE browser = %s", (browser,))
        self.db.run(work)


def make_users(kind, data_dir, env, jobs=None):
    """Return the accounts backend. Called by storage.make_users.

    `jobs` is the job storage built by make(); its connections are shared
    rather than opening a second pool.
    """
    db = getattr(getattr(jobs, "backend", jobs), "db", None)
    if db is None:
        db = open_database(kind, data_dir, env)
        if db.dialect.creates_tables_itself:
            db.create_tables()
        else:
            db.missing_tables(optional=True)
    return SqlUserStorage(db)


# ---- the cache, kept in the database -----------------------------------------------

class DatabaseCache(object):
    """The cache API of cache.py (get, set, add, incr, delete), kept in a
    table of the site's database.

    For hosts where the processes serving the site share neither memory nor
    a disk, so that a vote still counts once, a limit is one limit, and a
    sign-in code asked for through one process is known to the one the
    message is delivered to. Each call is a trip to the database, which is
    why this is not the default anywhere else.

    A row holds either a value (v, as JSON) or a counter (n), and when it
    runs out (e, unix seconds; NULL for never). Its key (k) is a hash of the
    key the site uses: databases differ over whether "a" and "A", or "a" and
    "a ", are the same text, and a hash is the same length whatever the key.
    """

    shared = True
    PURGE_EVERY = 200   # calls between clearing out what has run out

    def __init__(self, db):
        self.db = db
        self.calls = 0

    @staticmethod
    def _key(key):
        return hashlib.sha256(str(key).encode("utf-8")).hexdigest()

    @staticmethod
    def _row(k, value, now, ttl):
        """A whole number is kept as a counter, so that it can be counted on
        from; anything else as JSON."""
        counts = isinstance(value, int) and not isinstance(value, bool)
        return (k, None if counts else json.dumps(value), value if counts else 0, None if ttl is None else now + ttl)

    def _tidy(self, now):
        self.calls += 1
        if self.calls % self.PURGE_EVERY == 0:
            try:
                self.db.write("DELETE FROM {cache} WHERE e IS NOT NULL AND e <= %s", (now,))
            except StorageError:
                pass

    def get(self, key):
        now = time.time()
        rows = self.db.read("SELECT v, n FROM {cache} WHERE k = %s AND (e IS NULL OR e > %s)", (self._key(key), now))
        if not rows:
            return None
        value, count = rows[0]
        return json.loads(value) if value is not None else int(count)

    # Writing. Every statement here stands on its own: none is wrapped in a
    # transaction, which on a database across a network is two more trips
    # (BEGIN and COMMIT) for each write, and a view or a like makes several
    # writes. What makes that safe is that the key is the table's primary
    # key: of several copies of the site inserting the same key at once the
    # database lets one through and refuses the rest (Refused), and each
    # statement below is right whichever way that goes. The statements are
    # the plain ones this table has always been sent (UPDATE, INSERT,
    # DELETE), so nothing here depends on one database's own way of saying
    # "insert or update".

    def set(self, key, value, ttl=None):
        """One statement where the key is there already, two where it is not."""
        now, k = time.time(), self._key(key)
        _, v, n, e = self._row(k, value, now, ttl)
        for _ in range(2):
            if self.db.write("UPDATE {cache} SET v = %s, n = %s, e = %s WHERE k = %s", (v, n, e, k)):
                break   # it was there, and now says this
            try:
                self.db.write("INSERT INTO {cache} (k, v, n, e) VALUES (%s, %s, %s, %s)", (k, v, n, e))
                break   # it was not there, and now is
            except Refused:
                # It is there after all: another copy made it just now, or it
                # already said exactly this (some databases count a row as
                # changed only if it differs). Once more settles either.
                continue
        self._tidy(now)

    def add(self, key, value, ttl=None):
        """Store only if the key is not there. The key is the table's primary
        key, so of several callers at once the database lets one through.
        One statement where the key is free."""
        now, k = time.time(), self._key(key)
        for attempt in (1, 2):
            try:
                self.db.write("INSERT INTO {cache} (k, v, n, e) VALUES (%s, %s, %s, %s)", self._row(k, value, now, ttl))
            except Refused:
                # Something is there. Only what has run out may be cleared
                # away, and then the key is free for whoever inserts first.
                if attempt == 2 or not self.db.write(
                        "DELETE FROM {cache} WHERE k = %s AND e IS NOT NULL AND e <= %s", (k, now)):
                    return False
                continue
            self._tidy(now)
            return True
        return False

    def incr(self, key, amount=1, ttl=None):
        """Two statements: the count is added to and read, or, for a count
        that is not there yet, looked for and made."""
        now, k = time.time(), self._key(key)
        self._tidy(now)
        for _ in range(3):
            if self.db.write("UPDATE {cache} SET n = n + %s WHERE k = %s AND (e IS NULL OR e > %s)", (amount, k, now)):
                break
            try:
                self.db.write("INSERT INTO {cache} (k, v, n, e) VALUES (%s, NULL, %s, %s)",
                              (k, amount, None if ttl is None else now + ttl))
                return amount
            except Refused:
                # In the way is a count that has run out, which goes, or one
                # another copy made in between, which the next turn adds to.
                self.db.write("DELETE FROM {cache} WHERE k = %s AND e IS NOT NULL AND e <= %s", (k, now))
        rows = self.db.read("SELECT n FROM {cache} WHERE k = %s", (k,))
        return int(rows[0][0]) if rows else amount

    def delete(self, key):
        self.db.write("DELETE FROM {cache} WHERE k = %s", (self._key(key),))

    def close(self):
        self.db.close()


def make_cache(data_dir, env):
    """Return the database cache. Called by cache.make_cache for HANDYMAN_CACHE=database."""
    kind = env.get("HANDYMAN_STORAGE", "file")
    if kind not in ("mysql", "sqlite"):
        raise SystemExit("HANDYMAN_CACHE=database keeps the cache in the site's database, "
                         "so it needs HANDYMAN_STORAGE=mysql or sqlite (it is %r)." % kind)
    db = open_database(kind, data_dir, env)
    if db.dialect.creates_tables_itself:
        db.create_tables()
    else:
        db.missing_tables(optional=True)
    if not db.has_table("cache"):
        raise StorageError("The %s database at %s has no table %s. Create it once with: python3 storage_sql.py create-tables"
                           % (kind, db.dialect.where, db.tables["cache"]))
    return DatabaseCache(db)


# ---- photos and audio ------------------------------------------------------------

class _SqlReader(object):
    """Reads an attachment back as its original bytes, whatever form it is stored in.

    It usually arrives whole, with the answer to "is there such an
    attachment", and is served from memory after that. Only so many may be
    held at once (`room`); close() gives the place back.
    """

    def __init__(self, db, name, size, packed, stored, room):
        self.db = db
        self.name = name
        self.size = size        # of the original, which is what a visitor gets
        self.packed = packed
        self.held = packed or size <= WHOLE_BLOB   # in memory once read; otherwise read piece by piece
        self.stored = stored    # the bytes as the database holds them, or None if not fetched yet
        self.whole = None       # the original bytes, once asked for
        self.room = room

    def _piece(self, offset, length):
        rows = self.db.read("SELECT SUBSTR(data, %s, %s) FROM {media} WHERE file_name = %s",
                            (int(offset) + 1, int(length), self.name))
        return bytes(rows[0][0]) if rows and rows[0][0] is not None else b""

    def read(self, offset, length):
        if self.whole is None:
            if not self.held:
                return self._piece(offset, length)   # too big to hold: straight from the database, as asked for
            stored = self.stored
            if stored is None:
                # It did not fit in one statement. Fetch it all in as few as
                # the database allows (a compressed blob cannot be read from
                # the middle anyway), then serve from that.
                pieces, position = [], 0
                while True:
                    piece = self._piece(position, self.db.blob_piece or READ_PIECE)
                    if not piece:
                        break
                    pieces.append(piece)
                    position += len(piece)
                stored = b"".join(pieces)
            self.stored = None
            if not self.packed:
                self.whole = bytes(stored)
            else:
                try:
                    self.whole = zlib.decompress(stored)
                except zlib.error as exc:
                    raise StorageError("Attachment %s is damaged: %s" % (self.name, exc))
        return self.whole[offset:offset + length]

    def close(self):
        self.stored = self.whole = None
        room, self.room = self.room, None
        if room is not None:
            room.release()

    __del__ = close   # should a caller forget


class SqlMediaStorage(MediaStorage):
    """Photos and audio as rows in the media table, bytes included.

    A row with no job_id is an upload not yet attached to a job. What is
    asked here about attachments (which, how big, how many bytes in all) is
    answered from the listing index, so the rows, heavy with their bytes,
    are read only to serve an attachment.
    """

    def __init__(self, db):
        self.db = db
        self.buffering = threading.BoundedSemaphore(MAX_BUFFERED_UPLOADS)
        self.fetching = threading.BoundedSemaphore(MAX_FETCHES)

    def put(self, name, chunks, created=None):
        return self._store(name, chunks, created, True)

    def put_new(self, name, chunks, created=None):
        return self._store(name, chunks, created, False)

    def _store(self, name, chunks, created, replace):
        # Take the whole upload into memory first (the board caps its size), so
        # a slow sender never holds a database connection open. Only a few
        # uploads may be in memory at once.
        if not self.buffering.acquire(timeout=60):
            raise StorageError("Too many uploads at once. Please try again.")
        try:
            original = b"".join(chunks)
            size = len(original)
            squeezed = zlib.compress(original, COMPRESS_LEVEL)
            packed = 1 if len(squeezed) <= size * (1 - COMPRESS_MUST_SAVE) else 0
            data = squeezed if packed else original
            del original, squeezed
            stamp = int(created or time.time())
            step = max(1, min(self.db.blob_piece or len(data), len(data)))
            insert = ("INSERT INTO {media} (file_name, job_id, sort_order, kind, size, packed, created, data)"
                      " VALUES (%s, NULL, 0, '', %s, %s, %s, %s)", (name, size, packed, stamp, data[:step]))
            if not replace and step >= len(data):
                self.db.write(*insert)   # the usual upload: one statement, nothing around it
                return name

            def work(x):
                if replace:   # an unattached one of the same name, left by a copy that did not finish
                    x("DELETE FROM {media} WHERE file_name = %s AND job_id IS NULL", (name,))
                x(*insert)
                for start in range(step, len(data), step):
                    x("UPDATE {media} SET " + self.db.dialect.append_blob + " WHERE file_name = %s",
                      (data[start:start + step], name))
            self.db.run(work)
            return name
        finally:
            self.buffering.release()

    def reader(self, name):
        # One statement answers whether it is there and, unless it is too big
        # to hold, brings the bytes as well.
        whole = min(self.db.blob_piece or WHOLE_BLOB, WHOLE_BLOB)
        if not self.fetching.acquire(timeout=60):
            raise StorageError("Too many attachments are being fetched at once. Please try again.")
        try:
            rows = self.db.read("SELECT size, packed, CASE WHEN size <= %s THEN data ELSE NULL END FROM {media} WHERE file_name = %s",
                                (whole, name))
            if rows:
                return _SqlReader(self.db, name, int(rows[0][0]), bool(rows[0][1]), rows[0][2], self.fetching)
        except Exception:
            self.fetching.release()
            raise
        self.fetching.release()
        return None

    def exists(self, name):
        return bool(self.db.read("SELECT 1 FROM {media_by_listing} WHERE file_name = %s LIMIT 1", (name,)))

    def delete(self, name):
        self.db.write("DELETE FROM {media} WHERE file_name = %s", (name,))

    def delete_many(self, names):
        for some in _pieces(names, IN_ONE_LIST):
            self.db.write("DELETE FROM {media} WHERE file_name IN (" + _marks(some) + ")", some)

    def entries(self):
        # Sizes are of the originals. The board budgets by these, so it never
        # stores more than its limit even if nothing compresses.
        return [(row[0], int(row[1]), int(row[2])) for row in self.db.read(
            "SELECT file_name, size, created FROM {media_by_listing}")]

    # In these tables "not attached to a job" is exactly "job_id IS NULL",
    # which is what the board's set of attached names describes, so the
    # database answers the next three alone and the set is not needed.

    def unattached(self, attached):
        return [(row[0], int(row[1]), int(row[2])) for row in self.db.read(
            "SELECT file_name, size, created FROM {media_by_listing} WHERE job_id IS NULL")]

    def attached_bytes(self, attached):
        return int(self.db.read("SELECT COALESCE(SUM(size), 0) FROM {media_by_listing} WHERE job_id IS NOT NULL")[0][0])

    def sweep(self, keep, older_than_seconds):
        cutoff = int(time.time() - older_than_seconds)
        self.db.write("DELETE FROM {media} WHERE job_id IS NULL AND created < %s", (cutoff,))

    def sizes(self, names):
        return dict((row[0], int(row[1])) for some in _pieces(names, IN_ONE_LIST) for row in self.db.read(
            "SELECT file_name, size FROM {media_by_listing} WHERE file_name IN (" + _marks(some) + ")", some))

    def stored_bytes(self):
        """What the blobs actually occupy in the database, after compression."""
        row = self.db.read("SELECT COALESCE(SUM(LENGTH(data)), 0), COALESCE(SUM(size), 0) FROM {media}")[0]
        return int(row[0]), int(row[1])


# ---- putting it together -------------------------------------------------------

def open_database(kind, data_dir, env):
    if kind == "mysql":
        dialect = MySQLDialect(env)
    elif kind == "sqlite":
        dialect = SQLiteDialect(env, data_dir)
    else:
        raise StorageError("storage_sql handles mysql and sqlite, not %r" % (kind,))
    return Database(dialect, table_names(env))


def make(kind, data_dir, env):
    """Return (jobs, media) for a SQL backend. Called by storage.make_storage."""
    db = open_database(kind, data_dir, env)
    try:
        if db.dialect.creates_tables_itself:
            db.create_tables()
        else:
            db.look()
        missing = db.lacking_tables()
        if not missing:
            for name in db.lacking_tables(optional=True):
                sys.stderr.write("the database has no %s table yet, so what needs it is switched off; "
                                 "create it with: python3 storage_sql.py create-tables\n" % name)
            for table, column in sorted(db.absent):
                sys.stderr.write("the %s table has no %r column yet, so what needs it is switched off; "
                                 "add it with: python3 storage_sql.py create-tables\n" % (db.tables[table], column))
            for table, name in db.missing_indexes():
                sys.stderr.write("the %s table has no %r index yet, so reading it is slower than it need be; "
                                 "add it with: python3 storage_sql.py create-tables\n"
                                 % (db.tables[table], index_name(db.tables, table, name)))
    except StorageError as exc:
        raise StorageError("Could not use the %s database at %s. %s" % (kind, db.dialect.where, exc))
    if missing:
        raise StorageError(
            "The %s database at %s has no table %s. Create the tables once with: python3 storage_sql.py create-tables"
            % (kind, db.dialect.where, ", ".join(missing)))
    return SqlJobStorage(db), SqlMediaStorage(db)


def main(argv, env=None):
    """The standalone commands described at the top of this file."""
    env = os.environ if env is None else env
    command = argv[1] if len(argv) > 1 else ""
    kind = env.get("HANDYMAN_STORAGE", "mysql")
    if kind not in ("mysql", "sqlite"):
        kind = "mysql"
    data_dir = os.path.abspath(env.get("HANDYMAN_DATA") or default_data_dir())
    try:
        tables = table_names(env)
        if command == "schema":
            kind_of = MySQLDialect if kind == "mysql" else SQLiteDialect
            dialect = kind_of.__new__(kind_of)  # only its fixed traits are needed to print
            print(";\n\n".join(schema(dialect, tables)) + ";")
            return 0
        if command in ("create-tables", "check"):
            db = open_database(kind, data_dir, env)
            if command == "create-tables":
                db.dialect.be_patient(6 * 3600)   # an index over many attachments takes a while to build
                before = db.missing_tables(optional=True)
                added = db.create_tables()
                for name in sorted(tables.values()):
                    print("%-28s %s" % (name, "created" if name in before else "already there, left as it is"))
                for table, column in added:
                    if tables[table] not in before:
                        print("%-28s column %r added" % (tables[table], column))
                for table, name in db.added_indexes:
                    print("%-28s index %r added" % (tables[table], index_name(tables, table, name)))
                for table, name, why in db.refused_indexes:
                    print("%-28s index %r NOT added. %s" % (tables[table], index_name(tables, table, name), why))
            anything = db.missing_tables(optional=True)
            missing = db.lacking_tables()   # those the site cannot run without
            if not missing:
                for table, column in sorted(db.absent):
                    print("%-28s column %r MISSING (run create-tables)" % (tables[table], column))
                for table, name in db.missing_indexes():
                    print("%-28s index %r MISSING (the site runs without it, more slowly; run create-tables)"
                          % (tables[table], index_name(tables, table, name)))
            for name in sorted(tables.values()):
                if command == "check":
                    print("%-28s %s" % (name, "present" if name not in anything else "MISSING" if name in missing
                                        else "MISSING (the site runs without it; run create-tables)"))
            print("%s database at %s: %s" % (kind, db.dialect.where, "tables missing" if missing
                                              else "all tables present" if not anything else "the tables the site needs are present"))
            db.close()
            return 1 if missing else 0
    except StorageError as exc:
        sys.stderr.write("%s\n" % exc)
        return 1
    sys.stderr.write("usage: python3 storage_sql.py create-tables | schema | check\n")
    return 2


def run():
    """The same commands under the name they have once the package is installed: handyman-kochi-tables."""
    sys.exit(main(sys.argv))


if __name__ == "__main__":
    run()
