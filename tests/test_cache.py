"""cache.py: what worker processes share. The in-memory cache and the shared
SQLite one must give the same answers; the shared one must also keep its
promises (one winner for add, no lost update for incr) across processes."""

import gc
import os
import sqlite3
import subprocess
import sys
import threading
import unittest
import warnings
from unittest import mock

import helpers
from helpers import ROOT, TempDirCase, until

from handyman_kochi import cache as cache_module
from handyman_kochi.cache import Cache, MemoryCache, SqliteCache, make_cache
from handyman_kochi import storage_sql
from handyman_kochi.storage import StorageError


class Behaviour(object):
    """Written once, run on both caches. `self.cache` is the one under test;
    `self.clock` is its idea of the time."""

    def setUp(self):
        TempDirCase.setUp(self)
        self.clock = helpers.Clock()
        patch = mock.patch.object(cache_module, "time", self.clock)
        patch.start()
        self.addCleanup(patch.stop)
        self.cache = self.make()
        self.addCleanup(self.cache.close)

    def test_nothing_there(self):
        self.assertIsNone(self.cache.get("missing"))
        self.assertIsNone(self.cache.delete("missing"))

    def test_set_and_get(self):
        for value in ({"x": [1, "two", None, True], "nested": {"deep": 1.5}}, [1, 2, 3], "text \u0d15\u0d4a\u0d1a\u0d4d\u0d1a\u0d3f", 42, 0,
                      3.25, True, False, "", []):
            self.cache.set("key", value)
            self.assertEqual(self.cache.get("key"), value)
            self.assertEqual(type(self.cache.get("key")), type(value))
        self.cache.set("other", 1)
        self.cache.set("key", "replaced")
        self.assertEqual((self.cache.get("key"), self.cache.get("other")), ("replaced", 1))

    def test_keys_are_just_text(self):
        keys = ["a", "a:b", "A", "vote:203.0.113.7:1700000000000-0a1b2c3d", "\u0d15\u0d4a\u0d1a\u0d4d\u0d1a\u0d3f", "' OR '1'='1", "k" * 500, " "]
        for number, key in enumerate(keys):
            self.cache.set(key, number)
        self.assertEqual([self.cache.get(key) for key in keys], list(range(len(keys))))

    def test_delete(self):
        self.cache.set("key", 1)
        self.cache.delete("key")
        self.cache.delete("key")
        self.assertIsNone(self.cache.get("key"))

    def test_add_stores_only_what_is_not_there(self):
        self.assertIs(self.cache.add("lock", "first"), True)
        self.assertIs(self.cache.add("lock", "second"), False)
        self.assertEqual(self.cache.get("lock"), "first")
        self.cache.delete("lock")
        self.assertIs(self.cache.add("lock", "third"), True)
        self.cache.set("set", 1)
        self.assertIs(self.cache.add("set", 2), False)
        self.cache.incr("counted")
        self.assertIs(self.cache.add("counted", 2), False)

    def test_incr_counts_from_nothing(self):
        self.assertEqual([self.cache.incr("n"), self.cache.incr("n", 5), self.cache.incr("n"), self.cache.incr("n", -3)],
                         [1, 6, 7, 4])
        self.assertEqual(self.cache.get("n"), 4)
        self.assertEqual(self.cache.incr("other"), 1)
        self.cache.set("started", 40)
        self.assertEqual(self.cache.incr("started", 2), 42)
        self.cache.delete("n")
        self.assertEqual(self.cache.incr("n"), 1)

    def test_an_entry_with_a_ttl_is_gone_when_it_is_over(self):
        self.cache.set("short", "value", ttl=60)
        self.cache.set("long", "value", ttl=3600)
        self.cache.set("forever", "value")
        self.clock.advance(59)
        self.assertEqual(self.cache.get("short"), "value")
        self.clock.advance(1)
        self.assertEqual((self.cache.get("short"), self.cache.get("long"), self.cache.get("forever")), (None, "value", "value"))
        self.clock.advance(10 * 365 * 86400)
        self.assertEqual((self.cache.get("long"), self.cache.get("forever")), (None, "value"))

    def test_setting_again_sets_the_ttl_again(self):
        self.cache.set("key", 1, ttl=60)
        self.clock.advance(50)
        self.cache.set("key", 2, ttl=60)
        self.clock.advance(50)
        self.assertEqual(self.cache.get("key"), 2)
        self.cache.set("key", 3)                # and without one it stays
        self.clock.advance(1000)
        self.assertEqual(self.cache.get("key"), 3)

    def test_add_succeeds_again_once_the_entry_is_over(self):
        self.assertTrue(self.cache.add("importing", 1, ttl=900))
        self.clock.advance(899)
        self.assertFalse(self.cache.add("importing", 2, ttl=900))
        self.clock.advance(1)
        self.assertTrue(self.cache.add("importing", 3, ttl=900))
        self.assertEqual(self.cache.get("importing"), 3)

    def test_a_counter_s_ttl_runs_from_its_first_count_and_is_not_extended(self):
        self.assertEqual(self.cache.incr("window", 1, ttl=60), 1)
        self.clock.advance(40)
        self.assertEqual(self.cache.incr("window", 1, ttl=60), 2)       # this does not push the end back
        self.clock.advance(19)
        self.assertEqual(self.cache.incr("window", 1, ttl=500), 3)      # nor does a longer one
        self.clock.advance(1)
        self.assertIsNone(self.cache.get("window"))
        self.assertEqual(self.cache.incr("window", 1, ttl=60), 1)       # a new window starts
        self.clock.advance(59)
        self.assertEqual(self.cache.get("window"), 1)

    def test_a_counter_without_a_ttl_stays(self):
        self.cache.incr("version")
        self.clock.advance(10 * 365 * 86400)
        self.assertEqual(self.cache.incr("version"), 2)

    def test_what_is_over_is_cleared_away_in_time(self):
        for number in range(6000):
            self.cache.set("short%d" % number, number, ttl=30)
        self.cache.set("kept", 1)
        self.clock.advance(120)
        for number in range(600):               # ordinary use afterwards
            self.cache.incr("busy")
        self.assertLess(self.held(), 10)
        self.assertEqual((self.cache.get("kept"), self.cache.get("short5")), (1, None))

    def test_many_threads_lose_no_count_and_one_wins(self):
        winners = []

        def work():
            winners.append(self.cache.add("only-one", threading.current_thread().name, ttl=60))
            for _ in range(200):
                self.cache.incr("counter")
        threads = [threading.Thread(target=work) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual((self.cache.get("counter"), winners.count(True)), (1600, 1))


class InMemory(Behaviour, TempDirCase):
    def make(self):
        return MemoryCache()

    def held(self):
        return len(self.cache.entries)

    def test_it_is_this_process_s_own(self):
        self.assertFalse(self.cache.shared)
        self.cache.set("key", 1)
        self.assertIsNone(MemoryCache().get("key"))


class SharedFile(Behaviour, TempDirCase):
    def make(self):
        return SqliteCache(self.path("cache", "cache.sqlite3"))

    def held(self):
        connection = sqlite3.connect(self.path("cache", "cache.sqlite3"))
        try:
            return connection.execute("SELECT COUNT(*) FROM cache").fetchone()[0]
        finally:
            connection.close()

    def test_everyone_who_opens_the_file_sees_the_same(self):
        self.assertTrue(self.cache.shared)
        other = SqliteCache(self.path("cache", "cache.sqlite3"))
        self.addCleanup(other.close)
        self.cache.set("key", {"from": "one"})
        self.assertEqual(other.get("key"), {"from": "one"})
        self.assertEqual((self.cache.incr("n"), other.incr("n"), self.cache.incr("n")), (1, 2, 3))
        self.assertEqual((self.cache.add("lock", 1), other.add("lock", 2), other.get("lock")), (True, False, 1))
        other.delete("key")
        self.assertIsNone(self.cache.get("key"))

    def test_a_failed_call_leaves_it_usable(self):
        self.cache.set("key", 1)
        with self.assertRaises(TypeError):
            self.cache.set("key", object())         # not something JSON can hold
        self.assertEqual((self.cache.get("key"), self.cache.incr("n")), (1, 1))

    def test_losing_the_file_loses_only_what_a_cache_may_forget(self):
        self.cache.set("key", 1)
        self.cache.close()
        for name in os.listdir(self.path("cache")):
            os.remove(self.path("cache", name))
        again = SqliteCache(self.path("cache", "cache.sqlite3"))
        self.addCleanup(again.close)
        self.assertIsNone(again.get("key"))
        self.assertEqual(again.incr("n"), 1)


class BothGiveTheSameAnswers(TempDirCase):
    def play(self, cache, clock):
        heard = [cache.get("missing")]
        cache.set("a", {"x": [1, "two"]})
        heard.append(cache.get("a"))
        heard.append((cache.add("lock", 1), cache.add("lock", 2), cache.get("lock")))
        heard.append([cache.incr("n"), cache.incr("n", 5), cache.incr("n")])
        cache.set("short", "v", ttl=20)
        cache.incr("window", 1, ttl=20)
        cache.incr("window", 1, ttl=5000)
        heard.append((cache.get("short"), cache.get("window")))
        clock.advance(30)
        heard.append((cache.get("short"), cache.get("window"), cache.add("short", "again", ttl=5), cache.incr("window", 1, ttl=5)))
        cache.delete("a")
        heard.append((cache.get("a"), cache.get("short"), cache.get("n")))
        return heard

    def test_one_script_two_caches(self):
        clock = helpers.Clock()
        with mock.patch.object(cache_module, "time", clock):
            shared = SqliteCache(self.path("cache.sqlite3"))
            self.addCleanup(shared.close)
            in_memory, in_file = self.play(MemoryCache(), clock), self.play(shared, clock)
        self.assertEqual(in_memory, in_file)
        self.assertEqual(in_memory, [None, {"x": [1, "two"]}, (True, False, 1), [1, 6, 7], ("v", 2), (None, None, True, 1),
                                     (None, "again", 7)])


WORKER = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
from handyman_kochi.cache import SqliteCache
path, go, counts, open_first = sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5] == "open-first"
cache = SqliteCache(path) if open_first else None
open(go + ".ready.%d" % os.getpid(), "w").close()
while not os.path.exists(go):       # all go at the same moment
    pass
