"""What the tests share: where the code is, throwaway folders, sample files,
a board on any backend, and a real server in its own process.

Run everything from the top of the repository with:

    python3 -m unittest discover -s tests -v

Standard library only. The two things the tests can use beyond it are the
optional packages behind the word filter and behind sealed accounts
(requirements.txt): the tests that need one are skipped where it is not
installed. Nothing here may be
imported by the site, and nothing in this folder is part of it: the updater
of a machine set up with deploy/ copies only the Python files at the top
level of the repository and of the package, and the package is all that
Vercel, where the live site is, is told to run.
"""

import atexit
import http.client
import io
import itertools
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)   # the project's modules live at the top level

from handyman_kochi import validation   # noqa: E402  (after the path is set)
from handyman_kochi.board import Board, BoardError, Settings   # noqa: E402
from handyman_kochi.cache import MemoryCache   # noqa: E402
from handyman_kochi.storage import (CacheThrottle, CachedProfileStorage, CachedUserStorage, FileProfileStorage, FileUserStorage,   # noqa: E402
                     JobStorage, MediaFiles, Seals, make_throttle, make_users,
                     MediaInUse, make_profiles, make_storage, seal_cipher)

# For tests of the word filter. Its package is optional, and without it there is nothing to test.
needs_word_filter = unittest.skipUnless(
    validation.ready(), "the word filter's package is not installed: python3 -m pip install -r requirements.txt")

# For tests of accounts kept sealed. The package that seals them is optional too, and is asked
# for only by a site that was given a secret; what such a site does without it is tested everywhere.
needs_cipher = unittest.skipUnless(
    seal_cipher() is not None, "the cryptography package is not installed: python3 -m pip install -r requirements.txt")

K = 1024
TOP_LEVEL_PYTHON = sorted(name for name in os.listdir(ROOT) if name.endswith(".py"))   # the two launchers
PACKAGE = "handyman_kochi"                                                              # where the site itself is
PACKAGE_PYTHON = sorted(os.path.join(PACKAGE, name) for name in os.listdir(os.path.join(ROOT, PACKAGE)) if name.endswith(".py"))

# Private keys three different browsers might have made for themselves.
ANU = "anu-" + "A" * 28
BEN = "ben-" + "B" * 28
CAT = "cat-" + "C" * 28
PHONE = "9847012345"           # a contact: ten digits and nothing else
SCRIPT = "<script>alert(1)</script>"

# Background keepers of the caches wake this often; far longer than a test
# run, so nothing happens behind a test's back. Tests call flush() and
# refresh() themselves.
QUIET_ENV = {"HANDYMAN_CACHE_REFRESH_SECONDS": "3600", "HANDYMAN_CACHE_FLUSH_SECONDS": "3600"}

# Every server the tests start is given this, and /api/health gives its full
# report only to a request that sends it back. HEALTH is that header, for
# the tests that read the report's details.
HEALTH_TOKEN = "made-up-health-token-for-these-tests"
HEALTH = {"X-Health-Token": HEALTH_TOKEN}


# ---- sample files, recognisable by their first bytes --------------------------

