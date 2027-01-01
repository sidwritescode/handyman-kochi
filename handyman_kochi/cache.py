"""The cache API: what the copies of the site share.

One process can remember things in its own memory. Several processes serving
the same board (several workers, gunicorn, more than one machine, the copies
a host such as Vercel starts and stops) cannot:
each would have its own idea of who has voted, how many posts a visitor made
this hour, and whether anything changed. Everything of that kind goes through
the small interface below instead, so it can live wherever all of them can
reach it.

  memory    in this process only. Right for a single worker. The default.
  sqlite    one local file, shared by every worker process on this machine.
            Standard library only.
  database  a table in the site's own database, for copies that share
            neither memory nor a disk. What the live site, on Vercel, uses.
            It is DatabaseCache in storage_sql.py.

A network cache service (Redis, Memcached) for workers on several machines
is one more class with the same five methods, added to make_cache().

Chosen with HANDYMAN_CACHE; HANDYMAN_CACHE_FILE names the sqlite file
(default <data dir>/cache.sqlite3).

Values must be things JSON can hold. A cache may forget anything at any time
(that is what makes it a cache), so nothing here is the only copy of data
that matters: the database or the files are.
"""

import json
import os
import threading
import time


class Cache(object):
    """Five calls. `ttl` is in seconds; without it an entry stays until deleted."""

    def get(self, key):
        """Return the value stored under key, or None."""
        raise NotImplementedError

    def set(self, key, value, ttl=None):
        raise NotImplementedError

    def add(self, key, value, ttl=None):
        """Store value only if key is not there yet. Return True if it was
        stored. Atomic: of several callers at once, exactly one gets True."""
        raise NotImplementedError

    def incr(self, key, amount=1, ttl=None):
        """Add amount to a counter, creating it at 0 first, and return the new
        total. Atomic. `ttl` counts from the moment the counter is created
        and is not extended by later calls."""
        raise NotImplementedError

    def delete(self, key):
        raise NotImplementedError

    def close(self):
        pass

    shared = False   # True when other processes see the same entries


class MemoryCache(Cache):
    """In this process only."""

    shared = False

    def __init__(self):
        self.lock = threading.Lock()
        self.entries = {}   # key -> (value, expires or None)
        self.last_purge = 0.0

    def _live(self, key, now):
        entry = self.entries.get(key)
        if entry is None:
            return None
        if entry[1] is not None and entry[1] <= now:
            del self.entries[key]
            return None
        return entry

    def _purge(self, now):
        if len(self.entries) > 5000 and now - self.last_purge > 60:
            self.last_purge = now
            for key in [k for k, (_, expires) in self.entries.items() if expires is not None and expires <= now]:
                del self.entries[key]

    def get(self, key):
        with self.lock:
            entry = self._live(key, time.time())
            return None if entry is None else entry[0]

    def set(self, key, value, ttl=None):
        now = time.time()
        with self.lock:
            self.entries[key] = (value, None if ttl is None else now + ttl)
            self._purge(now)

    def add(self, key, value, ttl=None):
        now = time.time()
        with self.lock:
            if self._live(key, now) is not None:
                return False
            self.entries[key] = (value, None if ttl is None else now + ttl)
            self._purge(now)
            return True

    def incr(self, key, amount=1, ttl=None):
        now = time.time()
        with self.lock:
            entry = self._live(key, now)
            if entry is None:
                entry = (0, None if ttl is None else now + ttl)
            total = int(entry[0]) + amount
            self.entries[key] = (total, entry[1])
            self._purge(now)
            return total

    def delete(self, key):
        with self.lock:
            self.entries.pop(key, None)


