"""The caches in storage.py that stand between the board and a slow backend:
CachedJobStorage (jobs in memory, counters in batches, several processes in
step), CachedMediaStorage (attachments on local disk) and
CachedProfileStorage (people in memory, activity in batches)."""

import json
import os
import time
import unittest

from helpers import K, QUIET_ENV, MinimalJobs, TempDirCase, job_record, jpeg, until

from handyman_kochi import storage_sql
from handyman_kochi.board import Ranking
from handyman_kochi.cache import MemoryCache, SqliteCache
from handyman_kochi.storage import (CachedJobStorage, CachedMediaStorage, CachedProfileStorage, FileJobStorage, FileProfileStorage,
                     MediaFiles, ProfileStorage, StorageError, make_storage)

NOW = 1700000000
NEVER = 3600   # seconds between the background keepers' rounds: longer than any test


def comment(number):
    return {"id": "c%d" % number, "created": NOW + number, "name": "Cat", "text": "comment %d" % number}


class Watched(object):
    """Stands between a cache and its backend: notes every call, and can
    play a backend that cannot be reached."""

    def __init__(self, backend):
        self.backend = backend
        self.calls = []
        self.down = False

    def __getattr__(self, name):
        target = getattr(self.backend, name)
        if not callable(target):
            return target

        def call(*args, **kwargs):
            self.calls.append(name)
            if self.down and name not in ("close", "ready"):
                raise StorageError("unreachable (simulated)")
            return target(*args, **kwargs)
        return call

    def count(self, name):
        return self.calls.count(name)


class JobCacheCase(TempDirCase):
    def setUp(self):
        TempDirCase.setUp(self)
        self.raw, _ = storage_sql.make("sqlite", self.path("data"), {})     # the database, reached directly
        self.addCleanup(self.raw.close)
        self.jobs = [job_record(number, NOW + number) for number in (1, 2, 3)]
        self.jobs[0]["comments"] = [comment(1), comment(2)]
        for job in self.jobs:
            self.raw.add_job(job)
        self.first, self.second, self.third = [job["id"] for job in self.jobs]

    def cached(self, cache=None, **settings):
        """One running site: a cache over the database, watched."""
        watched = Watched(storage_sql.SqlJobStorage(self.raw.db))
        options = dict({"refresh_seconds": NEVER, "flush_seconds": NEVER}, **settings)
        return CachedJobStorage(watched, cache=cache, **options), watched

    def a_second_passes(self, cached):
        """Sites look for each other's changes at most once a second."""
        cached.last_check -= cached.CHECK_SECONDS