def filled(head, nbytes, fill=b"x"):
    return (head + fill * (nbytes // len(fill) + 1))[:max(nbytes, len(head))]


def jpeg(nbytes=2000, fill=b"x"):
    return filled(b"\xff\xd8\xff\xe0", nbytes, fill)


def png(nbytes=2000):
    return filled(b"\x89PNG\r\n\x1a\n", nbytes)


def wav(nbytes=2000):
    """Uncompressed audio: very compressible, like real silence."""
    return filled(b"RIFF\x00\x00\x00\x00WAVEfmt ", nbytes, b"\x00\x01\x02\x03")


def noise(nbytes, seed=7):
    """Bytes that do not compress, the same on every run."""
    import random
    return random.Random(seed).getrandbits(8 * nbytes).to_bytes(nbytes, "big")


def photo(nbytes=2000, seed=7):
    """A JPEG that does not compress, like a real photo."""
    return b"\xff\xd8\xff\xe0" + noise(nbytes - 4, seed)


SAMPLES = {   # extension -> first bytes sniff() must recognise
    "jpg": b"\xff\xd8\xff\xe0\x00\x10JFIF",
    "png": b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
    "gif": b"GIF89a\x01\x00\x01\x00",
    "webp": b"RIFF\x24\x00\x00\x00WEBPVP8 ",
    "wav": b"RIFF\x24\x00\x00\x00WAVEfmt ",
    "ogg": b"OggS\x00\x02\x00\x00",
    "webm": b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81",
    "flac": b"fLaC\x00\x00\x00\x22",
    "m4a": b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00",
    "mp3": b"ID3\x04\x00\x00\x00\x00\x00\x00",
    "aac": b"\xff\xf1\x50\x80\x00\x1f\xfc",
}


# ---- time ---------------------------------------------------------------------

_last_tick = [0]


def tick():
    """Wait until the millisecond of the last job posted is over. Job ids
    start with the millisecond they were made in, so this is what makes
    "posted later" mean "sorts later"."""
    while int(time.time() * 1000) <= _last_tick[0]:
        time.sleep(0.0005)


class Clock(object):
    """Stands in for the `time` module inside one project module, so a test
    can let an hour or a day pass without waiting for it:

        with mock.patch.object(cache, "time", clock): ...
    """

    def __init__(self, now=None):
        self.now = time.time() if now is None else now

    def time(self):
        return self.now

    def sleep(self, seconds):
        time.sleep(seconds)

    def advance(self, seconds):
        self.now += seconds


# ---- test cases ---------------------------------------------------------------

class TempDirCase(unittest.TestCase):
    """A test with a folder of its own that is gone afterwards, and with
    what the code logs (it logs to standard error) kept out of the report
    and available as self.logged()."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hk-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._stderr, sys.stderr = sys.stderr, io.StringIO()
        self.addCleanup(self._restore_stderr)

    def _restore_stderr(self):
        sys.stderr = self._stderr

    def logged(self):
        return sys.stderr.getvalue()

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)

    def refused(self, status, call, *args, **kwargs):
        """Assert the board refuses with this status; return the message."""
        with self.assertRaises(BoardError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.status, status, caught.exception.message)
        return caught.exception.message


class MinimalJobs(JobStorage):
    """The least a job backend may be: the six core methods and nothing
    else. Everything added to the interface later must work on top of it."""

    def __init__(self):
        self.stored = {}

    def list_jobs(self):
        return sorted(self.stored.values(), key=lambda job: job["id"], reverse=True)

    def count_jobs(self):
        return len(self.stored)

    def get_job(self, job_id):
        return self.stored.get(job_id)

    def add_job(self, job):
        names = set(item["file"] for item in job.get("media") or [])
        if names & self.attached_media():
            raise MediaInUse()
        self.stored[job["id"]] = job

    def delete_job(self, job_id):
        return self.stored.pop(job_id, None)

    def attached_media(self):
        return set(item["file"] for job in self.stored.values() for item in job.get("media") or [])


class TightSettings(Settings):
    """Settings with a small budget for uploads not yet attached to a job.
    (In Settings it is derived, and never below 100 MB.)"""
    max_pending_bytes = 700 * K


class BoardCase(TempDirCase):
    """A test that needs a board. KIND picks what it stands on."""

    KIND = "file"   # "file", "sqlite", or "minimal" (see MinimalJobs)

    def setUp(self):
        TempDirCase.setUp(self)
        self.data_dir = self.path("data")
        self._minimal = None

    def storage(self, data_dir=None, cache=None, **env):
        """(jobs, media) as the site would build them for KIND."""
        data_dir = data_dir or self.data_dir
        if self.KIND == "minimal":
            if self._minimal is None:
                self._minimal = MinimalJobs()
            return self._minimal, MediaFiles(os.path.join(data_dir, "uploads"))
        return make_storage(self.KIND, data_dir, env=dict(QUIET_ENV, **env), cache=cache)

    def people_storage(self, jobs, keep, data_dir=None):
        data_dir = data_dir or self.data_dir
        if self.KIND == "minimal":
            return CachedProfileStorage(FileProfileStorage(os.path.join(data_dir, "profiles.json")), keep=keep,
                                        flush_seconds=3600, refresh_seconds=3600)
        return make_profiles(self.KIND, data_dir, env=dict(QUIET_ENV), jobs=jobs, keep=keep)

    def board(self, data_dir=None, cache=None, people=True, settings=None, about_file=None, **limits):
        """A board over KIND, closed again when the test ends. Each board has
        its own memory of who did what, as each start of the site does,
        unless it is given a `cache` to share with another."""
        settings = settings or Settings(**limits)
        jobs, media = self.storage(data_dir, cache)
        profiles = self.people_storage(jobs, settings.max_profiles, data_dir) if people else None
        board = Board(jobs, media, CacheThrottle(cache or MemoryCache()), settings, about_file=about_file,
                      storage_kind=self.KIND, profiles=profiles)
        self.addCleanup(board.close)
        return board

    def restarted(self, board, **kwargs):
        """Stop the site and start it again on the same data."""
        board.close()
        return self.board(**kwargs)


NUMBER = "910000000001"            # the board's own WhatsApp number in the tests
ANU_WA, ANU_PHONE = "IN.1111", "919847012345"   # who WhatsApp says Anu is


class AccountCase(BoardCase):
    """A board on which people can sign in."""

    def board(self, cache=None, number=NUMBER, accounts=True, data_dir=None, env=None, **limits):
        # Most of these tests are about accounts, not about who has to sign
        # in, so their board lets anyone post unless the test says otherwise.
        limits.setdefault("require_sign_in", False)
        settings = Settings(whatsapp_number=number, **limits)
        cache = cache or MemoryCache()
        data_dir = data_dir or self.data_dir
        env = dict(QUIET_ENV, **(env or {}))   # what the site is started with: a test may give it HANDYMAN_SECRET
        jobs, media = self.storage(data_dir, cache)
        if not accounts:
            users = None
        elif self.KIND == "minimal":
            users = CachedUserStorage(FileUserStorage(os.path.join(data_dir, "users.json")), cache=cache,
                                      keep=settings.max_users, browsers_each=settings.browsers_per_user,
                                      seals=Seals.from_env(env))
        else:
            users = make_users(self.KIND, data_dir, env=env, jobs=jobs, cache=cache,
                               keep=settings.max_users, browsers_each=settings.browsers_per_user)
        board = Board(jobs, media, make_throttle(cache, env), settings, storage_kind=self.KIND,
                      profiles=self.people_storage(jobs, settings.max_profiles, data_dir), users=users, cache=cache)
        self.addCleanup(board.close)
        return board


def message(code):
    return "Sign me in to Handyman Kochi. My code is %s" % code


_clients = iter(range(1, 1000000))


def sign_in(board, visitor, wa=ANU_WA, phone=ANU_PHONE, name="Anu Varghese", client=None):
    """Do what a visitor does: ask for a code, send it from WhatsApp. Returns the answer they get there.
    Each call comes from an address of its own, so the limit on codes an hour is not what is being tested."""
    code = board.start_sign_in(visitor, client or "client-%d" % next(_clients))["code"]
    return board.whatsapp_message(wa, phone, name, message(code))


def upload(board, body, client="uploader", visitor=""):
    """Send a file the way server.py does: first bytes, then the chunks."""
    extension = board.begin_upload(body[:64], len(body), client, visitor)
    chunks = [body[start:start + 65536] for start in range(0, len(body), 65536)]
    return board.save_upload(extension, chunks, len(body))


def a_post(title="Kitchen tap is leaking", **fields):
    """What a visitor sends to post a job: the five things a post needs,
    unless `fields` say otherwise (None leaves a field out)."""
    data = dict({"title": title, "description": "It drips all night.", "area": "Kaloor", "budget": 500,
                 "contact": PHONE}, **fields)
    return dict((key, value) for key, value in data.items() if value is not None)


def post(board, title="Kitchen tap is leaking", client="poster", visitor=ANU, **fields):
    """Post a valid job (see a_post) in a millisecond of its own."""
    tick()
    job = board.create_job(a_post(title, **fields), client, visitor)
    _last_tick[0] = max(_last_tick[0], int(job["id"][:13]))
    return job


def read_all(board, name):
    """An attachment's bytes, as server.py would send them."""
    reader, content_type = board.open_media(name)
    try:
        pieces, offset = [], 0
        while offset < reader.size:
            piece = reader.read(offset, 100000)
            if not piece:
                break
            pieces.append(piece)
            offset += len(piece)
        return b"".join(pieces), content_type, reader.size
    finally:
        reader.close()


def job_record(number, created, **fields):
    """A stored job as a backend sees it, with an id the board accepts."""
    job = {"id": "%013d-%08x" % (created * 1000 + number, number), "created": created, "title": "Job %d" % number,
           "description": "", "category": "other", "area": "", "contact_name": "", "contact": "9847012345",
           "budget": None, "media": []}
    job.update(fields)
    return job


def varied_jobs(now):
    """Stored jobs of different ages and with different engagement, for
    checking that an order is the one the formula gives."""
    hour = 3600

    def comments(count):
        return [{"id": "c%d" % number, "created": now, "name": "", "text": "x"} for number in range(count)]
    return [
        job_record(1, now - 30 * hour, views=40, likes=12, comments=comments(6)),
        job_record(2, now - 26 * hour, views=3),
        job_record(3, now - 20 * hour, likes=101, dislikes=101),
        job_record(4, now - 13 * hour, views=1),
        job_record(5, now - 12 * hour, dislikes=90),
        job_record(6, now - 7 * hour, comments=comments(1)),
        job_record(7, now - 6 * hour, views=2, likes=1),
        job_record(8, now - 1 * hour),
        job_record(9, now, dislikes=5),
        job_record(10, now - 200 * hour, views=100000, likes=101),   # age wins in the end, whatever the clicks
    ]


# ---- job files written by older versions of the site ----------------------------

# The first version: no engagement, no owner, a contact in any form or none.
OLD_FIRST = {"id": "1600000000000-000000aa", "created": 1600000000, "title": "Old tap <b>", "description": "",
             "category": "plumbing", "area": "", "contact_name": "", "contact": "call after 6pm, ask for Anu",
             "budget": None, "media": [{"file": "aaaaaaaaaaaaaaaaaaaaaaaa.jpg", "kind": "image"}]}
# When posts could be removed with a token: a delete_hash, and counters.
OLD_SECOND = {"id": "1650000000000-000000bb", "created": 1650000000, "title": "Old gate", "description": "Needs paint",
              "category": "painting", "area": "Fort Kochi", "contact_name": "Ben", "contact": "", "budget": 1500,
              "media": [], "delete_hash": "5e884898da28047151d0e56f8dc6292773603d0d6aabbdd62a11ef721d1542d8",
              "views": 9, "likes": 2, "dislikes": 1,
              "comments": [{"id": "old1", "created": 1650000100, "name": "Cat", "text": "Still needed?"}]}
# A record with as little as a job file ever had.
OLD_BARE = {"id": "1550000000000-000000cc", "created": 1550000000, "title": "Bare"}
OLD_PHOTO = "aaaaaaaaaaaaaaaaaaaaaaaa.jpg"


def write_old_job_files(data_dir):
    """Fill a data folder the way older versions of the site left it."""
    os.makedirs(os.path.join(data_dir, "jobs"))
    os.makedirs(os.path.join(data_dir, "uploads"))
    for record in (OLD_FIRST, OLD_SECOND, OLD_BARE):
        with open(os.path.join(data_dir, "jobs", record["id"] + ".json"), "w", encoding="utf-8") as handle:
            json.dump(record, handle)
    photo_path = os.path.join(data_dir, "uploads", OLD_PHOTO)
    with open(photo_path, "wb") as handle:
        handle.write(jpeg(5000))
    os.utime(photo_path, (1600000000, 1600000000))   # as old as its job


# ---- a real server, in a process of its own ------------------------------------

_started = []   # every server process started, so none can be left behind


def _stop_leftovers():
    for process in _started:
        if process.poll() is None:
            process.kill()
            process.wait()


atexit.register(_stop_leftovers)


def clean_environment(**settings):
    """This process's environment without anything that configures the site."""
    env = dict((key, value) for key, value in os.environ.items()
               if not key.startswith("HANDYMAN_") and key != "PORT")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(settings)
    return env


def free_port():
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]
    finally:
        probe.close()


class Reply(object):
    """One HTTP response, read to the end."""

    def __init__(self, response):
        self.status = response.status
        self.headers = dict((key.lower(), value) for key, value in response.getheaders())
        self.body = response.read()

    def json(self):
        return json.loads(self.body.decode("utf-8"))

    def header(self, name):
        return self.headers.get(name.lower())


class Site(object):
    """server.py running as the site does, on a free local port.

        site = Site(data_dir, storage="sqlite", HANDYMAN_WORKERS="3")
        site.start()
        ...
        code = site.stop()

    Requests come from 127.0.0.1, which the server treats as a reverse proxy
    on the same machine: it takes the visitor's address from X-Forwarded-For.
    `client=` sets that header, so a test can be several visitors.
    """

    def __init__(self, data_dir, storage="file", **env):
        self.data_dir = data_dir
        self.port = None
        self.process = None
        self.log_path = data_dir.rstrip(os.sep) + ".log"   # beside the data, in the test's own folder
        self.settings = dict({"HANDYMAN_STORAGE": storage, "HANDYMAN_HEALTH_TOKEN": HEALTH_TOKEN}, **env)
        self.command = [sys.executable, "-B", os.path.join(ROOT, "server.py")]   # how a host set up with deploy/ starts it

    def start(self, wait=True):
        os.makedirs(self.data_dir, exist_ok=True)
        self.port = free_port()
        env = clean_environment(HANDYMAN_HOST="127.0.0.1", HANDYMAN_PORT=str(self.port), HANDYMAN_DATA=self.data_dir)
        env.update(self.settings)
        log = open(self.log_path, "ab")
        try:
            self.process = subprocess.Popen(self.command, cwd=ROOT, env=env,
                                            stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        finally:
            log.close()
        _started.append(self.process)
        if wait:
            try:
                self.wait_until_up()
            except Exception:
                self.stop()
                raise
        return self

    def wait_until_up(self, seconds=30):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if self.process.poll() is not None:
                raise AssertionError("the server stopped while starting (exit %s):\n%s"
                                     % (self.process.returncode, self.log()))
            try:
                if self.get("/api/health").status == 200:
                    return
            except (OSError, http.client.HTTPException):
                time.sleep(0.05)
        raise AssertionError("the server did not answer within %d s:\n%s" % (seconds, self.log()))

    def stop(self, how=signal.SIGTERM, seconds=30):
        """Stop the server and return its exit code. Always leaves it stopped."""
        process = self.process
        if process is None:
            return None
        if process.poll() is None:
            process.send_signal(how)
            try:
                process.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        return process.returncode

    def log(self):
        try:
            with open(self.log_path, "rb") as handle:
                return handle.read().decode("utf-8", "replace")
        except OSError:
            return ""

    # ---- talking to it ----------------------------------------------------

    def connect(self, timeout=30):
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)

    def send(self, connection, method, path, body=None, visitor=None, client=None, headers=None):
        """One request on an open connection. `body` may be a dict (sent as JSON) or bytes."""
        sending = {}
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
            sending["Content-Type"] = "application/json"
        if visitor:
            sending["X-Visitor"] = visitor
        if client:
            sending["X-Forwarded-For"] = client
        sending.update(headers or {})
        connection.request(method, path, body=body, headers=sending)
        return Reply(connection.getresponse())

    def request(self, method, path, body=None, visitor=None, client=None, headers=None):
        """One request on a connection of its own."""
        connection = self.connect()
        try:
            return self.send(connection, method, path, body, visitor, client, dict({"Connection": "close"}, **(headers or {})))
        finally:
            connection.close()

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, body=None, **kwargs):
        return self.request("POST", path, {} if body is None else body, **kwargs)

    def delete(self, path, **kwargs):
        return self.request("DELETE", path, **kwargs)

    def raw(self, data, timeout=30):
        """Send exactly these bytes and return the reply, for requests a
        well-behaved client would never make."""
        connection = socket.create_connection(("127.0.0.1", self.port), timeout=timeout)
        try:
            connection.sendall(data)
            response = http.client.HTTPResponse(connection, method=data.split(b" ", 1)[0].decode("ascii"))
            response.begin()
            return Reply(response)
        finally:
            connection.close()


