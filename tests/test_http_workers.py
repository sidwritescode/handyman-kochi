"""End to end with several worker processes behind one port
(HANDYMAN_WORKERS=3 on the database backend): a vote counts once, limits
are one limit, and what is done through one worker shows through the others.

Each new connection is taken by whichever worker gets to it first, and
/api/health says which one answered. `through(worker, ...)` keeps connecting
until it has the worker it wants, then sends its request on that connection.
"""

import os
import signal
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor

import helpers
from helpers import ANU, BEN, K, OwnSiteCase, SiteCase, a_post, photo, until

from handyman_kochi.cache import SqliteCache

WORKERS = 3


def make_the_cache_file(data_dir):
    """Have the shared cache file in place before several workers start.

    Workers that find no cache file yet can trip over each other making it
    (a known bug: test_cache.OpeningTheSharedFile); the one that fails is
    replaced two seconds later, so the site comes up all the same, only
    later. The tests here are about other things and should not wait for
    that, so most of them start where a site is after its first start: with
    the file there. test_starting_on_a_folder_of_job_files_copies_them_once
    starts on a folder without one.
    """
    SqliteCache(os.path.join(data_dir, "cache.sqlite3")).close()


def all_workers(site, without=None, tries=60):
    """The process ids of the workers answering a run of new connections,
    once all of them have shown up (and `without` has not); else None."""
    found = set(site.get("/api/health").json()["worker"] for _ in range(tries))
    return found if len(found) == WORKERS and without not in found else None


def through(site, worker, method, path, body=None, **kwargs):
    """One request, answered by this worker and no other."""
    for _ in range(600):
        connection = site.connect()
        try:
            if site.send(connection, "GET", "/api/health").json()["worker"] == worker:
                return site.send(connection, method, path, {} if body is None and method == "POST" else body, **kwargs)
        finally:
            connection.close()
    raise AssertionError("worker %d did not take a connection in 600 tries" % worker)