class JobsHeldInMemory(JobCacheCase):
    def test_jobs_are_read_once_and_then_served_from_memory(self):
        cached, backend = self.cached()
        self.assertEqual(backend.calls, ["list_jobs"])
        for _ in range(50):
            self.assertEqual([job["id"] for job in cached.list_jobs()], [self.third, self.second, self.first])
            self.assertEqual(cached.count_jobs(), 3)
            self.assertEqual(cached.get_job(self.second)["title"], "Job 2")
            self.assertEqual(len(cached.list_ranked(Ranking())), 3)
            self.assertEqual(cached.attached_media(), set())
            self.assertEqual(cached.counters()[self.first]["comment_count"], 2)
            self.assertIsNone(cached.get_job("1700000000000-ffffffff"))
        self.assertEqual(backend.calls, ["list_jobs"])

    def test_comments_are_fetched_when_a_job_is_first_opened_then_kept(self):
        cached, backend = self.cached()
        self.assertNotIn("comments", cached.list_jobs()[-1])
        self.assertEqual(cached.list_jobs()[-1]["comment_count"], 2)
        for _ in range(5):
            self.assertEqual(cached.get_job(self.first)["comments"], [comment(1), comment(2)])
            self.assertEqual(cached.get_job(self.second)["comments"], [])
        self.assertEqual(backend.calls, ["list_jobs", "get_comments"])     # one fetch of the comments alone, and none for a job without any

    def test_comments_are_held_for_only_so_many_jobs(self):
        cached, backend = self.cached()
        cached.COMMENTS_KEPT_FOR = 2
        for job_id in (self.first, self.second, self.third):
            cached.get_job(job_id)
        self.assertEqual(sorted(cached.comments), sorted([self.second, self.third]))
        self.assertEqual(cached.get_job(self.first)["comments"], [comment(1), comment(2)])    # fetched again when wanted
        self.assertEqual((backend.count("get_comments"), backend.count("get_job")), (2, 0))

    def test_a_new_post_goes_to_the_backend_at_once_and_into_memory(self):
        cached, backend = self.cached()
        new = job_record(4, NOW + 4, owner="someone", views=2, comments=[comment(7)])
        cached.add_job(new)
        self.assertEqual(self.raw.get_job(new["id"])["title"], "Job 4")
        listed = cached.list_jobs()[0]
        self.assertEqual((listed["id"], listed["views"], listed["likes"], listed["comment_count"], listed["owner"]),
                         (new["id"], 2, 0, 1, "someone"))
        self.assertNotIn("comments", listed)
        self.assertEqual(cached.get_job(new["id"])["comments"], [comment(7)])
        self.assertEqual(backend.calls, ["list_jobs", "add_job"])

    def test_a_comment_goes_to_the_backend_at_once(self):
        cached, backend = self.cached()
        job = cached.add_comment(self.second, comment(5), keep=3)
        self.assertEqual((job["comment_count"], job["comments"]), (1, [comment(5)]))
        self.assertEqual(self.raw.get_job(self.second)["comments"], [comment(5)])
        self.assertEqual((cached.list_jobs()[1]["comment_count"], cached.get_job(self.second)["comments"]), (1, [comment(5)]))
        for number in (6, 7, 8):
            job = cached.add_comment(self.second, comment(number), keep=3)
        self.assertEqual(([c["id"] for c in job["comments"]], job["comment_count"]), (["c6", "c7", "c8"], 3))
        self.assertIsNone(cached.add_comment("1700000000000-ffffffff", comment(9), keep=3))
        self.assertEqual(backend.count("get_job"), 0)

    def test_resolved_goes_to_the_backend_at_once(self):
        cached, backend = self.cached()
        self.assertEqual(cached.set_resolved(self.second, NOW + 50)["resolved"], NOW + 50)
        self.assertEqual((self.raw.get_job(self.second)["resolved"], cached.get_job(self.second)["resolved"],
                          cached.counters()[self.second]["resolved"]), (NOW + 50, NOW + 50, NOW + 50))
        self.assertEqual(cached.set_resolved(self.second, 0)["resolved"], 0)
        self.assertIsNone(cached.set_resolved("1700000000000-ffffffff", NOW))

    def test_deleting_removes_it_everywhere(self):
        cached, backend = self.cached()
        cached.get_job(self.first)
        cached.bump(self.first, "views")
        removed = cached.delete_job(self.first)
        self.assertEqual((removed["id"], len(removed["comments"])), (self.first, 2))
        self.assertEqual((cached.get_job(self.first), self.raw.get_job(self.first), cached.count_jobs()), (None, None, 2))
        cached.flush()
        self.assertEqual(backend.count("bump"), 0)       # its waiting click went with it
        self.assertIsNone(cached.delete_job(self.first))


class CountersInBatches(JobCacheCase):
    def test_a_click_changes_memory_at_once_and_the_backend_at_the_next_flush(self):
        cached, backend = self.cached()
        for _ in range(5):
            cached.bump(self.first, "views")
        cached.bump(self.first, "likes", 2)
        cached.bump(self.second, "views")
        self.assertEqual((cached.get_job(self.first)["views"], cached.get_job(self.first)["likes"]), (5, 2))
        self.assertEqual((self.raw.get_job(self.first)["views"], backend.count("bump"), backend.count("bump_many")), (0, 0, 0))
        cached.flush()
        self.assertEqual((self.raw.get_job(self.first)["views"], self.raw.get_job(self.first)["likes"],
                          self.raw.get_job(self.second)["views"]), (5, 2, 1))
        self.assertEqual((backend.count("bump_many"), backend.count("bump")), (1, 0))   # every counter in one write, not one per click
        cached.flush()
        self.assertEqual((backend.count("bump_many"), backend.count("bump")), (1, 0))   # nothing new, nothing written
        self.assertIsNone(cached.bump("1700000000000-ffffffff", "views"))

    def test_the_limit_holds_in_memory(self):
        cached, _ = self.cached()
        for number in range(8):
            self.assertEqual(cached.bump(self.first, "likes", 1, limit=5)["likes"], min(number + 1, 5))
        cached.flush()
        self.assertEqual(self.raw.get_job(self.first)["likes"], 5)
        cached.bump(self.first, "likes", 1, limit=5)
        self.assertEqual(cached.pending, {})             # at the limit: nothing changed, nothing to write

    def test_the_limit_holds_through_the_batch_when_others_counted_too(self):
        cached, _ = self.cached()
        for _ in range(4):
            cached.bump(self.first, "likes", 1, limit=5)
        self.raw.bump(self.first, "likes", 3, limit=5)   # meanwhile, through another site
        cached.flush()
        self.assertEqual(self.raw.get_job(self.first)["likes"], 5)     # 3 + 4, held at the limit by the database
        cached.refresh()
        self.assertEqual(cached.get_job(self.first)["likes"], 5)

    def test_increments_from_two_sites_add_up(self):
        one, _ = self.cached()
        other, _ = self.cached()
        for _ in range(3):
            one.bump(self.first, "views")
        for _ in range(4):
            other.bump(self.first, "views")
        one.flush()
        other.flush()
        self.assertEqual(self.raw.get_job(self.first)["views"], 7)     # neither overwrote the other
        one.refresh()
        other.refresh()
        self.assertEqual((one.get_job(self.first)["views"], other.get_job(self.first)["views"]), (7, 7))

    def test_counters_are_written_at_shutdown(self):
        cached, _ = self.cached()
        cached.bump(self.first, "dislikes", 2)
        cached.close()
        self.assertEqual(self.raw.get_job(self.first)["dislikes"], 2)

    def test_the_keeper_writes_the_batch_by_itself(self):
        cached, _ = self.cached(flush_seconds=0.5)
        cached.bump(self.first, "views", 3)
        until(lambda: self.raw.get_job(self.first)["views"] == 3, what="the click being written by the background keeper")