_visitors = itertools.count(1)


class SiteCase(unittest.TestCase):
    """Tests that share one running server."""

    STORAGE = "file"
    ENV = {}

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="hk-e2e-")
        try:
            cls.prepare(os.path.join(cls.tmp, "data"))
            cls.site = Site(os.path.join(cls.tmp, "data"), cls.STORAGE, **cls.ENV).start()
        except BaseException:
            shutil.rmtree(cls.tmp, True)
            raise

    @classmethod
    def prepare(cls, data_dir):
        """For what the data folder should hold before the server starts."""

    @classmethod
    def tearDownClass(cls):
        try:
            code = cls.site.stop()
            log = cls.site.log()
        finally:
            shutil.rmtree(cls.tmp, True)
        if code != 0 or "Traceback" in log:
            raise AssertionError("the server ended with exit code %r; its log:\n%s" % (code, log))

    def setUp(self):
        # Requests come from 127.0.0.1, which the server takes for a reverse
        # proxy on its own machine, so it believes X-Forwarded-For: each test
        # is its own visitor, at an address of its own.
        self.client = "visitor-%d.test" % next(_visitors)

    def call(self, method, path, body=None, visitor=None, client=None, headers=None):
        return self.site.request(method, path, body=body, visitor=visitor, client=client or self.client, headers=headers)

    def get(self, path, **kwargs):
        return self.call("GET", path, **kwargs)

    def post(self, path, body=None, **kwargs):
        return self.call("POST", path, {} if body is None else body, **kwargs)

    def delete(self, path, **kwargs):
        return self.call("DELETE", path, **kwargs)

    def new_job(self, title="Kitchen tap is leaking", visitor=ANU, client=None, **fields):
        tick()   # in a millisecond of its own, like post(): "posted later" must mean "sorts later"
        reply = self.post("/api/jobs", a_post(title, **fields), visitor=visitor, client=client)
        self.assertEqual(reply.status, 201, reply.body)
        _last_tick[0] = max(_last_tick[0], int(reply.json()["job"]["id"][:13]))
        return reply.json()["job"]

    def upload(self, body, client=None):
        reply = self.call("POST", "/api/uploads", body, client=client)
        self.assertEqual(reply.status, 201, reply.body)
        return reply.json()

    def assert_error(self, reply, status, message=None):
        self.assertEqual(reply.status, status, reply.body)
        self.assertEqual(reply.header("Content-Type"), "application/json; charset=utf-8")
        self.assertEqual(list(reply.json()), ["error"])
        if message is not None:
            self.assertEqual(reply.json()["error"], message)
        return reply.json()["error"]

    def listed(self, job_id, **kwargs):
        return [job for job in self.get("/api/jobs", **kwargs).json()["jobs"] if job["id"] == job_id]


class OwnSiteCase(TempDirCase):
    """Tests that start and stop servers themselves."""

    def site(self, storage="file", data="data", start=True, **env):
        site = Site(self.path(data), storage, **env)
        self.addCleanup(site.stop)
        return site.start() if start else site

    def new_job(self, site, title="Kitchen tap is leaking", visitor=ANU, **fields):
        tick()   # in a millisecond of its own, like post(): "posted later" must mean "sorts later"
        reply = site.post("/api/jobs", a_post(title, **fields), visitor=visitor, client="poster.test")
        self.assertEqual(reply.status, 201, reply.body)
        _last_tick[0] = max(_last_tick[0], int(reply.json()["job"]["id"][:13]))
        return reply.json()["job"]


def until(condition, seconds=15, what="the condition"):
    """Ask again until `condition()` is true. For things another process does
    in its own time (a batch being written, a worker catching up)."""
    deadline = time.time() + seconds
    while True:
        result = condition()
        if result:
            return result
        if time.time() >= deadline:
            raise AssertionError("%s did not become true within %s s" % (what, seconds))
        time.sleep(0.05)