class SeveralWorkers(SiteCase):
    STORAGE = "sqlite"
    # Counters are written every half second here (two seconds by default),
    # and nothing is re-read on a timer: whatever one worker learns of
    # another's doings, it learns through the shared cache.
    ENV = {"HANDYMAN_WORKERS": str(WORKERS), "HANDYMAN_CACHE_FLUSH_SECONDS": "0.5", "HANDYMAN_CACHE_REFRESH_SECONDS": "3600"}

    @classmethod
    def prepare(cls, data_dir):
        make_the_cache_file(data_dir)

    @classmethod
    def setUpClass(cls):
        super(SeveralWorkers, cls).setUpClass()
        try:
            cls.workers = sorted(until(lambda: all_workers(cls.site), seconds=30, what="all three workers answering"))
        except BaseException:
            cls.tearDownClass()
            raise

    def through(self, worker, method, path, body=None, **kwargs):
        kwargs.setdefault("client", self.client)
        return through(self.site, worker, method, path, body, **kwargs)

    def everywhere(self, path, **kwargs):
        """The same GET through each worker."""
        return [self.through(worker, "GET", path, **kwargs) for worker in self.workers]

    def test_three_processes_answer_on_one_port(self):
        one, two, three = self.workers
        self.assertEqual(len(set(self.workers)), 3)
        self.assertNotIn(self.site.process.pid, self.workers)        # the process that was started only minds the workers
        for worker in self.workers:
            health = self.through(worker, "GET", "/api/health").json()
            self.assertEqual((sorted(health), health["worker"], health["ok"]), (["jobs", "ok", "worker"], worker, True))
            self.assertIn("(worker %d of 3)" % worker, self.site.log())
        self.assertEqual(self.site.log().count("Handyman Kochi listening on port %d" % self.site.port), 3)
        self.assertEqual(self.site.log().count("from 'sqlite' storage, 'sqlite' cache"), 3)

    def test_a_post_through_one_worker_is_on_the_board_through_the_others(self):
        one, two, three = self.workers
        reply = self.through(one, "POST", "/api/jobs", a_post("Posted through one worker"), visitor=ANU)
        self.assertEqual(reply.status, 201)
        job = reply.json()["job"]
        # asked for by its address, it is found at once: a worker that does not know a job asks for news before saying so
        for worker in (two, three):
            opened = self.through(worker, "GET", "/api/jobs/" + job["id"], visitor=ANU)
            self.assertEqual((opened.status, opened.json()), (200, {"job": dict(job, comments=[])}))
        # and it is in every worker's list
        for reply in self.everywhere("/api/jobs", visitor=ANU):
            self.assertIn(job, reply.json()["jobs"])
        until(lambda: len(set(reply.json()["jobs"] for reply in self.everywhere("/api/health"))) == 1,
              what="every worker counting the same number of jobs")

    def test_a_vote_counts_once_whichever_worker_takes_it(self):
        one, two, three = self.workers
        job = self.through(one, "POST", "/api/jobs", a_post(), visitor=ANU).json()["job"]
        like = "/api/jobs/%s/like" % job["id"]
        self.assertEqual([self.through(worker, "POST", like).json()["counted"] for worker in (two, three, one, two)],
                         [True, False, False, False])
        self.assertFalse(self.through(three, "POST", "/api/jobs/%s/dislike" % job["id"]).json()["counted"])
        until(lambda: [reply.json()["job"]["likes"] for reply in self.everywhere("/api/jobs/" + job["id"])] == [1, 1, 1],
              what="every worker showing the one like")
        self.assertEqual([reply.json()["job"]["dislikes"] for reply in self.everywhere("/api/jobs/" + job["id"])], [0, 0, 0])

    def test_many_votes_at_the_same_moment_from_one_visitor_count_once(self):
        job = self.through(self.workers[0], "POST", "/api/jobs", a_post(), visitor=ANU).json()["job"]
        like = "/api/jobs/%s/like" % job["id"]
        pool = ThreadPoolExecutor(24)
        try:
            counted = list(pool.map(lambda _: self.post(like, client="one-eager-visitor.test").json()["counted"], range(48)))
            others = list(pool.map(lambda number: self.post(like, client="visitor-%d.test" % number).json()["counted"], range(12)))
        finally:
            pool.shutdown()
        self.assertEqual((counted.count(True), others.count(True)), (1, 12))
        until(lambda: [reply.json()["job"]["likes"] for reply in self.everywhere("/api/jobs/" + job["id"])] == [13, 13, 13],
              what="every worker showing all 13 likes")

    def test_clicks_through_different_workers_add_up(self):
        job = self.through(self.workers[0], "POST", "/api/jobs", a_post(), visitor=ANU).json()["job"]
        for number, worker in enumerate(self.workers * 2):
            counted = self.through(worker, "POST", "/api/jobs/%s/view" % job["id"], client="viewer-%d.test" % number).json()["counted"]
            self.assertTrue(counted)
        until(lambda: [reply.json()["job"]["views"] for reply in self.everywhere("/api/jobs/" + job["id"])] == [6, 6, 6],
              what="every worker showing all six views")

    def test_comments_resolving_and_removal_through_one_show_through_the_others(self):
        one, two, three = self.workers
        job = self.through(one, "POST", "/api/jobs", a_post(), visitor=ANU).json()["job"]
        path = "/api/jobs/" + job["id"]
        self.assertEqual(len(self.through(two, "GET", path).json()["job"]["comments"]), 0)

        said = self.through(three, "POST", path + "/comments", {"text": "Through the third", "name": "Cat"}).json()["comment"]
        until(lambda: [reply.json()["job"]["comments"] for reply in self.everywhere(path)] == [[said]] * 3,
              what="every worker showing the comment")

        done = self.through(two, "POST", path + "/resolve", visitor=ANU).json()["job"]["resolved"]
        self.assertGreater(done, 0)
        until(lambda: [reply.json()["job"]["resolved"] for reply in self.everywhere(path)] == [done] * 3,
              what="every worker showing it resolved")
        self.assertEqual(self.through(one, "POST", path + "/reopen", visitor=ANU).json()["job"]["resolved"], 0)
        until(lambda: [reply.json()["job"]["resolved"] for reply in self.everywhere(path)] == [0, 0, 0],
              what="every worker showing it open again")

        self.assertEqual(self.through(two, "DELETE", path, visitor=BEN).status, 403)
        self.assertEqual(self.through(three, "DELETE", path, visitor=ANU).json(), {"ok": True})
        until(lambda: [reply.status for reply in self.everywhere(path)] == [404, 404, 404], what="every worker saying it is gone")
        for reply in self.everywhere("/api/jobs"):
            self.assertNotIn(job["id"], [listed["id"] for listed in reply.json()["jobs"]])

    def test_an_attachment_stored_through_one_is_served_by_all(self):
        one, two, three = self.workers
        picture = photo(40 * K)
        saved = self.through(one, "POST", "/api/uploads", picture).json()
        for reply in self.everywhere(saved["url"]):
            self.assertEqual((reply.status, reply.body), (200, picture))
        ranged = self.through(two, "GET", saved["url"], headers={"Range": "bytes=100-199"})
        self.assertEqual((ranged.status, ranged.body), (206, picture[100:200]))
        job = self.through(two, "POST", "/api/jobs", a_post(media=[saved["file"]]), visitor=ANU).json()["job"]
        refused = self.through(three, "POST", "/api/jobs", a_post("A thief", media=[saved["file"]]), visitor=BEN)
        self.assertEqual((refused.status, refused.json()["error"]), (400, "An attachment has expired. Please add it again."))
        self.assertEqual(self.through(three, "DELETE", "/api/jobs/" + job["id"], visitor=ANU).status, 200)
        self.assertEqual([reply.status for reply in self.everywhere(saved["url"])], [404, 404, 404])

    def test_the_hourly_limits_are_one_limit_not_one_per_worker(self):
        statuses = [self.through(self.workers[number % 3], "POST", "/api/jobs", a_post("Post %d" % number)).status
                    for number in range(33)]
        self.assertEqual(statuses, [201] * 30 + [429] * 3)

    def test_the_poster_is_known_to_every_worker(self):
        one, two, three = self.workers
        job = self.through(one, "POST", "/api/jobs", a_post(), visitor=ANU).json()["job"]
        self.assertEqual([self.through(worker, "GET", "/api/jobs/" + job["id"], visitor=ANU).json()["job"]["mine"]
                          for worker in (two, three)], [True, True])
        self.assertEqual(self.through(two, "DELETE", "/api/jobs/" + job["id"], visitor=BEN).status, 403)
        until(lambda: all(reply.json()["you"] for reply in self.everywhere("/api/people", visitor=ANU)),
              what="every worker listing the poster among the people")