class Refresh(JobCacheCase):
    def test_changes_made_in_the_backend_show_after_a_refresh(self):
        cached, _ = self.cached()
        self.assertEqual(len(cached.get_job(self.first)["comments"]), 2)
        self.raw.bump(self.first, "views", 40)
        self.raw.add_comment(self.first, comment(3), keep=100)
        self.raw.set_resolved(self.second, NOW + 9)
        before = cached.get_job(self.first)
        self.assertEqual((before["views"], before["comment_count"], len(before["comments"]), cached.get_job(self.second)["resolved"]),
                         (0, 2, 2, 0))
        cached.refresh()
        after = cached.get_job(self.first)
        self.assertEqual((after["views"], after["comment_count"], [c["id"] for c in after["comments"]],
                          cached.get_job(self.second)["resolved"]), (40, 3, ["c1", "c2", "c3"], NOW + 9))

    def test_jobs_added_and_removed_in_the_backend_show_after_a_refresh(self):
        cached, _ = self.cached()
        self.raw.add_job(job_record(4, NOW + 4, title="Added elsewhere"))
        self.raw.delete_job(self.second)
        self.assertEqual(cached.count_jobs(), 3)
        cached.refresh()
        self.assertEqual([job["title"] for job in cached.list_jobs()], ["Added elsewhere", "Job 3", "Job 1"])
        self.assertIsNone(cached.get_job(self.second))

    def test_clicks_still_waiting_are_written_first_and_not_lost(self):
        cached, _ = self.cached()
        cached.bump(self.first, "views", 2)
        self.raw.bump(self.first, "views", 10)
        self.raw.add_job(job_record(4, NOW + 4))
        cached.refresh()
        self.assertEqual((cached.get_job(self.first)["views"], self.raw.get_job(self.first)["views"]), (12, 12))

    def test_a_refresh_reads_only_the_small_table_when_no_job_came_or_went(self):
        cached, backend = self.cached()
        cached.refresh()
        self.assertEqual(backend.calls, ["list_jobs", "totals"])     # one row of sums says nothing changed