cache = cache or SqliteCache(path)
won = cache.add("only-one", os.getpid(), ttl=600)
for _ in range(counts):
    cache.incr("counter")
cache.close()
sys.stdout.write("won" if won else "lost")
"""


class ProcessesCase(TempDirCase):
    PROCESSES = 4

    def together(self, path, counts, opening):
        """Run the worker above in several processes at the same moment.
        Returns what each said, and their process ids."""
        go = self.path("go-%d" % len(os.listdir(self.tmp)))
        workers = [subprocess.Popen([sys.executable, "-B", "-c", WORKER, ROOT, path, go, str(counts), opening],
                                    env=helpers.clean_environment(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE) for _ in range(self.PROCESSES)]
        try:
            until(lambda: len([name for name in os.listdir(self.tmp) if name.startswith(os.path.basename(go) + ".ready.")])
                  == self.PROCESSES or any(worker.poll() is not None for worker in workers), seconds=60,
                  what="the processes being ready")
            open(go, "w").close()
            results = [worker.communicate(timeout=120) for worker in workers]
        finally:
            for worker in workers:
                if worker.poll() is None:
                    worker.kill()
                    worker.communicate()
        self.assertEqual([worker.returncode for worker in workers], [0] * self.PROCESSES, results)
        return [output.decode() for output, _ in results], [worker.pid for worker in workers]


class AcrossProcesses(ProcessesCase):
    COUNTS = 300

    def test_one_winner_and_no_lost_count(self):
        path = self.path("cache.sqlite3")
        SqliteCache(path).close()       # the file is there already: see OpeningTheSharedFile for a new one
        said, pids = self.together(path, self.COUNTS, "open-first")
        self.assertEqual(sorted(said), ["lost"] * (self.PROCESSES - 1) + ["won"])
        cache = SqliteCache(path)
        self.addCleanup(cache.close)
        self.assertEqual(cache.get("counter"), self.PROCESSES * self.COUNTS)
        self.assertIn(cache.get("only-one"), pids)

    def test_processes_can_open_an_existing_cache_file_at_the_same_moment(self):
        for round_number in range(4):
            path = self.path("existing-%d" % round_number, "cache.sqlite3")
            SqliteCache(path).close()
            said, _ = self.together(path, 5, "open-at-go")
            self.assertEqual(sorted(said), ["lost"] * (self.PROCESSES - 1) + ["won"])


class OpeningTheSharedFile(TempDirCase):
    """Workers open the cache file as they start, often at the same moment."""

    def another_process_writing(self, path, seconds):
        """A connection that holds the file for writing, as another worker
        does for a moment while it sets the file up, and lets go after
        `seconds`. Returns what to call when done."""
        other = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        other.execute("BEGIN IMMEDIATE")
        release = threading.Timer(seconds, lambda: other.execute("COMMIT"))
        release.start()

        def done():
            release.join()
            other.close()
        return done

    def test_an_existing_file_is_opened_while_another_process_writes(self):
        path = self.path("cache.sqlite3")
        SqliteCache(path).close()
        done = self.another_process_writing(path, 0.3)
        try:
            cache = SqliteCache(path)
            self.addCleanup(cache.close)
            self.assertIsNone(cache.get("anything"))
            self.assertEqual(cache.incr("n"), 1)        # waits its turn (the 15 second timeout), then counts
        finally:
            done()

    def test_a_new_file_is_opened_while_another_process_is_setting_it_up(self):
        # Was a bug, fixed since (setting up the file is now retried). How it
        # used to fail: (cache.SqliteCache.__init__) the first thing a new connection
        # does is "PRAGMA journal_mode=WAL". On a file that is not in that
        # mode yet (a new one) the switch is a write, and if another process
        # holds the file at that moment SQLite answers "database is locked"
        # at once: the 15 second timeout is not applied to that step. So when
        # several workers start together on a data folder with no cache file
        # yet (the first start with HANDYMAN_WORKERS above 1, or after the
        # cache file was removed), some of them fail with
        # sqlite3.OperationalError. server.py then ends such a worker without
        # a word in the log (see test_http_workers.AWorkerThatCannotStart)
        # and starts another two seconds later, which works because the file
        # is in WAL mode by then.
        # Measured outside this suite, with three processes opening a new
        # file together: about one process in five failed, on Python 3.9
        # (SQLite 3.43) and on 3.14 (SQLite 3.53); the server restarted a
        # worker in roughly half of its first starts with three workers.
        # Input: SqliteCache(path) on a new file that another connection
        # holds for writing for the next 0.3 seconds.
        # Expected: it waits and opens the file. Actual: OperationalError
        # ("database is locked") at once.
        path = self.path("cache.sqlite3")
        done = self.another_process_writing(path, 0.3)
        failure = None
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)     # the connection the failed attempt leaves half made
            try:
                SqliteCache(path).close()
            except sqlite3.OperationalError as failed:
                failure = str(failed)
            finally:
                done()
            gc.collect()
        self.assertIsNone(failure)


class InTheDatabase(Behaviour, TempDirCase):
    """The cache kept in a table of the site's database, for hosts whose
    processes share neither memory nor a disk. Here on SQLite; the statements
    are the ones MySQL and TiDB are sent."""

    def setUp(self):
        patch = mock.patch.object(storage_sql, "time", None)      # its clock is this test's clock too
        patch.start()
        self.addCleanup(patch.stop)
        Behaviour.setUp(self)

    def make(self):
        storage_sql.time = self.clock
        env = {"HANDYMAN_STORAGE": "sqlite"}
        self.env = env
        return make_cache("database", self.path("data"), env)

    def held(self):
        connection = sqlite3.connect(self.path("data", "board.sqlite3"))
        try:
            return connection.execute("SELECT COUNT(*) FROM handyman_cache").fetchone()[0]
        finally:
            connection.close()

    def test_everyone_on_the_database_sees_the_same(self):
        self.assertTrue(self.cache.shared)
        other = make_cache("database", self.path("data"), self.env)
        self.addCleanup(other.close)
        self.cache.set("key", {"from": "one"})
        self.assertEqual(other.get("key"), {"from": "one"})
        self.assertFalse(other.add("key", 2))
        self.assertEqual((self.cache.incr("n"), other.incr("n"), self.cache.incr("n")), (1, 2, 3))
        other.delete("key")
        self.assertIsNone(self.cache.get("key"))

    def sent(self, work):
        """The statements the cache sends the database for `work`, by their
        first word. None may be wrapped in a transaction: across a network
        that is two more trips (BEGIN and COMMIT) for every write."""
        db, statements = self.cache.db, []
        use = db._use

        def watched(work, transaction):
            self.assertFalse(transaction, "a statement of the cache was wrapped in a transaction")

            def through(execute):
                def counted(sql, params=()):
                    statements.append(sql.split()[0])
                    return execute(sql, params)
                return work(counted)
            return use(through, transaction)
        with mock.patch.object(db, "_use", watched):
            work()
        return statements

    def test_a_write_is_one_or_two_statements_and_never_a_transaction(self):
        cache = self.cache
        # A value: two statements for a new key (is it there? no: make it), one for a key that is there.
        self.assertEqual(self.sent(lambda: cache.set("note", {"a": 1}, ttl=60)), ["UPDATE", "INSERT"])
        self.assertEqual(self.sent(lambda: cache.set("note", {"a": 2}, ttl=60)), ["UPDATE"])
        self.assertEqual(cache.get("note"), {"a": 2})
        # Store-if-absent: one statement when the key is free, two when it is taken.
        self.assertEqual(self.sent(lambda: self.assertTrue(cache.add("code", "browser", ttl=600))), ["INSERT"])
        self.assertEqual(self.sent(lambda: self.assertFalse(cache.add("code", "other", ttl=600))), ["INSERT", "DELETE"])
        self.assertEqual(cache.get("code"), "browser")
        # A counter: looked for and made, then added to and read.
        self.assertEqual(self.sent(lambda: self.assertEqual(cache.incr("count", ttl=3600), 1)), ["UPDATE", "INSERT"])
        self.assertEqual(self.sent(lambda: self.assertEqual(cache.incr("count", ttl=3600), 2)), ["UPDATE", "SELECT"])
        # Reading and deleting were always one.
        self.assertEqual(self.sent(lambda: cache.get("count")), ["SELECT"])
        self.assertEqual(self.sent(lambda: cache.delete("count")), ["DELETE"])

    def test_what_has_run_out_is_cleared_out_of_the_way_of_a_new_entry(self):
        cache = self.cache
        cache.add("code", "old", ttl=10)
        cache.incr("count", ttl=10)
        cache.set("note", "old", ttl=10)
        self.clock.advance(11)
        self.assertEqual(self.sent(lambda: self.assertTrue(cache.add("code", "new", ttl=10))), ["INSERT", "DELETE", "INSERT"])
        self.assertEqual(self.sent(lambda: self.assertEqual(cache.incr("count", 5, ttl=10), 5)),
                         ["UPDATE", "INSERT", "DELETE", "UPDATE", "INSERT"])
        cache.set("note", "new", ttl=10)
        self.assertEqual((cache.get("code"), cache.get("count"), cache.get("note")), ("new", 5, "new"))
        self.assertEqual(self.held(), 3)

    def test_setting_what_is_already_there_again_keeps_it(self):
        # Some databases count a row as changed only if it differs, so the
        # UPDATE of an entry that already says exactly this reports nothing;
        # the entry must still be there afterwards, and only once.
        cache = self.cache
        for _ in range(3):
            cache.set("same", {"a": 1})
            cache.set("number", 7)
        self.assertEqual((cache.get("same"), cache.get("number"), self.held()), ({"a": 1}, 7, 2))
        real = cache.db.write
        with mock.patch.object(cache.db, "write", lambda sql, params=(): 0 if sql.startswith("UPDATE") else real(sql, params)):
            cache.set("same", {"a": 1})   # as such a database would answer
        self.assertEqual((cache.get("same"), self.held()), ({"a": 1}, 2))

    def test_two_copies_writing_the_same_key_at_once_agree(self):
        one, other = self.cache, make_cache("database", self.path("data"), self.env)
        self.addCleanup(other.close)
        results, counts = [], []

        def race(cache):
            for number in range(40):
                results.append(cache.add("lock-%d" % number, id(cache), ttl=60))
                counts.append(cache.incr("count-%d" % (number % 4), ttl=60))
                cache.set("note", number, ttl=60)
        threads = [threading.Thread(target=race, args=(cache,)) for cache in (one, other)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count(True), 40)                       # each lock taken once, by one of the two
        self.assertEqual([one.get("count-%d" % n) for n in range(4)], [20] * 4)   # no count lost
        self.assertEqual(sorted(counts), sorted(list(range(1, 21)) * 4))          # and none given out twice
        self.assertEqual(one.get("note"), 39)

    def test_keys_are_stored_as_hashes_of_one_length(self):
        for key in ("a", "A", "a ", "k" * 500, u"\u0d15\u0d4a\u0d1a\u0d4d\u0d1a\u0d3f"):
            self.cache.set(key, key)
        connection = sqlite3.connect(self.path("data", "board.sqlite3"))
        try:
            stored = [row[0] for row in connection.execute("SELECT k FROM handyman_cache")]
        finally:
            connection.close()
        self.assertEqual((len(stored), set(len(k) for k in stored)), (5, set([64])))
        self.assertEqual([self.cache.get(key) for key in ("a", "A", "a ")], ["a", "A", "a "])

    def test_it_needs_a_database_and_its_table(self):
        with self.assertRaises(SystemExit) as stopped:
            make_cache("database", self.path("other"), {"HANDYMAN_STORAGE": "file"})
        self.assertIn("needs HANDYMAN_STORAGE=mysql or sqlite", str(stopped.exception))
        # Like MySQL, where the site may not create tables: say how to make the one that is missing.
        with mock.patch.object(storage_sql.SQLiteDialect, "creates_tables_itself", False):
            with self.assertRaises(StorageError) as refused:
                make_cache("database", self.path("elsewhere"), {"HANDYMAN_STORAGE": "sqlite"})
        self.assertIn("handyman_cache", str(refused.exception))
        self.assertIn("python3 storage_sql.py create-tables", str(refused.exception))


class ChoosingTheCache(TempDirCase):
    def test_memory_is_the_single_worker_s_cache(self):
        self.assertIsInstance(make_cache("memory", self.path("data"), {}), MemoryCache)
        self.assertFalse(os.path.exists(self.path("data")))

    def test_sqlite_is_one_file_in_the_data_folder_or_where_it_is_told(self):
        cache = make_cache("sqlite", self.path("data"), {})
        self.addCleanup(cache.close)
        self.assertIsInstance(cache, SqliteCache)
        self.assertEqual(cache.path, self.path("data", "cache.sqlite3"))
        self.assertTrue(os.path.isfile(cache.path))
        elsewhere = make_cache("sqlite", self.path("data"), {"HANDYMAN_CACHE_FILE": self.path("elsewhere", "c.db")})
        self.addCleanup(elsewhere.close)
        self.assertTrue(os.path.isfile(self.path("elsewhere", "c.db")))

    def test_anything_else_is_named(self):
        with self.assertRaises(SystemExit) as stopped:
            make_cache("redis", self.path("data"), {})
        self.assertEqual(str(stopped.exception), "Unknown HANDYMAN_CACHE 'redis'. Available: memory, sqlite, database")

    def test_the_interface(self):
        cache = Cache()
        for call in (lambda: cache.get("k"), lambda: cache.set("k", 1), lambda: cache.add("k", 1), lambda: cache.incr("k"),
                     lambda: cache.delete("k")):
            with self.assertRaises(NotImplementedError):
                call()
        self.assertIsNone(cache.close())
        self.assertFalse(Cache.shared)


if __name__ == "__main__":
    unittest.main()