class WorkersStoppingAndStarting(OwnSiteCase):
    def workers_of(self, site):
        return sorted(until(lambda: all_workers(site), seconds=30, what="all three workers answering"))

    def alive(self, pid):
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    def test_sigterm_stops_every_worker_and_each_writes_its_counters(self):
        make_the_cache_file(self.path("data"))
        site = self.site("sqlite", HANDYMAN_WORKERS=str(WORKERS), HANDYMAN_CACHE_FLUSH_SECONDS="3600")
        workers = self.workers_of(site)
        job = self.new_job(site)
        for number, worker in enumerate(workers * 2):       # two clicks and two likes held in each worker's memory
            through(site, worker, "POST", "/api/jobs/%s/view" % job["id"], client="viewer-%d.test" % number)
            through(site, worker, "POST", "/api/jobs/%s/like" % job["id"], client="viewer-%d.test" % number)

        def in_database():
            connection = sqlite3.connect(self.path("data", "board.sqlite3"))
            try:
                return connection.execute("SELECT views, likes FROM handyman_job_meta WHERE job_id = ?", (job["id"],)).fetchone()
            finally:
                connection.close()
        self.assertEqual(in_database(), (0, 0))
        self.assertEqual(site.stop(signal.SIGTERM), 0)
        self.assertEqual(in_database(), (6, 6))
        self.assertEqual([self.alive(worker) for worker in workers], [False, False, False])
        self.assertNotIn("Traceback", site.log())

        again = self.site("sqlite", HANDYMAN_WORKERS=str(WORKERS))
        shown = again.get("/api/jobs/" + job["id"], visitor=ANU).json()["job"]
        self.assertEqual((shown["views"], shown["likes"], shown["mine"]), (6, 6, True))
        # who voted is remembered in the shared cache file, so the restart hands out no second vote
        self.assertFalse(again.post("/api/jobs/%s/like" % job["id"], client="viewer-0.test").json()["counted"])

    def test_a_worker_that_dies_is_replaced_and_the_site_stays_up(self):
        make_the_cache_file(self.path("data"))
        site = self.site("sqlite", HANDYMAN_WORKERS=str(WORKERS))
        workers = self.workers_of(site)
        job = self.new_job(site)
        victim = workers[0]
        os.kill(victim, signal.SIGKILL)
        for _ in range(30):                                     # the other two carry on meanwhile
            self.assertEqual(site.get("/api/jobs/" + job["id"]).status, 200)
        now = until(lambda: all_workers(site, without=victim), seconds=30,
                    what="a new worker taking the place of the one that died")
        self.assertEqual(len(now & set(workers)), 2)
        self.assertIn("worker %d stopped; starting another" % victim, site.log())
        newcomer = list(now - set(workers))[0]
        self.assertEqual(through(site, newcomer, "GET", "/api/jobs/" + job["id"]).json()["job"]["title"], job["title"])
        self.assertEqual(site.stop(), 0)

    def test_starting_on_a_folder_of_job_files_copies_them_once(self):
        helpers.write_old_job_files(self.path("data"))      # and no cache file: a first start in every way
        # Workers that did not do the copying may have looked while it was
        # under way; they catch up at their next refresh, set short here.
        site = self.site("sqlite", HANDYMAN_WORKERS=str(WORKERS), HANDYMAN_CACHE_REFRESH_SECONDS="1")
        workers = self.workers_of(site)
        until(lambda: [len(through(site, worker, "GET", "/api/jobs").json()["jobs"]) for worker in workers] == [3, 3, 3],
              seconds=30, what="every worker listing the three copied jobs")
        self.assertEqual(site.log().count("copied 3 job(s)"), 1)
        self.assertEqual(sorted(job["title"] for job in site.get("/api/jobs").json()["jobs"]), ["Bare", "Old gate", "Old tap <b>"])
        self.assertEqual(len(os.listdir(self.path("data", "jobs"))), 3)       # the files are left in place