class WhenTheBackendCannotBeReached(JobCacheCase):
    def test_the_board_keeps_showing_what_it_has(self):
        cached, backend = self.cached()
        cached.get_job(self.first)
        backend.down = True
        self.assertEqual(len(cached.list_jobs()), 3)
        self.assertEqual(cached.count_jobs(), 3)
        self.assertEqual(len(cached.get_job(self.first)["comments"]), 2)     # opened before, so its comments are held
        self.assertEqual(cached.get_job(self.third)["comments"], [])         # never had any: nothing to fetch
        self.assertEqual(cached.bump(self.first, "views")["views"], 1)       # a click still counts, in memory

    def test_only_what_must_reach_the_backend_is_refused(self):
        cached, backend = self.cached()
        backend.down = True
        for attempt in (lambda: cached.add_job(job_record(4, NOW + 4)), lambda: cached.add_comment(self.second, comment(1), 5),
                        lambda: cached.set_resolved(self.second, NOW), lambda: cached.delete_job(self.second),
                        cached.refresh):
            with self.assertRaises(StorageError):
                attempt()
        self.assertEqual([job["id"] for job in cached.list_jobs()], [self.third, self.second, self.first])
        second = cached.get_job(self.second)
        self.assertEqual((second["comment_count"], second["resolved"]), (0, 0))

    def test_clicks_are_kept_until_it_is_back(self):
        cached, backend = self.cached()
        cached.bump(self.first, "views", 2)
        cached.bump(self.second, "likes", 1, limit=5)
        backend.down = True
        with self.assertRaises(StorageError):
            cached.flush()
        cached.bump(self.first, "views", 3)
        with self.assertRaises(StorageError):
            cached.flush()
        self.assertEqual(cached.list_jobs()[-1]["views"], 5)
        backend.down = False
        cached.flush()
        self.assertEqual((self.raw.get_job(self.first)["views"], self.raw.get_job(self.second)["likes"]), (5, 1))
        cached.flush()
        self.assertEqual(self.raw.get_job(self.first)["views"], 5)           # written once, not twice

    def test_shutting_down_meanwhile_does_not_fail(self):
        cached, backend = self.cached()
        cached.bump(self.first, "views")
        backend.down = True
        cached.close()
        self.assertIn("could not write the last counters", self.logged())

    def test_the_keeper_carries_on_and_writes_when_it_is_back(self):
        cached, backend = self.cached(flush_seconds=0.5)
        backend.down = True
        cached.bump(self.first, "views", 4)
        until(lambda: "storage not reachable, serving from memory" in self.logged(), what="the keeper noticing the outage")
        self.assertEqual(self.raw.get_job(self.first)["views"], 0)
        backend.down = False
        until(lambda: self.raw.get_job(self.first)["views"] == 4, what="the kept click being written")

    def test_a_site_cannot_start_without_its_backend(self):
        backend = Watched(storage_sql.SqlJobStorage(self.raw.db))
        backend.down = True
        with self.assertRaises(StorageError):
            CachedJobStorage(backend, refresh_seconds=NEVER, flush_seconds=NEVER)


