"""storage.py without a database: the interface and its defaults, the file
backend (one JSON file per job), attachments as files, the people file, the
throttles, and job files written by older versions of the site."""

import json
import os
import time
import unittest
from unittest import mock

import helpers
from helpers import ANU, BEN, K, BoardCase, MinimalJobs, TempDirCase, job_record, jpeg, post, read_all
from helpers import OLD_BARE as BARE, OLD_FIRST as FIRST, OLD_SECOND as SECOND

from handyman_kochi import cache as cache_module
from handyman_kochi import storage
from handyman_kochi.board import Ranking, visitor_id
from handyman_kochi.cache import MemoryCache, SqliteCache
from handyman_kochi.storage import (CacheThrottle, FileJobStorage, FileProfileStorage, JobStorage, MediaFiles, MediaInUse, MediaStorage,
                     MemoryThrottle, ProfileStorage, StorageError, Throttle, make_job_storage, make_profiles, make_storage)

NOW = 1700000000


def comment(number):
    return {"id": "c%d" % number, "created": NOW + number, "name": "Cat", "text": "comment %d" % number}


class TheInterfaces(unittest.TestCase):
    def test_a_backend_must_implement_the_core(self):
        jobs, media, people, throttle = JobStorage(), MediaStorage(), ProfileStorage(), Throttle()
        for call in (jobs.list_jobs, jobs.count_jobs, lambda: jobs.get_job("x"), lambda: jobs.add_job({}),
                     lambda: jobs.delete_job("x"), jobs.attached_media, lambda: media.put("x", []),
                     lambda: media.reader("x"), lambda: media.exists("x"), lambda: media.delete("x"), media.entries,
                     lambda: media.sweep(set(), 1), people.all_profiles, lambda: people.add_activity([]),
                     lambda: people.remove_profiles([]), lambda: throttle.allow("k", 1, 1)):
            with self.assertRaises(NotImplementedError):
                call()
        self.assertIsNone(jobs.close())
        self.assertIsNone(people.close())
        self.assertTrue(people.ready())

    def test_unknown_backends_are_named(self):
        for make in (lambda: make_storage("redis", "/nowhere", {}), lambda: make_profiles("redis", "/nowhere", {})):
            with self.assertRaises(SystemExit) as stopped:
                make()
            self.assertIn("Unknown HANDYMAN_STORAGE 'redis'", str(stopped.exception))