class AWorkerThatCannotStart(OwnSiteCase):
    """Something a worker cannot start without: here, a cache file whose
    folder cannot be made because a plain file is in its place."""

    def blocked(self, workers):
        with open(self.path("not-a-folder"), "w") as handle:
            handle.write("in the way")
        site = self.site("sqlite", start=False, HANDYMAN_WORKERS=str(workers), HANDYMAN_CACHE="sqlite",
                         HANDYMAN_CACHE_FILE=self.path("not-a-folder", "cache.sqlite3"))
        return site.start(wait=False)

    def test_one_process_says_why_it_cannot_start(self):
        site = self.blocked(workers=1)
        self.assertNotEqual(site.process.wait(timeout=60), 0)
        self.assertIn("not-a-folder", site.log())

    def test_with_several_workers_the_site_keeps_trying(self):
        site = self.blocked(workers=WORKERS)
        until(lambda: site.log().count("stopped; starting another") >= 1, seconds=30, what="a worker stopping and being replaced")
        self.assertIsNone(site.process.poll())          # the process that minds the workers is still there
        self.assertEqual(site.stop(), 0)

    def test_with_several_workers_the_log_says_why_a_worker_stopped(self):
        # BUG (server.main, start_worker): a worker that fails while starting
        # with anything but a StorageError ends through
        #     finally: os._exit(...)
        # which leaves before Python has printed the exception. The log then
        # has only "worker N stopped; starting another", every two seconds,
        # and never the reason. (With one process, the same failure is
        # printed in full: see the first test of this class.) This is what
        # hides the cache-file failure described in
        # test_cache.OpeningTheSharedFile.
        # Input: HANDYMAN_WORKERS=3 and a cache file that cannot be created.
        # Expected: the log names what failed (here, the path).
        # Actual: only "worker N stopped; starting another".
        site = self.blocked(workers=WORKERS)
        until(lambda: site.log().count("stopped; starting another") >= 1, seconds=30, what="a worker stopping and being replaced")
        self.assertIn("not-a-folder", site.log())


if __name__ == "__main__":
    unittest.main()