class SeveralSitesOnOneBackend(JobCacheCase):
    """Worker processes each have one of these caches. Through the shared
    cache they tell each other that something changed."""

    def setUp(self):
        JobCacheCase.setUp(self)
        self.shared = MemoryCache()      # one object for both stands for one cache shared by two processes
        self.one, self.one_backend = self.cached(cache=self.shared)
        self.other, self.other_backend = self.cached(cache=self.shared)

    def test_a_post_through_one_is_found_through_the_other_at_once_when_asked_for(self):
        new = job_record(4, NOW + 4, title="Posted through one")
        self.one.add_job(new)
        self.assertEqual(self.other.get_job(new["id"])["title"], "Posted through one")     # no waiting: it asks for news first
        self.assertEqual(self.other.count_jobs(), 4)

    def test_a_post_through_one_is_listed_by_the_other_within_a_second(self):
        self.one.add_job(job_record(4, NOW + 4, title="Posted through one"))
        self.a_second_passes(self.other)
        self.assertEqual(self.other.list_jobs()[0]["title"], "Posted through one")

    def test_comments_resolved_and_removal_through_one_show_through_the_other(self):
        self.assertEqual(len(self.other.get_job(self.first)["comments"]), 2)
        self.one.add_comment(self.first, comment(3), keep=10)
        self.one.set_resolved(self.second, NOW + 9)
        self.one.delete_job(self.third)
        self.a_second_passes(self.other)
        self.assertEqual([c["id"] for c in self.other.get_job(self.first)["comments"]], ["c1", "c2", "c3"])
        self.assertEqual(self.other.list_jobs()[-1]["comment_count"], 3)
        self.assertEqual(self.other.get_job(self.second)["resolved"], NOW + 9)
        self.assertEqual((self.other.get_job(self.third), self.other.count_jobs()), (None, 2))

    def test_counters_show_through_the_other_once_they_are_written(self):
        self.one.bump(self.first, "likes", 2)
        self.a_second_passes(self.other)
        self.assertEqual(self.other.get_job(self.first)["likes"], 0)       # still only in one's memory
        self.one.flush()
        self.a_second_passes(self.other)
        self.assertEqual(self.other.get_job(self.first)["likes"], 2)

    def test_both_changing_things_at_the_same_moment_both_catch_up(self):
        self.one.add_job(job_record(4, NOW + 4, title="Through one"))
        self.other.add_job(job_record(5, NOW + 5, title="Through the other"))
        for site in (self.one, self.other):
            self.a_second_passes(site)
            self.assertEqual([job["title"] for job in site.list_jobs()][:2], ["Through the other", "Through one"])

    def test_one_s_own_changes_do_not_make_it_read_everything_again(self):
        self.one.add_job(job_record(4, NOW + 4))
        self.one.add_comment(self.first, comment(3), keep=10)
        self.a_second_passes(self.one)
        self.one.list_jobs()
        self.assertEqual(self.one_backend.count("counters"), 0)
        self.assertEqual(self.one_backend.count("list_jobs"), 1)

    def test_asking_for_a_job_that_does_not_exist_costs_the_backend_nothing(self):
        for _ in range(20):
            self.assertIsNone(self.other.get_job("1700000000000-ffffffff"))
        self.assertEqual(self.other_backend.calls, ["list_jobs"])

    def test_without_a_shared_cache_the_other_waits_for_its_refresh(self):
        alone, _ = self.cached(cache=None)
        new = job_record(4, NOW + 4)
        self.one.add_job(new)
        self.a_second_passes(alone)
        self.assertIsNone(alone.get_job(new["id"]))
        alone.refresh()
        self.assertEqual(alone.get_job(new["id"])["id"], new["id"])

    def test_a_cache_that_fails_is_not_the_end(self):
        class BrokenCache(object):
            shared = True

            def get(self, key):
                raise RuntimeError("cache unreachable")
            incr = add = set = delete = get
        cached, _ = self.cached(cache=BrokenCache())
        cached.add_job(job_record(4, NOW + 4))
        cached.bump(self.first, "views")
        cached.flush()
        self.a_second_passes(cached)
        self.assertEqual(cached.count_jobs(), 4)

    @unittest.expectedFailure
    def test_a_comment_through_one_shows_through_the_other_also_when_the_job_is_at_its_comment_cap(self):
        # BUG (storage.CachedJobStorage.refresh and ._reload): another site's
        # comment is noticed only by the comment COUNT changing. Once a job
        # holds its full number of comments (100 by default) a new comment
        # drops the oldest, the count stays the same, and every other worker
        # that has the job's comments in memory keeps serving the old list:
        # the new comment never appears there (until that worker restarts,
        # comments on the job itself, or drops the job's comments from memory).
        # Input: cap 3; the job has c1, c2, c3; both sites have opened it;
        #        site one adds c4 (the backend now holds c2, c3, c4).
        # Expected through the other site, a second later: c2, c3, c4.
        # Actual: c1, c2, c3.
        self.one.add_comment(self.first, comment(3), keep=3)
        self.a_second_passes(self.other)
        self.assertEqual([c["id"] for c in self.other.get_job(self.first)["comments"]], ["c1", "c2", "c3"])
        self.one.add_comment(self.first, comment(4), keep=3)
        self.assertEqual([c["id"] for c in self.raw.get_job(self.first)["comments"]], ["c2", "c3", "c4"])
        self.a_second_passes(self.other)
        self.assertEqual([c["id"] for c in self.other.get_job(self.first)["comments"]], ["c2", "c3", "c4"])


class TheDatabaseBackendAsBuilt(TempDirCase):
    def build(self, cache=None, **env):
        jobs, media = make_storage("sqlite", self.path("data"), env=env, cache=cache)
        self.addCleanup(jobs.close)
        self.addCleanup(setattr, jobs, "refresh_seconds", NEVER)    # so its keeper stays quiet once the test is over
        return jobs, media

    def test_caches_stand_in_front_of_it(self):
        jobs, media = self.build(**QUIET_ENV)
        self.assertIsInstance(jobs, CachedJobStorage)
        self.assertIsInstance(jobs.backend, storage_sql.SqlJobStorage)
        self.assertIsInstance(media, CachedMediaStorage)
        self.assertIsInstance(media.backend, storage_sql.SqlMediaStorage)
        self.assertEqual(media.local.root, self.path("data", "media-cache"))
        self.assertEqual(sorted(os.listdir(self.path("data"))), ["board.sqlite3", "media-cache"])

    def test_the_defaults(self):
        jobs, media = self.build()
        self.assertEqual((jobs.refresh_seconds, jobs.flush_seconds, media.max_bytes), (60.0, 20.0, 512 * 1024 * 1024))

    def test_with_a_cache_shared_by_workers_counters_are_written_every_two_seconds(self):
        shared = SqliteCache(self.path("cache.sqlite3"))
        self.addCleanup(shared.close)
        jobs, _ = self.build(cache=shared)
        self.assertEqual(jobs.flush_seconds, 2.0)
        alone, _ = self.build(cache=MemoryCache())
        self.assertEqual(alone.flush_seconds, 20.0)

    def test_the_settings(self):
        jobs, media = self.build(HANDYMAN_CACHE_REFRESH_SECONDS="300", HANDYMAN_CACHE_FLUSH_SECONDS="7",
                                 HANDYMAN_MEDIA_CACHE_MB="3")
        self.assertEqual((jobs.refresh_seconds, jobs.flush_seconds, media.max_bytes), (300.0, 7.0, 3 * 1024 * 1024))
        hasty = CachedJobStorage(MinimalJobs(), refresh_seconds=0, flush_seconds=0)
        self.assertEqual((hasty.refresh_seconds, hasty.flush_seconds), (1.0, 0.5))     # never a busy loop