class DefaultsOnTheSixCoreMethods(unittest.TestCase):
    """Everything added to JobStorage after its first six methods works on a
    backend that has only those six."""

    def setUp(self):
        self.jobs = MinimalJobs()
        for number in (1, 2, 3):
            self.jobs.add_job(job_record(number, NOW + number))
        self.ids = [job["id"] for job in reversed(self.jobs.list_jobs())]

    def test_bump(self):
        first = self.ids[0]
        self.assertEqual(self.jobs.bump(first, "views")["views"], 1)
        self.assertEqual(self.jobs.bump(first, "views", 4)["views"], 5)
        self.assertEqual(self.jobs.get_job(first)["views"], 5)
        self.assertEqual(self.jobs.get_job(self.ids[1]).get("views", 0), 0)
        self.assertIsNone(self.jobs.bump("1700000000000-ffffffff", "views"))

    def test_bump_stops_at_the_limit(self):
        first = self.ids[0]
        self.assertEqual(self.jobs.bump(first, "likes", 3, limit=5)["likes"], 3)
        self.assertEqual(self.jobs.bump(first, "likes", 3, limit=5)["likes"], 5)      # not 6
        stored = self.jobs.get_job(first)
        self.assertIs(self.jobs.bump(first, "likes", 1, limit=5), stored)             # left alone: nothing rewritten
        self.assertEqual(self.jobs.get_job(first)["likes"], 5)

    def test_comments_keep_the_newest(self):
        first = self.ids[0]
        for number in range(5):
            job = self.jobs.add_comment(first, comment(number), keep=3)
        self.assertEqual([c["text"] for c in job["comments"]], ["comment 2", "comment 3", "comment 4"])
        self.assertEqual(self.jobs.get_job(first)["comments"], job["comments"])
        self.assertIsNone(self.jobs.add_comment("1700000000000-ffffffff", comment(9), keep=3))
        self.assertEqual(self.jobs.count_jobs(), 3)

    def test_resolved(self):
        first = self.ids[0]
        self.assertEqual(self.jobs.set_resolved(first, NOW + 50)["resolved"], NOW + 50)
        self.assertEqual(self.jobs.get_job(first)["resolved"], NOW + 50)
        self.assertEqual(self.jobs.set_resolved(first, 0)["resolved"], 0)
        self.assertIsNone(self.jobs.set_resolved("1700000000000-ffffffff", NOW))

    def test_counters(self):
        first, second, third = self.ids
        self.jobs.bump(first, "views", 7)
        self.jobs.bump(second, "likes", 2)
        self.jobs.bump(second, "dislikes", 1)
        self.jobs.add_comment(third, comment(1), keep=10)
        self.jobs.set_resolved(third, NOW + 9)
        zero = {"views": 0, "likes": 0, "dislikes": 0, "comment_count": 0, "resolved": 0}
        self.assertEqual(self.jobs.counters(), {first: dict(zero, views=7), second: dict(zero, likes=2, dislikes=1),
                                                third: dict(zero, comment_count=1, resolved=NOW + 9)})

    def test_ranked_listing(self):
        first, second, third = self.ids
        self.assertEqual([job["id"] for job in self.jobs.list_ranked(Ranking())], [third, second, first])
        self.jobs.bump(first, "likes", 1)
        self.assertEqual([job["id"] for job in self.jobs.list_ranked(Ranking())], [first, third, second])

    def test_a_rewrite_keeps_the_job_s_attachments_its_own(self):
        with_photo = job_record(4, NOW + 4, media=[{"file": "0123456789abcdef01234567.jpg", "kind": "image"}])
        self.jobs.add_job(with_photo)
        self.jobs.bump(with_photo["id"], "views")
        self.jobs.add_comment(with_photo["id"], comment(1), keep=5)
        self.assertEqual(self.jobs.get_job(with_photo["id"])["media"], with_photo["media"])
        self.assertEqual(self.jobs.attached_media(), {"0123456789abcdef01234567.jpg"})