class SqliteCache(Cache):
    """One local file, shared by every worker process on this machine.

    Each change is one short transaction that takes the file's one writing
    place at its start, so the atomic promises of add() and incr() hold
    across processes. A get() only reads, and in WAL mode a reader neither
    waits for a writer nor holds one up: the question every worker asks
    every second ("has anything changed?") stays out of the writers' queue.
    Losing the file loses nothing that matters.
    """

    shared = True
    CLEAN_EVERY = 500   # changes between clear-outs of expired entries

    def __init__(self, path):
        import sqlite3
        self.path = path
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        self.lock = threading.Lock()
        self.calls = 0
        self.db = sqlite3.connect(path, timeout=15, isolation_level=None, check_same_thread=False)
        # Workers start at the same moment, and each sets up the same file.
        # Switching it to WAL needs the file to itself and, unlike all that
        # comes after, does not wait its turn but fails. So wait here, each
        # process a little differently, until the others are through.
        give_up = time.time() + 15
        while True:
            try:
                self.db.execute("PRAGMA journal_mode=WAL")
                self.db.execute("PRAGMA synchronous=OFF")   # a cache need not survive a power cut
                self.db.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, v TEXT NOT NULL, e REAL)")
                # Expired entries are found through this index, not by reading
                # every entry while the other workers wait to write.
                self.db.execute("CREATE INDEX IF NOT EXISTS cache_expiry ON cache (e)")
                break
            except sqlite3.OperationalError:
                if time.time() >= give_up:
                    raise
                time.sleep(0.01 + (os.getpid() % 10) * 0.003)

    def _transaction(self, work):
        with self.lock:
            cursor = self.db.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            try:
                now = time.time()
                self.calls += 1
                if self.calls % self.CLEAN_EVERY == 0:
                    cursor.execute("DELETE FROM cache WHERE e IS NOT NULL AND e <= ?", (now,))
                result = work(cursor, now)
                cursor.execute("COMMIT")
                return result
            except Exception:
                cursor.execute("ROLLBACK")
                raise
            finally:
                cursor.close()

    @staticmethod
    def _live(cursor, key, now):
        row = cursor.execute("SELECT v, e FROM cache WHERE k = ?", (key,)).fetchone()
        if row is None or (row[1] is not None and row[1] <= now):
            return None
        return row

    def get(self, key):
        with self.lock:
            rows = self.db.execute("SELECT v, e FROM cache WHERE k = ?", (key,)).fetchall()
        if not rows or (rows[0][1] is not None and rows[0][1] <= time.time()):
            return None
        return json.loads(rows[0][0])

    def set(self, key, value, ttl=None):
        self._transaction(lambda cursor, now: cursor.execute(
            "INSERT OR REPLACE INTO cache (k, v, e) VALUES (?, ?, ?)",
            (key, json.dumps(value), None if ttl is None else now + ttl)) and None)

    def add(self, key, value, ttl=None):
        def work(cursor, now):
            if self._live(cursor, key, now) is not None:
                return False
            cursor.execute("INSERT OR REPLACE INTO cache (k, v, e) VALUES (?, ?, ?)",
                           (key, json.dumps(value), None if ttl is None else now + ttl))
            return True
        return self._transaction(work)

    def incr(self, key, amount=1, ttl=None):
        def work(cursor, now):
            row = self._live(cursor, key, now)
            total = (int(json.loads(row[0])) if row is not None else 0) + amount
            expires = row[1] if row is not None else (None if ttl is None else now + ttl)
            cursor.execute("INSERT OR REPLACE INTO cache (k, v, e) VALUES (?, ?, ?)", (key, json.dumps(total), expires))
            return total
        return self._transaction(work)

    def delete(self, key):
        self._transaction(lambda cursor, now: cursor.execute("DELETE FROM cache WHERE k = ?", (key,)) and None)

    def close(self):
        with self.lock:
            self.db.close()


def make_cache(kind, data_dir, env=None):
    """Pick the cache. Add a network cache service here."""
    env = os.environ if env is None else env
    if kind == "memory":
        return MemoryCache()
    if kind == "sqlite":
        return SqliteCache(env.get("HANDYMAN_CACHE_FILE") or os.path.join(data_dir, "cache.sqlite3"))
    if kind == "database":
        # In the site's own database, for hosts where processes share neither
        # memory nor a disk. Only here, so the default needs no database driver.
        from . import storage_sql
        return storage_sql.make_cache(data_dir, env)
    raise SystemExit("Unknown HANDYMAN_CACHE %r. Available: memory, sqlite, database" % kind)