# ---- attachments kept on local disk --------------------------------------------

class MediaCache(TempDirCase):
    def setUp(self):
        TempDirCase.setUp(self)
        self.far = MediaFiles(self.path("backend"))          # stands for the database
        self.backend = Watched(self.far)
        self.local = MediaFiles(self.path("media-cache"))
        self.media = CachedMediaStorage(self.backend, self.local, 250 * K)

    def read(self, name):
        reader = self.media.reader(name)
        try:
            return reader.read(0, reader.size)
        finally:
            reader.close()

    def aged(self, name, seconds):
        when = time.time() - seconds
        os.utime(os.path.join(self.local.root, name), (when, when))

    def local_bytes(self):
        return sum(size for _, size, _ in self.local.entries())

    def test_an_upload_is_stored_in_the_backend_and_kept_locally(self):
        body = jpeg(100 * K)
        name = self.media.save("jpg", [body[:50000], body[50000:]])
        self.assertTrue(self.far.exists(name))
        self.assertTrue(self.local.exists(name))
        for _ in range(5):
            self.assertEqual(self.read(name), body)
        self.assertEqual(self.backend.count("reader"), 0)        # served from the local copy

    def test_what_is_only_in_the_backend_is_fetched_once(self):
        body = jpeg(100 * K, b"far away")
        self.far.put("0123456789abcdef01234567.jpg", [body])
        for _ in range(5):
            self.assertEqual(self.read("0123456789abcdef01234567.jpg"), body)
        self.assertEqual(self.backend.count("reader"), 1)
        self.assertTrue(self.local.exists("0123456789abcdef01234567.jpg"))

    def test_past_its_size_the_least_recently_used_copy_goes_and_is_fetched_again_when_wanted(self):
        first = self.media.put("%024x.jpg" % 1, [jpeg(100 * K, b"1")])
        second = self.media.put("%024x.jpg" % 2, [jpeg(100 * K, b"2")])
        # A copy is marked as used at most once an hour (a view is not a disk
        # write), so "recently" is told apart to the hour.
        self.aged(first, 3 * 3600)
        self.aged(second, 2 * 3600)
        self.read(first)                                         # now the first is the more recently used
        third = self.media.put("%024x.jpg" % 3, [jpeg(100 * K, b"3")])
        self.assertEqual(sorted(name for name, _, _ in self.local.entries()), sorted([first, third]))
        self.assertLessEqual(self.local_bytes(), 250 * K)
        self.assertEqual(sorted(name for name, _, _ in self.media.entries()), sorted([first, second, third]))   # nothing is lost
        self.assertTrue(self.media.exists(second))
        self.assertEqual(self.read(second), jpeg(100 * K, b"2"))
        self.assertEqual(self.backend.count("reader"), 1)
        self.assertLessEqual(self.local_bytes(), 250 * K)

    def test_the_local_copies_can_all_be_deleted_without_losing_anything(self):
        names = [self.media.put("%024x.jpg" % number, [jpeg(50 * K, b"%d" % number)]) for number in (1, 2, 3)]
        for name in names:
            os.remove(os.path.join(self.local.root, name))
        for number, name in zip((1, 2, 3), names):
            self.assertEqual(self.read(name), jpeg(50 * K, b"%d" % number))

    def test_what_is_nowhere_is_not_there(self):
        self.assertIsNone(self.media.reader("ffffffffffffffffffffffff.jpg"))
        self.assertFalse(self.media.exists("ffffffffffffffffffffffff.jpg"))
        self.assertEqual(os.listdir(self.local.root), [])

    def test_delete_removes_both(self):
        name = self.media.put("%024x.jpg" % 1, [jpeg()])
        self.media.delete(name)
        self.assertEqual((self.far.exists(name), self.local.exists(name), self.media.exists(name), self.media.reader(name)),
                         (False, False, False, None))

    def test_sweep_clears_both(self):
        kept = self.media.put("%024x.jpg" % 1, [jpeg()])
        stray = self.media.put("%024x.jpg" % 2, [jpeg()])
        self.media.sweep({kept}, -1)
        self.assertEqual(([name for name, _, _ in self.far.entries()], [name for name, _, _ in self.local.entries()]),
                         ([kept], [kept]))
        self.assertFalse(self.media.exists(stray))

    def test_an_upload_the_backend_refuses_leaves_no_local_copy(self):
        self.backend.down = True
        with self.assertRaises(StorageError):
            self.media.put("%024x.jpg" % 1, [jpeg()])
        self.assertEqual((os.listdir(self.local.root), os.listdir(self.far.root)), ([], []))

    def test_when_the_local_disk_fails_the_backend_serves_directly(self):
        body = jpeg(10 * K, b"direct")
        self.far.put("%024x.jpg" % 1, [body])

        def no_room(name, chunks, created=None):
            raise OSError("local disk full")
        self.local.put = no_room
        self.assertEqual(self.read("%024x.jpg" % 1), body)