class FileJobs(TempDirCase):
    def setUp(self):
        TempDirCase.setUp(self)
        self.root = self.path("jobs")

    def open(self):
        jobs = FileJobStorage(self.root)
        self.addCleanup(jobs.close)
        return jobs

    def on_disk(self, job_id):
        with open(os.path.join(self.root, job_id + ".json"), encoding="utf-8") as handle:
            return json.load(handle)

    def test_one_json_file_per_job(self):
        jobs = self.open()
        records = [job_record(number, NOW + number, title="\u0d15\u0d4a\u0d1a\u0d4d\u0d1a\u0d3f %d" % number) for number in (1, 2, 3)]
        for record in records:
            jobs.add_job(record)
        self.assertEqual(sorted(os.listdir(self.root)), sorted(record["id"] + ".json" for record in records))
        for record in records:
            self.assertEqual(self.on_disk(record["id"]), record)
        self.assertEqual([job["id"] for job in jobs.list_jobs()], [record["id"] for record in reversed(records)])
        self.assertEqual((jobs.count_jobs(), jobs.get_job(records[0]["id"]), jobs.get_job("nope")), (3, records[0], None))

    def test_deleting_removes_the_file_and_frees_the_attachments(self):
        jobs = self.open()
        record = job_record(1, NOW, media=[{"file": "0123456789abcdef01234567.jpg", "kind": "image"}])
        jobs.add_job(record)
        with self.assertRaises(MediaInUse):
            jobs.add_job(job_record(2, NOW, media=[{"file": "0123456789abcdef01234567.jpg", "kind": "image"}]))
        self.assertEqual((jobs.count_jobs(), os.listdir(self.root)), (1, [record["id"] + ".json"]))   # the second left nothing
        self.assertEqual(jobs.attached_media(), {"0123456789abcdef01234567.jpg"})
        self.assertEqual(jobs.delete_job(record["id"]), record)
        self.assertIsNone(jobs.delete_job(record["id"]))
        self.assertEqual((os.listdir(self.root), jobs.attached_media(), jobs.list_jobs()), ([], set(), []))
        jobs.add_job(job_record(2, NOW, media=[{"file": "0123456789abcdef01234567.jpg", "kind": "image"}]))

    def test_a_write_replaces_the_file_whole_or_not_at_all(self):
        jobs = self.open()
        record = job_record(1, NOW)
        jobs.add_job(record)
        before = self.on_disk(record["id"])
        with mock.patch.object(storage.os, "replace", side_effect=OSError("disk trouble")):
            with self.assertRaises(StorageError):
                jobs.add_comment(record["id"], comment(1), keep=10)
        self.assertEqual(self.on_disk(record["id"]), before)     # the old file, complete
        # what could not be saved is not shown either, and the half-written copy is cleared away
        self.assertEqual(jobs.get_job(record["id"]).get("comments") or [], [])
        self.assertEqual(os.listdir(self.root), [record["id"] + ".json"])
        jobs.add_comment(record["id"], comment(2), keep=10)
        self.assertEqual([c["id"] for c in self.on_disk(record["id"])["comments"]], ["c2"])

    def test_a_half_written_copy_from_a_crash_is_cleared_away_at_the_next_start(self):
        jobs = self.open()
        record = job_record(1, NOW)
        jobs.add_job(record)
        with open(os.path.join(self.root, record["id"] + ".json.tmp-deadbeef"), "w") as handle:
            handle.write("{half")
        self.open()
        self.assertEqual(os.listdir(self.root), [record["id"] + ".json"])

    def test_ids_that_could_leave_the_folder_are_refused(self):
        jobs = self.open()
        for job_id in ("../escape", "a/b", "", "x" * 65, "..", "a.b"):
            with self.assertRaises(ValueError):
                jobs.add_job(dict(job_record(1, NOW), id=job_id))
        self.assertEqual((os.listdir(self.root), os.listdir(self.tmp)), ([], ["jobs"]))

    def test_a_click_is_not_a_disk_write(self):
        jobs = self.open()
        record = job_record(1, NOW)
        jobs.add_job(record)
        for _ in range(5):
            jobs.bump(record["id"], "views")
        jobs.bump(record["id"], "likes", 1, limit=3)
        self.assertEqual((jobs.get_job(record["id"])["views"], jobs.get_job(record["id"])["likes"]), (5, 1))   # at once, in memory
        self.assertNotIn("views", self.on_disk(record["id"]))                                                 # not yet on disk
        self.assertEqual(jobs.dirty, {record["id"]})
        jobs.flush()
        self.assertEqual((self.on_disk(record["id"])["views"], self.on_disk(record["id"])["likes"], jobs.dirty), (5, 1, set()))

    def test_a_counter_at_its_limit_is_not_changed_or_written(self):
        jobs = self.open()
        record = job_record(1, NOW)
        jobs.add_job(record)
        self.assertEqual(jobs.bump(record["id"], "likes", 5, limit=3)["likes"], 3)
        jobs.flush()
        self.assertEqual(jobs.bump(record["id"], "likes", 1, limit=3)["likes"], 3)
        self.assertEqual(jobs.dirty, set())
        self.assertIsNone(jobs.bump("nope", "likes"))

    def test_counters_are_written_at_shutdown(self):
        jobs = self.open()
        record = job_record(1, NOW)
        jobs.add_job(record)
        jobs.bump(record["id"], "dislikes", 2)
        jobs.close()
        self.assertEqual(self.on_disk(record["id"])["dislikes"], 2)
        self.assertEqual(self.open().get_job(record["id"])["dislikes"], 2)

    def test_a_comment_and_a_resolve_are_written_at_once_with_the_counters_so_far(self):
        jobs = self.open()
        record = job_record(1, NOW)
        jobs.add_job(record)
        jobs.bump(record["id"], "views", 3)
        jobs.add_comment(record["id"], comment(1), keep=2)
        self.assertEqual((self.on_disk(record["id"])["views"], len(self.on_disk(record["id"])["comments"]), jobs.dirty),
                         (3, 1, set()))
        jobs.bump(record["id"], "views")
        jobs.set_resolved(record["id"], NOW + 5)
        self.assertEqual((self.on_disk(record["id"])["views"], self.on_disk(record["id"])["resolved"]), (4, NOW + 5))
        for number in (2, 3):
            jobs.add_comment(record["id"], comment(number), keep=2)
        self.assertEqual([c["id"] for c in self.on_disk(record["id"])["comments"]], ["c2", "c3"])
        self.assertEqual((jobs.add_comment("nope", comment(1), 2), jobs.set_resolved("nope", 1)), (None, None))

    def test_a_reader_holding_the_old_comments_is_not_disturbed(self):
        jobs = self.open()
        record = job_record(1, NOW)
        jobs.add_job(record)
        held = jobs.add_comment(record["id"], comment(1), keep=5)["comments"]
        jobs.add_comment(record["id"], comment(2), keep=5)
        self.assertEqual(len(held), 1)

    def test_counters_that_could_not_be_written_are_kept_for_the_next_try(self):
        jobs = self.open()
        record = job_record(1, NOW)
        jobs.add_job(record)
        jobs.bump(record["id"], "views", 3)
        with mock.patch.object(jobs, "_write", side_effect=OSError("disk full")):
            jobs.flush()
        self.assertEqual(jobs.dirty, {record["id"]})
        self.assertIn("could not save job", self.logged())
        jobs.flush()
        self.assertEqual((self.on_disk(record["id"])["views"], jobs.dirty), (3, set()))

    def test_a_job_deleted_before_the_flush_is_not_written_back(self):
        jobs = self.open()
        record = job_record(1, NOW)
        jobs.add_job(record)
        jobs.bump(record["id"], "views")
        jobs.delete_job(record["id"])
        jobs.flush()
        self.assertEqual(os.listdir(self.root), [])

    def test_everything_is_there_after_a_restart(self):
        jobs = self.open()
        records = [job_record(number, NOW + number, media=[{"file": "%024x.jpg" % number, "kind": "image"}]) for number in (1, 2)]
        for record in records:
            jobs.add_job(record)
        jobs.bump(records[0]["id"], "likes", 4)
        jobs.add_comment(records[1]["id"], comment(1), keep=5)
        jobs.set_resolved(records[1]["id"], NOW + 77)
        jobs.close()
        again = self.open()
        self.assertEqual([job["id"] for job in again.list_jobs()], [records[1]["id"], records[0]["id"]])
        self.assertEqual(again.get_job(records[0]["id"])["likes"], 4)
        self.assertEqual((again.get_job(records[1]["id"])["comments"], again.get_job(records[1]["id"])["resolved"]),
                         ([comment(1)], NOW + 77))
        self.assertEqual(again.attached_media(), {"%024x.jpg" % 1, "%024x.jpg" % 2})
        with self.assertRaises(MediaInUse):
            again.add_job(job_record(3, NOW, media=[{"file": "%024x.jpg" % 1, "kind": "image"}]))

    def test_a_file_that_cannot_be_read_is_skipped_and_the_rest_load(self):
        good = job_record(1, NOW)
        os.makedirs(self.root)
        files = {
            good["id"] + ".json": json.dumps(good),
            "1700000000002-00000002.json": "{ this is not json",
            "1700000000003-00000003.json": "",
            "1700000000004-00000004.json": json.dumps(dict(job_record(9, NOW), id="1700000000009-00000009")),   # wrong name
            "1700000000005-00000005.json": json.dumps([1, 2, 3]),
            "1700000000006-00000006.json": json.dumps({"title": "no id"}),
            "1700000000007-00000007.json": json.dumps({"id": 1700000000007}),
            "1700000000008-00000008.json": "\xff\xfe not utf-8",
        }
        for name, content in files.items():
            with open(os.path.join(self.root, name), "w", encoding="latin-1") as handle:
                handle.write(content)
        jobs = self.open()
        self.assertEqual([job["id"] for job in jobs.list_jobs()], [good["id"]])
        self.assertEqual(self.logged().count("skipping unreadable job file"), 7)
        self.assertEqual(sorted(os.listdir(self.root)), sorted(files))   # nothing is deleted: a person may want to look

    def test_leftovers_of_interrupted_writes_are_cleared_and_other_files_left_alone(self):
        os.makedirs(self.root)
        for name in ("1700000000001-00000001.json.tmp-deadbeef", "notes.txt", "README"):
            with open(os.path.join(self.root, name), "w") as handle:
                handle.write("x")
        jobs = self.open()
        self.assertEqual((jobs.list_jobs(), sorted(os.listdir(self.root))), ([], ["README", "notes.txt"]))

    def test_the_folder_is_made_when_missing(self):
        self.root = self.path("deep", "down", "jobs")
        self.assertEqual(self.open().count_jobs(), 0)
        self.assertTrue(os.path.isdir(self.root))

    def test_disk_trouble_is_reported_as_a_storage_error(self):
        # BUG (storage.FileJobStorage.add_job / add_comment / set_resolved, and
        # MediaFiles.put): when the disk cannot be written (full, read-only)
        # the file backend lets the raw OSError through. StorageError is
        # documented as "the storage backend could not do its job (database
        # down, disk full)", and server.py answers only StorageError with its
        # 503 "The board can't reach its storage right now"; an OSError is
        # caught nowhere, so the request ends with a traceback in the log and
        # a closed connection instead of an answer. The database backend
        # wraps its errors correctly.
        # Input: add_job while writing fails with OSError(ENOSPC).
        # Expected: StorageError. Actual: OSError.
        jobs = self.open()
        with mock.patch.object(storage.os, "replace", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(StorageError):
                jobs.add_job(job_record(1, NOW))


class FilesOfAttachments(TempDirCase):
    def setUp(self):
        TempDirCase.setUp(self)
        self.media = MediaFiles(self.path("uploads"))

    def test_save_read_delete(self):
        body = jpeg(100 * K, b"0123456789")
        name = self.media.save("jpg", [body[:70000], body[70000:]])
        self.assertRegex(name, r"^[0-9a-f]{24}\.jpg$")
        self.assertNotEqual(name, self.media.save("jpg", [body]))
        self.assertTrue(self.media.exists(name))
        reader = self.media.reader(name)
        try:
            self.assertEqual((reader.size, reader.read(0, reader.size), reader.read(99990, 100), reader.read(5, 3)),
                             (len(body), body, body[99990:100090], body[5:8]))
        finally:
            reader.close()
        self.media.delete(name)
        self.media.delete(name)   # twice is fine
        self.assertEqual((self.media.exists(name), self.media.reader(name), self.media.open(name)), (False, None, None))

    def test_entries(self):
        self.assertEqual(self.media.entries(), [])
        names = [self.media.put("%024x.jpg" % number, [b"x" * (100 * number)]) for number in (1, 2)]
        before = time.time()
        self.assertEqual(sorted((name, size) for name, size, _ in self.media.entries()), [(names[0], 100), (names[1], 200)])
        for _, _, stored in self.media.entries():
            self.assertLess(abs(stored - before), 60)
        self.assertEqual(MediaFiles(self.path("uploads")).entries().__len__(), 2)   # the folder, not the object, holds them

    def test_an_upload_that_breaks_off_leaves_nothing(self):
        def broken():
            yield b"first part"
            raise ConnectionResetError("upload interrupted")
        with self.assertRaises(ConnectionResetError):
            self.media.save("jpg", broken())
        self.assertEqual((os.listdir(self.media.root), self.media.entries()), ([], []))

    def test_a_half_written_file_is_never_counted_or_served_as_an_attachment(self):
        with open(os.path.join(self.media.root, ".tmp-0123456789abcdef01234567.jpg"), "wb") as handle:
            handle.write(b"half")
        self.assertEqual(self.media.entries(), [])

    def test_sweep_deletes_what_is_old_and_not_kept(self):
        old_kept, old_stray, new_stray = [self.media.put("%024x.jpg" % number, [b"x"]) for number in (1, 2, 3)]
        two_hours_ago = time.time() - 7200
        for name in (old_kept, old_stray):
            os.utime(os.path.join(self.media.root, name), (two_hours_ago, two_hours_ago))
        self.media.sweep({old_kept}, 3600)
        self.assertEqual(sorted(name for name, _, _ in self.media.entries()), sorted([old_kept, new_stray]))
        MediaFiles(self.path("uploads")).sweep(set(), -1)
        self.assertEqual(self.media.entries(), [])


class PeopleFile(TempDirCase):
    def open(self):
        return FileProfileStorage(self.path("data", "profiles.json"))

    def test_activity_adds_up(self):
        people = self.open()
        self.assertEqual(people.all_profiles(), [])
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW), ("ben", "", {"likes": 1, "dislikes": 2}, NOW + 5)])
        people.add_activity([("anu", "", {"comments": 2, "posts": 1}, NOW + 9), ("anu", "", {"likes": 1}, NOW + 3)])
        by_id = dict((record["id"], record) for record in people.all_profiles())
        self.assertEqual(by_id["anu"], {"id": "anu", "name": "Anu", "posts": 2, "comments": 2, "likes": 1, "dislikes": 0,
                                        "first_seen": NOW, "last_seen": NOW + 9})
        self.assertEqual(by_id["ben"], {"id": "ben", "name": "", "posts": 0, "comments": 0, "likes": 1, "dislikes": 2,
                                        "first_seen": NOW + 5, "last_seen": NOW + 5})

    def test_a_new_name_replaces_the_old_and_no_name_keeps_it(self):
        people = self.open()
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW)])
        people.add_activity([("anu", "", {"posts": 1}, NOW)])
        self.assertEqual(people.all_profiles()[0]["name"], "Anu")
        people.add_activity([("anu", "Anu Mathew", {"posts": 1}, NOW)])
        self.assertEqual(people.all_profiles()[0]["name"], "Anu Mathew")

    def test_it_is_all_there_after_a_restart_and_forgetting_is_kept_too(self):
        people = self.open()
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW), ("ben", "Ben", {"likes": 1}, NOW)])
        self.assertEqual(sorted(record["id"] for record in self.open().all_profiles()), ["anu", "ben"])
        people.remove_profiles(["ben", "nobody"])
        self.assertEqual([record["id"] for record in self.open().all_profiles()], ["anu"])
        self.assertEqual(os.listdir(self.path("data")), ["profiles.json"])   # written whole, nothing left beside it

    def test_a_damaged_file_starts_with_nobody(self):
        os.makedirs(self.path("data"))
        for content in ("{ not json", "[1, 2, 3]", '"text"', ""):
            with open(self.path("data", "profiles.json"), "w") as handle:
                handle.write(content)
            self.assertEqual(self.open().all_profiles(), [], content)
        self.assertIn("starting with no people", self.logged())
        with open(self.path("data", "profiles.json"), "w") as handle:
            json.dump({"anu": {"posts": 2}, "broken": "not a record", "5": {"likes": 1}}, handle)
        self.assertEqual(sorted(record["id"] for record in self.open().all_profiles()), ["5", "anu"])

    def test_a_disk_that_cannot_be_written_is_a_storage_error(self):
        people = self.open()
        with mock.patch.object(storage.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(StorageError):
                people.add_activity([("anu", "Anu", {"posts": 1}, NOW)])
        self.assertEqual(os.listdir(self.path("data")), [])   # no half-written file left


class Throttles(TempDirCase):
    """Both kinds answer the same; the cache one is shared between workers."""

    def kinds(self):
        return [("memory", MemoryThrottle(), storage), ("cache, in memory", CacheThrottle(MemoryCache()), cache_module),
                ("cache, shared file", CacheThrottle(SqliteCache(self.path("cache.sqlite3"))), cache_module)]

    def test_so_many_and_no_more_within_the_window(self):
        for name, throttle, _ in self.kinds():
            self.assertEqual([throttle.allow("post:anu", 3, 3600) for _ in range(5)], [True, True, True, False, False], name)
            self.assertTrue(throttle.allow("post:ben", 3, 3600), name)         # each key has its own count
            self.assertTrue(throttle.allow("comment:anu", 1, 3600), name)
            self.assertFalse(throttle.allow("comment:anu", 1, 3600), name)

    def test_allowed_again_when_the_window_has_passed(self):
        for name, throttle, module in self.kinds():
            clock = helpers.Clock()
            with mock.patch.object(module, "time", clock):
                self.assertEqual([throttle.allow("k", 2, 60) for _ in range(3)], [True, True, False], name)
                clock.advance(59)
                self.assertFalse(throttle.allow("k", 2, 60), name)
                clock.advance(2)
                self.assertTrue(throttle.allow("k", 2, 60), name)

    def test_the_cache_window_starts_at_the_first_event_and_is_not_extended(self):
        clock = helpers.Clock()
        with mock.patch.object(cache_module, "time", clock):
            throttle = CacheThrottle(MemoryCache())
            self.assertTrue(throttle.allow("k", 1, 60))
            for _ in range(5):
                clock.advance(11)
                self.assertFalse(throttle.allow("k", 1, 60))     # trying again does not push the end back
            clock.advance(6)
            self.assertTrue(throttle.allow("k", 1, 60))

    def test_one_limit_for_every_process_sharing_the_cache(self):
        one = CacheThrottle(SqliteCache(self.path("cache.sqlite3")))
        other = CacheThrottle(SqliteCache(self.path("cache.sqlite3")))
        self.assertEqual([one.allow("vote", 1, 3600), other.allow("vote", 1, 3600), one.allow("vote", 1, 3600)],
                         [True, False, False])

    def test_the_memory_throttle_forgets_what_is_over(self):
        clock = helpers.Clock()
        with mock.patch.object(storage, "time", clock):
            throttle = MemoryThrottle()
            for number in range(4001):
                throttle.allow("visitor%d" % number, 1, 60)
            self.assertEqual(len(throttle.hits), 4001)
            clock.advance(120)
            throttle.allow("one more", 1, 60)
            self.assertEqual(list(throttle.hits), ["one more"])


# ---- job files written by older versions of the site ----------------------------

class JobFilesFromOlderVersions(BoardCase):
    """Rule 1: a job file written by any earlier version must still load and display."""

    KIND = "file"

    def setUp(self):
        BoardCase.setUp(self)
        helpers.write_old_job_files(self.data_dir)

    def test_they_load_and_display(self):
        board = self.board()
        listed = dict((job["title"], job) for job in board.list_jobs(ANU))
        self.assertEqual(sorted(listed), ["Bare", "Old gate", "Old tap <b>"])
        first = listed["Old tap <b>"]
        self.assertEqual((first["views"], first["likes"], first["dislikes"], first["comment_count"], first["resolved"],
                          first["mine"], first["budget"], first["contact"], first["description"], first["area"]),
                         (0, 0, 0, 0, 0, False, None, "call after 6pm, ask for Anu", "", ""))
        second = board.get_job(SECOND["id"])
        self.assertEqual((second["views"], second["likes"], second["dislikes"], second["comment_count"], second["budget"],
                          second["contact"], second["comments"]), (9, 2, 1, 1, 1500, "", SECOND["comments"]))
        bare = board.get_job(BARE["id"])
        self.assertEqual((bare["title"], bare["media"], bare["comments"], bare["views"], bare["resolved"]), ("Bare", [], [], 0, 0))
        self.assertEqual([job["title"] for job in board.list_jobs()], ["Old gate", "Old tap <b>", "Bare"])
        self.assertEqual(board.health()["jobs"], 3)

    def test_nothing_of_the_old_removal_token_is_sent_out(self):
        board = self.board()
        sent = json.dumps([board.list_jobs(), board.get_job(SECOND["id"]), board.list_people()])
        self.assertNotIn("delete_hash", sent)
        self.assertNotIn(SECOND["delete_hash"], sent)

    def test_their_attachments_are_served_and_not_swept(self):
        board = self.board()   # sweeps at start: the photo is years old, and attached
        self.assertEqual(read_all(board, "aaaaaaaaaaaaaaaaaaaaaaaa.jpg"), (jpeg(5000), "image/jpeg", 5000))
        self.assertEqual(self.refused(400, board.create_job, helpers.a_post(media=["aaaaaaaaaaaaaaaaaaaaaaaa.jpg"]), "c", ANU),
                         "An attachment has expired. Please add it again.")

    def test_they_can_be_liked_and_commented_on_and_the_file_keeps_its_old_fields(self):
        board = self.board()
        self.assertEqual(board.react(FIRST["id"], "like", "fan")[0]["likes"], 1)
        self.assertEqual(board.react(BARE["id"], "view", "fan")[0]["views"], 1)
        shown, _ = board.comment(SECOND["id"], {"text": "I can paint it"}, "c", ANU)
        self.assertEqual([c["text"] for c in shown["comments"]], ["Still needed?", "I can paint it"])
        board.close()
        with open(os.path.join(self.data_dir, "jobs", SECOND["id"] + ".json"), encoding="utf-8") as handle:
            rewritten = json.load(handle)
        self.assertEqual(rewritten["delete_hash"], SECOND["delete_hash"])
        self.assertEqual(dict(rewritten, comments=SECOND["comments"]), SECOND)
        with open(os.path.join(self.data_dir, "jobs", FIRST["id"] + ".json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), dict(FIRST, likes=1))

    def test_they_cannot_be_removed_or_resolved_through_the_site(self):
        board = self.board()
        for record in (FIRST, SECOND, BARE):
            for visitor in (ANU, "", SECOND["delete_hash"]):
                self.assertIn("posted before removal was possible", self.refused(403, board.remove_job, record["id"], visitor))
                self.assertIn("cannot be marked resolved", self.refused(403, board.resolve_job, record["id"], visitor, "c"))
        self.assertEqual(board.health()["jobs"], 3)

    def test_they_make_nobody_in_the_list_of_people(self):
        self.assertEqual(self.board().list_people(ANU), {"people": [], "you": None, "total": 0})

    def test_they_roll_off_like_any_other_with_their_attachments(self):
        board = self.board(max_jobs=3)
        post(board, "New job")
        self.assertEqual(sorted(job["title"] for job in board.list_jobs()), ["New job", "Old gate", "Old tap <b>"])
        post(board, "Newer job")
        self.assertEqual(sorted(job["title"] for job in board.list_jobs()), ["New job", "Newer job", "Old gate"])
        self.assertFalse(os.path.exists(os.path.join(self.data_dir, "uploads", "aaaaaaaaaaaaaaaaaaaaaaaa.jpg")))
        self.assertEqual(len(os.listdir(os.path.join(self.data_dir, "jobs"))), 3)

    def test_new_jobs_beside_them_have_owners(self):
        board = self.restarted(self.board())
        job = post(board, "New job", visitor=BEN)
        self.assertEqual([(j["title"], j["mine"]) for j in board.list_jobs(BEN)],
                         [("New job", True), ("Old gate", False), ("Old tap <b>", False), ("Bare", False)])
        with open(os.path.join(self.data_dir, "jobs", job["id"] + ".json"), encoding="utf-8") as handle:
            stored = json.load(handle)
        self.assertEqual(stored["owner"], visitor_id(BEN))    # the hash, never the key
        self.assertNotIn(BEN, json.dumps(stored))


class TheFileBackendAsBuilt(TempDirCase):
    def test_where_things_go(self):
        jobs, media = make_storage("file", self.path("data"), {})
        self.addCleanup(jobs.close)
        self.assertIsInstance(jobs, FileJobStorage)
        self.assertIsInstance(media, MediaFiles)
        self.assertEqual((jobs.root, media.root), (self.path("data", "jobs"), self.path("data", "uploads")))
        self.assertEqual(sorted(os.listdir(self.path("data"))), ["jobs", "uploads"])
        people = make_profiles("file", self.path("data"), {})
        people.add_activity([("anu", "Anu", {"posts": 1}, NOW)])
        people.close()
        self.assertEqual(sorted(os.listdir(self.path("data"))), ["jobs", "profiles.json", "uploads"])
        older = make_job_storage("file", self.path("data"))    # kept for code from before attachments had an interface
        self.addCleanup(older.close)
        self.assertIsInstance(older, FileJobStorage)


if __name__ == "__main__":
    unittest.main()