# ---- people held in memory -----------------------------------------------------

class NotReady(ProfileStorage):
    """A database whose table of people has not been made yet."""

    def ready(self):
        return False

    def all_profiles(self):
        raise AssertionError("must not be read while it is not ready")

    add_activity = remove_profiles = all_profiles


class PeopleCache(TempDirCase):
    def setUp(self):
        TempDirCase.setUp(self)
        self.file = FileProfileStorage(self.path("profiles.json"))
        self.backend = Watched(self.file)

    def cached(self, keep=2000, **settings):
        options = dict({"flush_seconds": NEVER, "refresh_seconds": NEVER}, **settings)
        return CachedProfileStorage(self.backend, keep=keep, **options)

    def by_id(self, storage):
        return dict((record["id"], record) for record in storage.all_profiles())

    def test_activity_is_noted_at_once_and_written_in_one_batch(self):
        people = self.cached()
        for _ in range(3):
            people.add_activity([("anu", "", {"likes": 1}, NOW)])
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW + 5), ("ben", "", {"comments": 1}, NOW + 2)])
        people.add_activity([("anu", "", {"dislikes": 1}, NOW + 1)])
        anu = self.by_id(people)["anu"]
        self.assertEqual((anu["name"], anu["posts"], anu["likes"], anu["dislikes"], anu["first_seen"], anu["last_seen"]),
                         ("Anu", 1, 3, 1, NOW, NOW + 5))
        self.assertEqual((self.file.all_profiles(), self.backend.count("add_activity")), ([], 0))
        people.flush()
        self.assertEqual(self.backend.count("add_activity"), 1)
        written = self.by_id(self.file)
        self.assertEqual((written["anu"]["name"], written["anu"]["posts"], written["anu"]["likes"], written["anu"]["dislikes"],
                          written["anu"]["last_seen"], written["ben"]["comments"]), ("Anu", 1, 3, 1, NOW + 5, 1))
        people.flush()
        self.assertEqual(self.backend.count("add_activity"), 1)      # nothing new, nothing written

    def test_what_was_written_is_there_at_the_next_start(self):
        people = self.cached()
        people.add_activity([("anu", "Anu", {"posts": 2}, NOW)])
        people.close()
        self.assertEqual(self.by_id(CachedProfileStorage(FileProfileStorage(self.path("profiles.json")), flush_seconds=NEVER,
                                                         refresh_seconds=NEVER))["anu"]["posts"], 2)

    def test_a_refresh_takes_in_what_another_site_wrote(self):
        people = self.cached()
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW)])
        self.file.add_activity([("anu", "", {"comments": 4}, NOW + 9), ("ben", "Ben", {"likes": 1}, NOW)])
        people.refresh()
        seen = self.by_id(people)
        self.assertEqual((seen["anu"]["posts"], seen["anu"]["comments"], seen["anu"]["name"], seen["ben"]["likes"]), (1, 4, "Anu", 1))

    def test_only_so_many_are_remembered_and_those_who_did_least_go_first(self):
        people = self.cached(keep=5)
        people.add_activity([("regular", "Regular", {"posts": 3, "comments": 5}, NOW)])
        people.add_activity([("other-regular", "", {"likes": 2}, NOW)])
        for number in range(60):
            people.add_activity([("one-time-%02d" % number, "", {"likes": 1}, NOW + 100 + number)])
            self.assertLessEqual(len(people.all_profiles()), 5 + 20)     # some slack, so the sorting is not done on every click
        people.refresh()
        remembered = self.by_id(people)
        self.assertEqual(sorted(remembered), ["one-time-57", "one-time-58", "one-time-59", "other-regular", "regular"])
        self.assertEqual(sorted(self.by_id(self.file)), sorted(remembered))       # and forgotten in the backend too
        self.assertEqual(remembered["regular"]["comments"], 5)

    def test_a_site_that_starts_on_more_people_than_it_may_keep_cuts_down(self):
        self.file.add_activity([("p%02d" % number, "", {"likes": number + 1}, NOW) for number in range(12)])
        people = self.cached(keep=4)
        self.assertEqual(sorted(self.by_id(people)), ["p08", "p09", "p10", "p11"])
        self.assertEqual(sorted(self.by_id(self.file)), ["p08", "p09", "p10", "p11"])

    def test_forgetting_someone(self):
        people = self.cached()
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW), ("ben", "Ben", {"posts": 1}, NOW)])
        people.flush()
        people.add_activity([("ben", "", {"likes": 1}, NOW)])
        people.remove_profiles(["ben"])
        people.flush()
        self.assertEqual((sorted(self.by_id(people)), sorted(self.by_id(self.file))), (["anu"], ["anu"]))

    def test_while_the_backend_cannot_keep_people_nothing_is_noted(self):
        people = CachedProfileStorage(NotReady(), flush_seconds=NEVER, refresh_seconds=NEVER)
        self.assertFalse(people.ready())
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW)])
        people.refresh()
        people.flush()
        self.assertEqual(people.all_profiles(), [])
        people.close()

    def test_activity_is_kept_while_the_backend_cannot_be_reached(self):
        people = self.cached()
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW)])
        self.backend.down = True
        with self.assertRaises(StorageError):
            people.flush()
        people.add_activity([("anu", "", {"posts": 1, "likes": 2}, NOW + 5), ("ben", "Ben", {"likes": 1}, NOW)])
        with self.assertRaises(StorageError):
            people.flush()
        self.assertEqual(self.by_id(people)["anu"]["posts"], 2)
        self.backend.down = False
        people.flush()
        written = self.by_id(self.file)
        self.assertEqual((written["anu"]["posts"], written["anu"]["likes"], written["anu"]["name"], written["anu"]["last_seen"],
                          written["ben"]["likes"]), (2, 2, "Anu", NOW + 5, 1))
        people.flush()
        self.assertEqual(self.by_id(self.file)["anu"]["posts"], 2)       # written once, not twice

    def test_starting_and_stopping_while_it_cannot_be_reached_does_not_fail(self):
        self.backend.down = True
        people = self.cached()
        self.assertIn("people not loaded yet", self.logged())
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW)])
        people.close()
        self.assertIn("could not write the last activity", self.logged())

    def test_the_keeper_writes_the_batch_by_itself(self):
        people = self.cached(flush_seconds=0.5)
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW)])
        until(lambda: self.by_id(self.file).get("anu", {}).get("posts") == 1, what="the activity being written by the keeper")

    def test_the_limits_on_its_settings(self):
        people = CachedProfileStorage(self.file, keep=0, flush_seconds=0, refresh_seconds=0)
        self.assertEqual((people.keep, people.flush_seconds, people.refresh_seconds), (1, 0.5, 1.0))


class TheFileKeeper(TempDirCase):
    def test_clicks_reach_the_disk_by_themselves(self):
        class Hasty(FileJobStorage):
            FLUSH_SECONDS = 0.1
        jobs = Hasty(self.path("jobs"))
        self.addCleanup(jobs.close)
        record = job_record(1, NOW)
        jobs.add_job(record)
        jobs.bump(record["id"], "views", 3)
        def on_disk():
            with open(self.path("jobs", record["id"] + ".json"), encoding="utf-8") as handle:
                return json.load(handle)
        until(lambda: on_disk().get("views") == 3, what="the click being written by the background flusher")
        self.assertEqual(FileJobStorage.FLUSH_SECONDS, 20)


if __name__ == "__main__":
    unittest.main()
