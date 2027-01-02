"""Where Handyman Kochi keeps its data: the persistence layer.

Three layers, each only talking to the one below:

  server.py    HTTP. Parses requests, calls the board, writes responses.
  board.py     The service layer. Every rule of the board. No HTTP, no files.
  storage.py   This file. Keeps things, and nothing else.

The board talks to three small interfaces defined here:

  JobStorage    the job records, their counters and comments, and the ranked
                listing.

  MediaStorage  the photos and audio themselves.

  Throttle      who did what recently: rate limits and "this visitor already
                voted on this job". Kept in the cache (cache.py), so every
                worker process, and every copy of the site on a host that
                runs several, sees the same counts.

Which implementation is used is chosen by HANDYMAN_STORAGE (make_storage):

  file    (default) one JSON file per job, all held in memory, attachments as
          plain files. Needs nothing but the standard library. This file.
  mysql   jobs, comments and attachments in three database tables; sorting,
          counting and capping happen in the database. storage_sql.py.
  sqlite  the same three tables in a single local file. storage_sql.py.

A job is a plain dict, and this is the whole schema:

  id            str   "<13-digit ms timestamp>-<8 hex>", sorts oldest to newest
  created       int   unix seconds
  title         str   required, up to 120 chars
  description   str   up to 4000 chars, may be ""
  category      str   one of server.CATEGORIES
  area          str   up to 80 chars, may be ""
  contact_name  str   up to 80 chars, may be ""
  contact       str   up to 120 chars, may be ""
  budget        int or None   whole rupees
  media         list of {"file": "<24 hex>.<ext>", "kind": "image" | "audio"}
  views         int   times the job was opened      } added later: absent on
  likes         int   thumbs up                     } older jobs, so always
  dislikes      int   thumbs down                   } read with a default
                      likes and dislikes are separate and stop at the board's
                      cap + 1 (101, shown as "100+"); they are never netted
  comments      list of {"id": str, "created": int, "name": str, "text": str}
  owner         str   sha256 hex of the poster's private browser key (or the
                      id of their account, if they posted signed in), or ""
                      if none was sent. Only its holder may remove the job.
                      Never sent out. Absent on jobs posted before it existed.
  resolved      int   unix seconds when its poster marked the job resolved, 0
                      or absent while it is open. Set and cleared only by the
                      poster; the job stays stored either way.
  delete_hash   str   only on jobs posted before posts became permanent; unused,
                      never sent out, kept so old job files load unchanged

Beside the jobs there is one small record per visitor of what they have done
(ProfileStorage, further down), which the board's list of people is built from,
and the accounts of those who signed in (UserStorage). A site that was given
a secret of its own (HANDYMAN_SECRET; Seals, further down) keeps what says
who an account is sealed with it, and counts limits against keyed hashes.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time


class StorageError(Exception):
    """The storage backend could not do its job (database down, disk full)."""


class MediaInUse(Exception):
    """An attachment named by a new job already belongs to another job."""


class JobStorage(object):
    """The interface every job backend implements. Jobs are plain dicts."""

    def list_jobs(self):
        """Return all jobs, newest first."""
        raise NotImplementedError

    def count_jobs(self):
        """Return how many jobs are stored."""
        raise NotImplementedError

    def get_job(self, job_id):
        """Return one job, or None."""
        raise NotImplementedError

    def add_job(self, job):
        """Store a new job.

        Must be atomic, and must raise MediaInUse if any of job["media"] is
        already attached to another job (in SQL: a UNIQUE index on the file
        name in a job_media table, inserted in the same transaction).
        """
        raise NotImplementedError

    def delete_job(self, job_id):
        """Remove a job. Return the removed job, or None if it did not exist."""
        raise NotImplementedError

    def attached_media(self):
        """Return the set of media file names attached to any job."""
        raise NotImplementedError

    # The methods below were added after the six above. Each has a working
    # default built on those six, so an older backend keeps working; a real
    # backend should override them with something atomic (in SQL: an UPDATE
    # for bump, an INSERT into a comments table for add_comment).

    _fallback_lock = threading.Lock()

    def _rewrite(self, job_id, change):
        with self._fallback_lock:
            job = self.get_job(job_id)
            if job is None:
                return None
            job = dict(job)
            change(job)
            self.delete_job(job_id)
            self.add_job(job)
            return job

    def bump(self, job_id, field, amount=1, limit=None):
        """Add `amount` to a counter (views, likes, dislikes). Return the job, or None.

        With `limit`, the counter never goes past it, and one that has
        reached it is left alone: nothing is changed and nothing is written.
        """
        job = self.get_job(job_id)
        if job is None or (limit is not None and int(job.get(field, 0)) >= limit):
            return job

        def change(job):
            total = int(job.get(field, 0)) + amount
            job[field] = total if limit is None else min(total, limit)
        return self._rewrite(job_id, change)

    def counters(self, job_ids=None):
        """Return {job id: {"views", "likes", "dislikes", "comment_count"}} for
        every job: the part of a job that changes. A database reads this from
        its small metadata table without touching the posts themselves.
        With `job_ids`, only for those of them that exist."""
        wanted = None if job_ids is None else set(job_ids)
        return dict((job["id"], {
            "views": int(job.get("views", 0)), "likes": int(job.get("likes", 0)),
            "dislikes": int(job.get("dislikes", 0)),
            "comment_count": int(job["comment_count"]) if "comment_count" in job else len(job.get("comments") or []),
            "resolved": int(job.get("resolved", 0) or 0),
        }) for job in self.list_jobs() if wanted is None or job["id"] in wanted)

    def list_ranked(self, ranking):
        """Return all jobs in board order, best first.

        `ranking` (board.Ranking) holds the formula as plain numbers and can
        score a job in Python, which is what this default does. A SQL backend
        should sort in the database instead:
          ORDER BY created + 3600 * :hours_per_doubling * LOG2(1
                   + :view_weight * views + :like_weight * likes
                   + :comment_weight * comment_count) DESC, id DESC
        Jobs returned here may leave out "comments" as long as they carry a
        "comment_count"; get_job() must return the comments.
        """
        return sorted(self.list_jobs(), key=lambda job: (ranking.score(job), job["id"]), reverse=True)

    def add_comment(self, job_id, comment, keep):
        """Append a comment, keeping only the newest `keep`. Return the job, or None."""
        def change(job):
            job["comments"] = (list(job.get("comments") or []) + [comment])[-keep:]
        return self._rewrite(job_id, change)

    def set_resolved(self, job_id, when):
        """Mark a job resolved at `when` (unix seconds), or open again with 0.
        Return the job, or None if it does not exist."""
        def change(job):
            job["resolved"] = int(when)
        return self._rewrite(job_id, change)

    # The methods below were added for a backend that is far away, where what
    # costs is each question asked and each row sent back. Each has a working
    # default built on the methods above; a database answers them with less.

    def peek_job(self, job_id):
        """Return one job, or None, as get_job does, but possibly without its
        comments (it then carries "comment_count"). For when the comments are
        not wanted, so that none need be fetched."""
        return self.get_job(job_id)

    def get_jobs(self, job_ids):
        """Return those of the jobs named that exist, in any order. They may
        leave out "comments" as long as they carry a "comment_count"."""
        return [job for job in (self.peek_job(job_id) for job_id in job_ids) if job is not None]

    def get_comments(self, job_id):
        """Return the comments of one job, oldest first; [] if it has none or does not exist."""
        return list((self.get_job(job_id) or {}).get("comments") or [])

    def append_comment(self, job_id, comment, keep):
        """As add_comment, but return only the job's comments as they then are, or None."""
        job = self.add_comment(job_id, comment, keep)
        return None if job is None else list(job.get("comments") or [])

    def drop_job(self, job_id):
        """Remove a job, as delete_job does. Return only whether it existed."""
        return self.delete_job(job_id) is not None

    def bump_many(self, changes):
        """Add to several counters: `changes` is a list of (job_id, field,
        amount, limit), each meaning what it means to bump().

        A database writes them together, all or none. This default writes
        them one after the other; if one fails, the StorageError says in
        `applied` how many before it were written, so that a caller trying
        again does not add those twice.
        """
        applied = 0
        try:
            for job_id, field, amount, limit in changes:
                self.bump(job_id, field, amount, limit)
                applied += 1
        except StorageError as exc:
            exc.applied = applied
            raise

    def totals(self):
        """Return what counters() would add up to, as a dict of "jobs" (how
        many), "views", "likes", "dislikes", "comment_count", "resolved"
        (each summed over all jobs) and "newest" (the greatest job id, or
        ""), if the backend can work that out for less than counters()
        costs. Otherwise None, which is what this default returns."""
        return None

    def close(self):
        """Write out anything still held in memory. Called once at shutdown."""


class FileJobStorage(JobStorage):
    """One JSON file per job, with everything also held in memory.

    Counters change often (every click), so they are updated in memory and
    written to disk at most every FLUSH_SECONDS, and at shutdown. That keeps
    wear on an SD card low; a crash can lose a few seconds of clicks and
    likes, never a job or a comment.
    """

    SAFE_ID = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
    FLUSH_SECONDS = 20

    def __init__(self, root):
        self.root = root
        self.lock = threading.RLock()
        self.jobs = {}
        self.attached = set()
        self.dirty = set()
        os.makedirs(root, exist_ok=True)
        self._load()
        flusher = threading.Thread(target=self._flush_forever, name="job-flusher")
        flusher.daemon = True
        flusher.start()

    def _path(self, job_id):
        if not self.SAFE_ID.match(job_id):
            raise ValueError("unsafe job id")
        return os.path.join(self.root, job_id + ".json")

    def _load(self):
        for name in os.listdir(self.root):
            path = os.path.join(self.root, name)
            if not name.endswith(".json"):
                if ".tmp-" in name:
                    _remove_quietly(path)
                continue
            try:
                with open(path, encoding="utf-8") as handle:
                    job = json.load(handle)
                if job["id"] + ".json" != name or not self.SAFE_ID.match(job["id"]):
                    raise ValueError("id does not match file name")
                if not isinstance(job.get("media"), list):
                    job["media"] = []
            except (OSError, ValueError, KeyError, TypeError) as exc:
                sys.stderr.write("skipping unreadable job file %s: %s\n" % (name, exc))
                continue
            self.jobs[job["id"]] = job
            self.attached.update(m["file"] for m in job["media"] if isinstance(m, dict) and "file" in m)

    def list_jobs(self):
        with self.lock:
            return sorted(self.jobs.values(), key=lambda job: job["id"], reverse=True)

    def count_jobs(self):
        with self.lock:
            return len(self.jobs)

    def get_job(self, job_id):
        with self.lock:
            return self.jobs.get(job_id)

    def add_job(self, job):
        names = [item["file"] for item in job["media"]]
        with self.lock:
            if any(name in self.attached for name in names):
                raise MediaInUse()
            self._write(job)
            self.jobs[job["id"]] = job
            self.attached.update(names)

    def _write(self, job):
        path = self._path(job["id"])
        tmp = "%s.tmp-%s" % (path, secrets.token_hex(4))
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(job, handle, ensure_ascii=False, indent=1)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except OSError as exc:   # disk full, read-only, folder gone
            _remove_quietly(tmp)
            raise StorageError("the disk refused: %s" % exc)

    def bump(self, job_id, field, amount=1, limit=None):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return None
            current = int(job.get(field, 0))
            if limit is not None and current >= limit:
                return job  # capped: no change, so nothing to write either
            job[field] = current + amount if limit is None else min(current + amount, limit)
            self.dirty.add(job_id)
            return job

    def add_comment(self, job_id, comment, keep):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return None
            # A new list each time, so a reader holding the old one is unaffected.
            before = job.get("comments")
            job["comments"] = (list(before or []) + [comment])[-keep:]
            try:
                self._write(job)
            except StorageError:
                job["comments"] = before or []   # not saved, so not said either
                raise
            self.dirty.discard(job_id)
            return job

    def set_resolved(self, job_id, when):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return None
            before = job.get("resolved", 0)
            job["resolved"] = int(when)
            try:
                self._write(job)   # rare and wanted at once, so written straight away
            except StorageError:
                job["resolved"] = before
                raise
            self.dirty.discard(job_id)
            return job

    def flush(self):
        with self.lock:
            pending, self.dirty = self.dirty, set()
            for job_id in pending:
                job = self.jobs.get(job_id)
                if job is not None:
                    try:
                        self._write(job)
                    except (StorageError, OSError) as exc:
                        self.dirty.add(job_id)
                        sys.stderr.write("could not save job %s: %s\n" % (job_id, exc))

    def _flush_forever(self):
        while True:
            time.sleep(self.FLUSH_SECONDS)
            self.flush()

    def close(self):
        self.flush()

    def delete_job(self, job_id):
        with self.lock:
            job = self.jobs.pop(job_id, None)
            if job is None:
                return None
            self.dirty.discard(job_id)
            _remove_quietly(self._path(job_id))
            for item in job["media"]:
                self.attached.discard(item["file"])
            return job

    def attached_media(self):
        with self.lock:
            return set(self.attached)


class MediaStorage(object):
    """The interface every attachment backend implements.

    Attachments are named "<24 hex>.<extension>". Names passed in are already
    validated by the board; a backend never builds a name from visitor input.
    """

    def save(self, extension, chunks):
        """Store an upload from an iterable of byte chunks. Return its new name."""
        return self.put_new("%s.%s" % (secrets.token_hex(12), extension), chunks)

    def put(self, name, chunks, created=None):
        """Store an attachment under a given name (used when copying between
        backends). Return the name."""
        raise NotImplementedError

    def put_new(self, name, chunks, created=None):
        """As put, for a name made up this moment, under which nothing can be
        stored yet. A backend may then skip looking for what to replace."""
        return self.put(name, chunks, created)

    def reader(self, name):
        """Return an object with .size, .read(offset, length) and .close() for
        a stored attachment, or None if there is no such attachment."""
        raise NotImplementedError

    def exists(self, name):
        raise NotImplementedError

    def delete(self, name):
        raise NotImplementedError

    def entries(self):
        """Return [(name, size_in_bytes, stored_time)] for every attachment."""
        raise NotImplementedError

    def sweep(self, keep, older_than_seconds):
        """Delete attachments not in `keep` that are older than the given age."""
        raise NotImplementedError

    # The methods below were added later, so that a backend which knows more
    # than a folder of files does (a database) need not send every entry
    # back to answer a small question. Each has a working default.

    def delete_many(self, names):
        """Delete several attachments."""
        for name in names:
            self.delete(name)

    def sizes(self, names):
        """Return {name: size_in_bytes} for those of `names` that are stored."""
        wanted = set(names)
        return dict((name, size) for name, size, _ in self.entries() if name in wanted)

    def unattached(self, attached):
        """Return the entries() that are not in `attached`, the set of names
        attached to jobs: the uploads still waiting for a job."""
        return [entry for entry in self.entries() if entry[0] not in attached]

    def attached_bytes(self, attached):
        """Return the total size of the attachments in `attached`."""
        return sum(size for name, size, _ in self.entries() if name in attached)


class _FileReader(object):
    def __init__(self, handle):
        self.handle = handle
        self.size = os.fstat(handle.fileno()).st_size

    def read(self, offset, length):
        self.handle.seek(offset)
        return self.handle.read(length)

    def close(self):
        self.handle.close()


class MediaFiles(MediaStorage):
    """Photos and audio as plain files under one directory, with random names."""

    def __init__(self, root):
        self.root = root
        os.makedirs(root, exist_ok=True)

    def put(self, name, chunks, created=None):
        tmp = os.path.join(self.root, ".tmp-" + name)
        try:
            # Reading `chunks` may fail on its own account (the visitor went
            # away mid-upload): that is theirs and passes through. Only what
            # the disk refuses is storage trouble.
            try:
                out = open(tmp, "wb")
            except OSError as exc:
                raise StorageError("could not save an attachment: %s" % exc)
            try:
                for chunk in chunks:
                    try:
                        out.write(chunk)
                    except OSError as exc:
                        raise StorageError("could not save an attachment: %s" % exc)
            finally:
                try:
                    out.close()
                except OSError as exc:
                    raise StorageError("could not save an attachment: %s" % exc)
            try:
                os.replace(tmp, os.path.join(self.root, name))
            except OSError as exc:
                raise StorageError("could not save an attachment: %s" % exc)
        finally:
            _remove_quietly(tmp)
        return name

    def reader(self, name):
        handle = self.open(name)
        return _FileReader(handle) if handle is not None else None

    def open(self, name):
        """Open a stored file for reading, or return None. `name` must be pre-validated."""
        try:
            return open(os.path.join(self.root, name), "rb")
        except OSError:
            return None

    def exists(self, name):
        return os.path.isfile(os.path.join(self.root, name))

    def delete(self, name):
        _remove_quietly(os.path.join(self.root, name))

    def sizes(self, names):
        found = {}
        for name in names:   # a few files asked about by name: no need to list the folder
            try:
                found[name] = os.stat(os.path.join(self.root, name)).st_size
            except OSError:
                pass
        return found

    def entries(self):
        """Return [(name, size_in_bytes, modified_time)] for every stored file."""
        found = []
        try:
            with os.scandir(self.root) as entries:
                for entry in entries:
                    if entry.name.startswith(".tmp-"):
                        continue
                    try:
                        info = entry.stat()
                    except OSError:
                        continue
                    found.append((entry.name, info.st_size, info.st_mtime))
        except OSError:
            pass
        return found

    def sweep(self, keep, older_than_seconds):
        """Delete files not in `keep` that are older than the given age."""
        now = time.time()
        try:
            names = os.listdir(self.root)
        except OSError:
            return
        for name in names:
            if name in keep:
                continue
            path = os.path.join(self.root, name)
            try:
                if now - os.stat(path).st_mtime > older_than_seconds:
                    os.remove(path)
            except OSError:
                pass


# ---- a secret of the site's own: keyed hashes and seals --------------------------
#
# Keeping what is stored about a person out of reach of someone who has a
# copy of the database but not the site's settings.
#
# Off unless the site is given a secret:
#
#   HANDYMAN_SECRET      a long random text (32 characters or more), for example
#                        the output of
#                          python3 -c "import secrets; print(secrets.token_urlsafe(48))"
#                        Kept where the site's other secrets are (Vercel's
#                        Environment Variables, or the env file of a machine of
#                        one's own). Never in the repository, never logged,
#                        never sent to a page. Space around it is dropped.
#   HANDYMAN_SECRET_OLD  the secret that was used before, while changing it or
#                        taking it away: what was kept under it can still be
#                        read, and is kept again the way the settings now ask.
#
# With a secret, two things change (CacheThrottle and CachedUserStorage below):
#
#   - What is only ever compared is kept as a keyed hash: the network
#     addresses and WhatsApp senders that rate limits and votes are counted
#     against. That is HMAC-SHA256 from the standard library, keyed with the
#     secret. A plain hash of an address or a phone number can be undone by
#     trying them all; a keyed one cannot without the key.
#   - What has to be read back (an account's WhatsApp id, phone number and
#     name) is sealed: encrypted, so that it cannot be read or changed
#     without the secret. That is done by the `cryptography` package and by
#     nothing written here: the standard library has no cipher, and making
#     one up is not this project's business.
#
#         key     HKDF-SHA256 of the secret (no salt, the info text SEAL_INFO
#                 below), 32 bytes
#         cipher  AES-256-GCM, a new random 96-bit nonce for every seal, and
#                 the account's id as the associated data: a seal copied to
#                 another account opens nothing
#         stored  "g1.<key id>.<base64 of nonce + what the cipher returned>"
#
#     "g1" names this way of sealing, so that another can be told apart from
#     it one day and both be read. The key id, eight hex digits of an HMAC
#     under the secret, says which secret a seal was made with and nothing
#     about it. What is sealed is padded with spaces to 32 bytes and
#     multiples, so that its length says little about a name.
#
# The package is the third of the site's optional ones (AGENTS.md, Rule 2),
# asked for only by a site that was given a secret, and only then: nothing
# here imports it otherwise. Where a secret is set and the package is not
# installed, nothing is sealed and nothing sealed can be opened: the site
# keeps accounts plain as it always did, says so in its log and in
# /api/health, and treats a sealed account as it does one sealed with
# another secret (see "sealed and opened" under CachedUserStorage). The
# keyed hashes need no package and are used all the same.
#
# The secret is used as it is, not stretched: it has to be long and random,
# and one shorter than 32 characters is not used at all.
#
# What no secret here can do: protect what the site shows anyway (a poster's
# number on their card), what is on a visitor's own device, or anything from
# someone who holds the settings as well as the database.

SECRET_SHORTEST = 32    # characters a secret must have to be used
SEAL_PREFIX = "g1"
SEAL_INFO = b"handyman-kochi account seal g1: AES-256-GCM key"   # what HKDF is told the key is for; never changes
SEAL_NONCE_BYTES = 12
SEAL_PAD = 32           # what is sealed is padded to a multiple of this many bytes
NO_CIPHER = "the cryptography package is not installed"


def seal_cipher():
    """What the seal is made with, from the `cryptography` package: (AESGCM,
    HKDF, SHA256, InvalidTag), or None where the package is not installed
    (or cannot be loaded, which comes to the same). Asked for only when a
    site has a secret, so a site without one never needs the package."""
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.hashes import SHA256
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    except Exception:
        return None
    return AESGCM, HKDF, SHA256, InvalidTag


class _SealKey(object):
    """What is made from one secret: a keyed hash, and, where the package
    is there, the cipher. The secret itself is not kept."""

    def __init__(self, text, cipher):
        raw = text.encode("utf-8")
        self.keyed = hmac.new(raw, digestmod=hashlib.sha256)   # copied for each use: HMAC-SHA256 under the secret
        self.id = self.mac(b"handyman-kochi/key-id/1")[:4].hex()
        self.aead = self.wrong = None
        if cipher is not None:
            AESGCM, HKDF, SHA256, self.wrong = cipher
            self.aead = AESGCM(HKDF(algorithm=SHA256(), length=32, salt=None, info=SEAL_INFO).derive(raw))

    def mac(self, message):
        keyed = self.keyed.copy()
        keyed.update(message)
        return keyed.digest()


class Seals(object):
    """The secrets a site was given, and what is done with them. With none,
    nothing: on() is False, and everything is kept as it always was."""

    def __init__(self, secret="", old=""):
        secret, old = str(secret or "").strip(), str(old or "").strip()
        self.given = bool(secret or old)
        self.too_short = [name for name, text in (("HANDYMAN_SECRET", secret), ("HANDYMAN_SECRET_OLD", old))
                          if text and len(text) < SECRET_SHORTEST]
        usable = [text if len(text) >= SECRET_SHORTEST else "" for text in (secret, old)]
        cipher = seal_cipher() if any(usable) else None   # the one place the package is asked for
        self.no_cipher = any(usable) and cipher is None
        self.current, self.old = [_SealKey(text, cipher) if text else None for text in usable]

    @classmethod
    def from_env(cls, env, say=True):
        """The seals for the settings a site was started with. What keeps a
        secret from being used is said in the log: its name, never the secret."""
        seals = cls(env.get("HANDYMAN_SECRET", ""), env.get("HANDYMAN_SECRET_OLD", ""))
        for name in seals.too_short if say else ():
            sys.stderr.write("%s is shorter than %d characters and is NOT used: give the site a long random one\n"
                             % (name, SECRET_SHORTEST))
        if say and seals.no_cipher:
            sys.stderr.write("the site was given a secret, but %s: accounts are NOT sealed, and a sealed one cannot be "
                             "opened. Install it with: python3 -m pip install -r requirements.txt "
                             "(Debian or Ubuntu: sudo apt-get install python3-cryptography)\n" % NO_CIPHER)
        return seals

    def wanted(self):
        """Whether the settings ask for what is stored to be sealed."""
        return self.current is not None

    def on(self):
        """Whether what is stored from now on is sealed: the settings ask for it, and the cipher is there."""
        return self.current is not None and self.current.aead is not None

    def why_not(self):
        """Why a site that was given HANDYMAN_SECRET is not sealing, in a few
        words for /api/health; "" when it is, or was not asked to."""
        if "HANDYMAN_SECRET" in self.too_short:
            return "HANDYMAN_SECRET is shorter than %d characters" % SECRET_SHORTEST
        return NO_CIPHER if self.wanted() and not self.on() else ""

    def key_ids(self):
        """Which secrets the site holds, by their ids: for the log."""
        return [key.id for key in (self.current, self.old) if key is not None]

    # ---- what is only compared -------------------------------------------------

    def keyed(self, text):
        """`text` as a keyed hash (HMAC-SHA256 under the secret), the same
        every time for the same text and secret. Without a secret, the text
        itself. Needs no package."""
        if self.current is None:
            return text
        return self.current.mac(b"handyman-kochi/limit/1\n" + text.encode("utf-8")).hex()

    # ---- what is read back -----------------------------------------------------

    def seal(self, about, fields):
        """`fields` (a dict of text) sealed with the current secret, as text
        to store. `about` says what it belongs to (an account's id): a seal
        opens only for that. Only where on() says so."""
        key = self.current
        text = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        text += b" " * (-len(text) % SEAL_PAD)
        nonce = secrets.token_bytes(SEAL_NONCE_BYTES)   # never the same twice under one key: that is the cipher's one demand
        blob = nonce + key.aead.encrypt(nonce, text, about.encode("utf-8"))
        return "%s.%s.%s" % (SEAL_PREFIX, key.id, base64.urlsafe_b64encode(blob).decode("ascii").rstrip("="))

    def open(self, about, stored):
        """(fields, which) for something seal() made: which is "current" or
        "old", for the secret that opened it. (None, None) when neither of
        the site's secrets made it, when it is not what was sealed for
        `about`, or when there is no cipher here to open it with: then
        nothing is known of what is inside."""
        try:
            prefix, key_id, body = str(stored).split(".")
            blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        except (ValueError, TypeError):
            return None, None
        if prefix != SEAL_PREFIX or len(blob) <= SEAL_NONCE_BYTES:
            return None, None
        for which, key in (("current", self.current), ("old", self.old)):
            if key is None or key.aead is None or key_id != key.id:   # the id is no secret: it is stored beside every seal
                continue
            try:
                text = key.aead.decrypt(blob[:SEAL_NONCE_BYTES], blob[SEAL_NONCE_BYTES:], about.encode("utf-8"))
                fields = json.loads(text.decode("utf-8"))
            except (key.wrong, ValueError):
                continue
            if isinstance(fields, dict):
                return dict((str(name), str(value)) for name, value in fields.items()), which
        return None, None


def key_id_of(stored):
    """The id of the secret a stored seal was made with, or "" if it is not one."""
    parts = str(stored or "").split(".")
    return parts[1] if len(parts) == 3 and parts[0] == SEAL_PREFIX else ""


class Throttle(object):
    """Remembers who did what recently, to limit how often it can happen."""

    def allow(self, key, limit, window):
        """Record one event for `key` and return True, unless `key` already
        has `limit` events within the last `window` seconds."""
        raise NotImplementedError


class CacheThrottle(Throttle):
    """Counts events in the cache (cache.py), so the limit is one limit for
    all worker processes, not one each. The window starts at the first event
    and lasts `window` seconds.

    What an event is counted against is a network address, or whoever sent
    a message on WhatsApp. On a site that was given a secret (Seals, above)
    the cache is handed a keyed hash of that and never the thing itself, so
    that a copy of the cache says nothing of who was here. Changing the
    secret starts every count again, which a limit can bear."""

    def __init__(self, cache, seals=None):
        self.cache = cache
        self.seals = seals or Seals()

    def allow(self, key, limit, window):
        return self.cache.incr("throttle:" + self.seals.keyed(key), 1, ttl=window) <= limit


def make_throttle(cache, env=None):
    """The throttle for a cache, keyed with the site's secret if it has one."""
    return CacheThrottle(cache, Seals.from_env(os.environ if env is None else env, say=False))


class MemoryThrottle(Throttle):
    """Kept in memory only, so every restart forgets it. Fine for rate limits;
    it does mean a visitor's vote can be repeated after a restart."""

    def __init__(self):
        self.lock = threading.Lock()
        self.hits = {}  # key -> (window, [times])
        self.last_purge = 0.0

    def allow(self, key, limit, window):
        now = time.time()
        with self.lock:
            recent = [t for t in self.hits.get(key, (window, ()))[1] if now - t < window]
            allowed = len(recent) < limit
            if allowed:
                recent.append(now)
            self.hits[key] = (window, recent)
            if len(self.hits) > 4000 and now - self.last_purge > 60:
                self.last_purge = now
                for stale in [k for k, (w, times) in self.hits.items() if not times or now - times[-1] > w]:
                    del self.hits[stale]
            return allowed


def make_storage(kind, data_dir, env=None, cache=None):
    """Build the storage for a backend name. Returns (jobs, media).

    `cache` (cache.py) is what several worker processes share; without one,
    each process keeps to itself.

    A database backend that starts empty is filled once from the files in
    data_dir, so switching HANDYMAN_STORAGE keeps everything already posted.
    The files are left exactly as they were, as a way back.
    """
    env = os.environ if env is None else env
    jobs_dir = os.path.join(data_dir, "jobs")
    uploads_dir = os.path.join(data_dir, "uploads")
    if kind == "file":
        return FileJobStorage(jobs_dir), MediaFiles(uploads_dir)
    if kind in ("mysql", "sqlite"):
        from . import storage_sql  # only here, so the default needs no database driver
        jobs, media = storage_sql.make(kind, data_dir, env)
        if (jobs.count_jobs() == 0 and os.path.isdir(jobs_dir) and any(n.endswith(".json") for n in os.listdir(jobs_dir))
                and (cache is None or cache.add("board:importing", os.getpid(), ttl=900))):
            # With several workers starting together, only the one that gets
            # this entry copies; the others find the jobs there afterwards.
            source = FileJobStorage(jobs_dir)
            copied = copy_all(source, MediaFiles(uploads_dir), jobs, media)
            sys.stderr.write("copied %d job(s) from %s into the %s database (files left in place)\n" % (copied, data_dir, kind))
        # A database may be far away. Keep what it holds close at hand.
        refresh = float(env.get("HANDYMAN_CACHE_REFRESH_SECONDS", "60"))
        # Counters are written in batches. One process on its own can take its
        # time; when others are watching the same cache, they should not wait
        # long to see a like.
        shared = bool(cache is not None and getattr(cache, "shared", False))
        flush = float(env.get("HANDYMAN_CACHE_FLUSH_SECONDS", "2" if shared else "20"))
        cache_mb = int(env.get("HANDYMAN_MEDIA_CACHE_MB", "512"))
        return (CachedJobStorage(jobs, refresh_seconds=refresh, flush_seconds=flush, cache=cache),
                CachedMediaStorage(media, MediaFiles(os.path.join(data_dir, "media-cache")), cache_mb * 1024 * 1024))
    raise SystemExit("Unknown HANDYMAN_STORAGE %r. Available: file, mysql, sqlite" % kind)


class CachedJobStorage(JobStorage):
    """Every job held in memory, in front of a slower backend (a database).

    - A post never changes once it is on the board, so it is read from the
      backend once and then kept.
    - Counters change in memory at once and are written to the backend in
      batches, every `flush_seconds` and at shutdown, all in one go. A click
      is not a round trip to the database.
    - Every `refresh_seconds` the backend is asked what its counters add up
      to. If that is what memory adds up to, nothing has changed there and
      nothing more is read. Otherwise the counters are read again, and jobs
      added or removed there are fetched or dropped, those and no others.
    - Comments are fetched per job when first asked for, then kept.
    - If the backend cannot be reached, the board keeps showing what is in
      memory. Only what must reach the backend (a new post, a new comment)
      fails until it is back.

    Several worker processes may each run one of these over the same
    backend. Counter writes are increments, so none overwrites another's.
    Whenever one process posts, comments, rolls a job off or writes counters,
    it bumps a number in the shared cache and leaves a note beside it saying
    which jobs changed; the others notice within `CHECK_SECONDS` and read
    those jobs' counters again, at once instead of waiting for the refresh.
    A process that has fallen too far behind to follow the notes compares
    everything, as on a refresh. With an in-memory cache there is nothing
    shared and each process falls back to the refresh interval, which is why
    several workers need a shared cache.
    """

    COMMENTS_KEPT_FOR = 400   # jobs whose comments are held in memory at once
    CHECK_SECONDS = 1.0       # how often a process looks for the others' changes
    VERSION_KEY = "board:version"
    CHANGE_KEY = "board:changed:%d"   # the note for one version: {"jobs": [ids], "talk": [ids whose comments changed]}
    CHANGE_SECONDS = 120      # how long a note is kept
    CHANGE_JOBS = 200         # a change to more jobs than this leaves no note
    CHANGES_FOLLOWED = 64     # further behind than this many notes, a process compares everything instead
    FULL_READ_EVERY = 10      # every so many refreshes the counters are read whatever the totals say
    COUNTED = ("views", "likes", "dislikes")

    def __init__(self, backend, refresh_seconds=60, flush_seconds=20, cache=None):
        self.backend = backend
        self.cache = cache
        self.refresh_seconds = max(1.0, float(refresh_seconds))
        # flush_seconds of 0 means: write each counter as it changes. That is
        # for hosts that run the site as a function and stop it between
        # requests, where a batch waiting for its turn may never be written.
        self.write_through = float(flush_seconds) <= 0
        self.flush_seconds = max(0.5, float(flush_seconds))
        self.seen_version = self._shared_version()
        self.last_check = time.time()
        self._catching_up = threading.Lock()
        self._writing = threading.RLock()   # held while counters are written to the backend or read back from it
        self.lock = threading.RLock()
        self.jobs = {}        # id -> job without comments
        self.comments = {}    # id -> list of comments, for jobs opened recently
        self.pending = {}     # (id, field) -> [amount still to write, limit]
        self.writes = 0       # times this process itself added or removed a job or a comment, or resolved one
        self.refreshes = 0
        self.loaded = False
        self.last_refresh = 0.0
        self._reload()
        worker = threading.Thread(target=self._keep_in_step, name="job-cache")
        worker.daemon = True
        worker.start()

    # ---- staying in step with other worker processes -------------------------

    def _shared_version(self):
        if self.cache is None:
            return 0
        try:
            return int(self.cache.get(self.VERSION_KEY) or 0)
        except Exception:
            return 0

    def _announce(self, jobs=(), talk=()):
        """Tell the other processes that something changed: `jobs` are the
        ids whose counters, or whose being there at all, changed; `talk`
        those whose comments did."""
        if self.cache is None:
            return
        try:
            version = int(self.cache.incr(self.VERSION_KEY))
            changed = sorted(set(jobs) | set(talk))
            if getattr(self.cache, "shared", False) and len(changed) <= self.CHANGE_JOBS:
                self.cache.set(self.CHANGE_KEY % version, {"jobs": changed, "talk": sorted(set(talk))}, ttl=self.CHANGE_SECONDS)
        except Exception:
            return
        # If the number moved by exactly one, the change was ours alone.
        # Otherwise someone else changed something too: leave our mark where
        # it was, so the next look catches up with them.
        if version == self.seen_version + 1:
            self.seen_version = version

    def _changes(self, since, version):
        """What the notes say changed after `since`, up to `version`, as
        (jobs, talk), or None if they do not tell the whole story: a note is
        missing (not written yet, too big to write, forgotten by the cache)
        or there are too many to follow."""
        if not since < version <= since + self.CHANGES_FOLLOWED:
            return None
        jobs, talk = set(), set()
        try:
            for number in range(since + 1, version + 1):
                note = self.cache.get(self.CHANGE_KEY % number)
                if not isinstance(note, dict):
                    return None
                jobs.update(note.get("jobs") or ())
                talk.update(note.get("talk") or ())
        except Exception:
            return None
        return (jobs, talk) if len(jobs) <= self.CHANGE_JOBS else None   # past that, one comparison of everything is less to ask

    def _look(self, force=False):
        """Called on every read. At most once a second it asks the cache
        whether another process changed anything, and catches up if so.
        With `force` it asks now, whenever it last did.

        The check and the catch-up happen under one lock, and the time of the
        check is recorded only when both are done. A reader that arrives while
        another thread is checking therefore waits the moment it takes and
        then answers with the fresh view, never with one known to be stale.
        """
        if self.cache is None or (not force and time.time() - self.last_check < self.CHECK_SECONDS):
            return
        with self._catching_up:
            if not force and time.time() - self.last_check < self.CHECK_SECONDS:
                return   # another thread just did it while we waited
            version = self._shared_version()
            if version != self.seen_version:
                changed = self._changes(self.seen_version, version)
                self.seen_version = version
                try:
                    if changed is None:
                        self.refresh()
                    else:
                        self._take_in(changed[0], changed[1])
                except StorageError as exc:
                    sys.stderr.write("storage not reachable, serving from memory: %s\n" % exc)
            self.last_check = time.time()

    # ---- staying in step with the backend ---------------------------------

    def _reload(self):
        """Read everything from the backend. Done once, at the start."""
        fresh = dict((job["id"], dict(job)) for job in self.backend.list_jobs())
        with self.lock:
            for (job_id, field), (amount, limit) in self.pending.items():
                if job_id in fresh:   # clicks that arrived while we were reading
                    total = int(fresh[job_id].get(field, 0)) + amount
                    fresh[job_id][field] = total if limit is None else min(total, limit)
            self.jobs = fresh
            for job_id in [i for i in self.comments
                           if i not in fresh or len(self.comments[i]) != int(fresh[i].get("comment_count", 0))]:
                del self.comments[job_id]   # gone, or commented on elsewhere: fetch again when asked
            self.loaded = True
            self.last_refresh = time.time()

    def flush(self):
        """Write the counter changes made since the last flush, together."""
        with self._writing:
            with self.lock:
                pending, self.pending = self.pending, {}
            if not pending:
                return
            changes = [(job_id, field, amount, limit) for (job_id, field), (amount, limit) in pending.items()]
            try:
                self.backend.bump_many(changes)
            except StorageError as exc:
                with self.lock:   # could not be written: keep them for the next try
                    for job_id, field, amount, limit in changes[getattr(exc, "applied", 0):]:
                        waiting = self.pending.get((job_id, field))
                        self.pending[(job_id, field)] = [amount + (waiting[0] if waiting else 0), limit]
                raise
            self._announce(jobs=set(change[0] for change in changes))   # counters moved: let the other processes re-read them

    def refresh(self):
        """Take in anything that changed in the backend since we last looked."""
        with self._writing:
            self.flush()
            self.refreshes += 1
            if self.refreshes % self.FULL_READ_EVERY and self._in_step():
                self.last_refresh = time.time()
                return
            self._take_in()

    def _in_step(self):
        """Whether the backend's counters add up to what memory holds, less
        what is still waiting to be written. If they do, nobody else has
        changed anything there, and there is nothing to read."""
        theirs = self.backend.totals()
        if theirs is None:
            return False
        with self.lock:
            ours = {"jobs": len(self.jobs), "newest": max(self.jobs) if self.jobs else ""}
            for field in self.COUNTED + ("comment_count", "resolved"):
                ours[field] = sum(int(job.get(field, 0) or 0) for job in self.jobs.values())
            for (job_id, field), (amount, _) in self.pending.items():
                if job_id in self.jobs:
                    ours[field] -= amount
        return theirs == ours

    def _take_in(self, jobs=None, talk=()):
        """Read the counters again and bring memory in line with them: of
        the jobs named, or of all of them. A job that has appeared in the
        backend is fetched, one that has gone is dropped; nothing else is
        read. `talk` names jobs whose comments are known to have changed."""
        with self._writing:   # nothing of ours is on its way to the backend while we read it
            for attempt in (1, 2, 3):
                with self.lock:
                    mark, known = self.writes, set(self.jobs)
                counters = self.backend.counters(None if jobs is None else sorted(jobs))
                new = sorted(job_id for job_id in counters if job_id not in known)
                fresh = self.backend.get_jobs(new) if new else []
                with self.lock:
                    if self.writes != mark:
                        continue   # this process posted or removed something meanwhile: what was read may predate it
                    for job_id in (known if jobs is None else known.intersection(jobs)):
                        if job_id not in counters:
                            self._forget(job_id)
                    for job in fresh:
                        self.jobs[job["id"]] = dict(job)
                    for job_id, values in counters.items():
                        job = self.jobs.get(job_id)
                        if job is None:
                            continue
                        for field in self.COUNTED:
                            waiting = self.pending.get((job_id, field))
                            total = values[field] + (waiting[0] if waiting else 0)
                            job[field] = total if not waiting or waiting[1] is None else min(total, waiting[1])
                        if "resolved" in values:   # resolved or reopened through another process
                            job["resolved"] = values["resolved"]
                        if values["comment_count"] != job.get("comment_count", 0) or job_id in talk:
                            job["comment_count"] = values["comment_count"]
                            self.comments.pop(job_id, None)   # someone else commented: fetch again
                    if jobs is None:
                        self.last_refresh = time.time()
                    return

    def _forget(self, job_id):
        """Drop a job from memory. Call with the lock held."""
        self.jobs.pop(job_id, None)
        self.comments.pop(job_id, None)
        for key in [k for k in self.pending if k[0] == job_id]:
            del self.pending[key]

    def _keep_in_step(self):
        while True:
            time.sleep(min(self.flush_seconds, self.refresh_seconds))
            try:
                if time.time() - self.last_refresh >= self.refresh_seconds:
                    self.refresh()
                else:
                    self.flush()
            except StorageError as exc:
                sys.stderr.write("storage not reachable, serving from memory: %s\n" % exc)
                self.last_refresh = time.time()   # try again a full interval later
            except Exception as exc:  # never let the keeper die
                sys.stderr.write("job cache error: %r\n" % (exc,))

    # ---- the JobStorage interface -----------------------------------------

    def list_jobs(self):
        self._look()
        with self.lock:
            return sorted(self.jobs.values(), key=lambda job: job["id"], reverse=True)

    def count_jobs(self):
        self._look()
        with self.lock:
            return len(self.jobs)

    def counters(self, job_ids=None):
        wanted = None if job_ids is None else set(job_ids)
        with self.lock:
            return dict((job_id, dict((f, int(job.get(f, 0) or 0))
                                      for f in ("views", "likes", "dislikes", "comment_count", "resolved")))
                        for job_id, job in self.jobs.items() if wanted is None or job_id in wanted)

    def _held(self, job_id):
        """The job as memory has it, and its comments if they are there: (job, comments), either may be None."""
        self._look()
        with self.lock:
            job, comments = self.jobs.get(job_id), self.comments.get(job_id)
        if job is None and self.cache is not None:
            # Not known here. It may have been posted through another process
            # a moment ago, so ask for news before saying it does not exist.
            self._look(force=True)
            with self.lock:
                job, comments = self.jobs.get(job_id), self.comments.get(job_id)
        return job, comments

    def peek_job(self, job_id):
        job = self._held(job_id)[0]
        return None if job is None else dict(job)

    def get_jobs(self, job_ids):
        return [job for job in (self.peek_job(job_id) for job_id in job_ids) if job is not None]

    def get_job(self, job_id):
        job, comments = self._held(job_id)
        if job is None:
            return None
        if comments is None:
            comments = self.backend.get_comments(job_id) if job.get("comment_count") else []
            self._remember_comments(job_id, comments)
        return dict(job, comments=comments)

    def get_comments(self, job_id):
        return list((self.get_job(job_id) or {}).get("comments") or [])

    def _remember_comments(self, job_id, comments):
        with self.lock:
            self.comments.pop(job_id, None)
            self.comments[job_id] = comments
            while len(self.comments) > self.COMMENTS_KEPT_FOR:
                self.comments.pop(next(iter(self.comments)))   # oldest entry first

    def add_job(self, job):
        self.backend.add_job(job)
        comments = list(job.get("comments") or [])
        summary = dict((key, value) for key, value in job.items() if key != "comments")
        for field in self.COUNTED:
            summary[field] = int(job.get(field, 0))
        summary["comment_count"] = len(comments)
        with self.lock:
            self.jobs[job["id"]] = summary
            self.writes += 1
        self._remember_comments(job["id"], comments)
        self._announce(jobs=[job["id"]])

    def delete_job(self, job_id):
        with self.lock:
            cached, comments = self.jobs.get(job_id), self.comments.get(job_id)
        if cached is None:
            removed = self.backend.delete_job(job_id)   # not known here: the backend says what it was
        else:
            # What it was is known here, all but its comments perhaps, so
            # the backend need only remove it. (Whoever does not want the
            # job back calls drop_job, and spares the comments too.)
            if comments is None:
                comments = self.backend.get_comments(job_id) if cached.get("comment_count") else []
            self.backend.drop_job(job_id)
            removed = dict(cached, comments=comments)
        with self.lock:
            self._forget(job_id)
            self.writes += 1
        self._announce(jobs=[job_id])
        return removed

    def drop_job(self, job_id):
        existed = self.backend.drop_job(job_id)
        with self.lock:
            existed = self.jobs.get(job_id) is not None or existed
            self._forget(job_id)
            self.writes += 1
        self._announce(jobs=[job_id])
        return existed

    def attached_media(self):
        with self.lock:
            return set(item["file"] for job in self.jobs.values() for item in job.get("media") or [])

    def bump(self, job_id, field, amount=1, limit=None):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return None
            current = int(job.get(field, 0))
            if limit is not None and current >= limit:
                return job
            total = current + amount if limit is None else min(current + amount, limit)
            job[field] = total
            waiting = self.pending.get((job_id, field))
            self.pending[(job_id, field)] = [(waiting[0] if waiting else 0) + (total - current), limit]
        if self.write_through:
            try:
                self.flush()
            except StorageError as exc:   # kept in memory and tried again with the next one
                sys.stderr.write("counter not written yet: %s\n" % exc)
        return job

    def add_comment(self, job_id, comment, keep):
        with self.lock:
            if job_id not in self.jobs:
                return None
        comments = self.backend.append_comment(job_id, comment, keep)
        if comments is None:
            return None
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return None
            job["comment_count"] = len(comments)
            self.writes += 1
        self._remember_comments(job_id, comments)
        self._announce(talk=[job_id])
        return dict(job, comments=comments)

    def set_resolved(self, job_id, when):
        with self.lock:
            if job_id not in self.jobs:
                return None
        if self.backend.set_resolved(job_id, when) is None:
            return None
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return None
            job["resolved"] = int(when)
            self.writes += 1
            job = dict(job)
        self._announce(jobs=[job_id])
        return job

    def close(self):
        try:
            self.flush()
        except StorageError as exc:
            sys.stderr.write("could not write the last counters: %s\n" % exc)
        self.backend.close()


class CachedMediaStorage(MediaStorage):
    """Attachments read from a slower backend are kept on local disk.

    An attachment never changes once stored, so a local copy is always right.
    Each one is fetched from the backend once; after that it is served from
    disk. The local copies are a cache and nothing more: when they outgrow
    `max_bytes` the least recently used are deleted, and all of them can be
    deleted at any time without losing anything.
    """

    TOUCH_SECONDS = 3600   # a copy is marked as used at most this often: a view is not a disk write

    def __init__(self, backend, local, max_bytes):
        self.backend = backend
        self.local = local              # a MediaFiles directory
        self.max_bytes = max_bytes
        self.lock = threading.Lock()
        self.fetching = {}              # name -> lock, while that attachment is being fetched from the backend

    def put(self, name, chunks, created=None):
        return self._put(name, chunks, created, self.backend.put)

    def put_new(self, name, chunks, created=None):
        return self._put(name, chunks, created, self.backend.put_new)

    def _put(self, name, chunks, created, store):
        self.local.put(name, chunks)    # to disk first: the upload is not held in memory
        try:
            reader = self.local.reader(name)
            try:
                store(name, _reader_chunks(reader), created)
            finally:
                reader.close()
        except Exception:
            self.local.delete(name)
            raise
        self._trim()
        return name

    def _local(self, name):
        local = self.local.reader(name)
        if local is not None:
            try:   # mark as recently used, unless it was so marked not long ago
                if time.time() - os.fstat(local.handle.fileno()).st_mtime > self.TOUCH_SECONDS:
                    os.utime(os.path.join(self.local.root, name), None)
            except (OSError, AttributeError):
                pass
        return local

    def reader(self, name):
        local = self._local(name)
        if local is not None:
            return local
        # One fetch per attachment at a time: whoever else wants it meanwhile
        # waits here and then finds the copy the first one made.
        with self.lock:
            gate = self.fetching.setdefault(name, threading.Lock())
        try:
            with gate:
                local = self.local.reader(name)
                if local is not None:
                    return local
                remote = self.backend.reader(name)
                if remote is None:
                    return None
                try:
                    self.local.put(name, _reader_chunks(remote))
                except OSError:
                    return remote                # disk trouble: serve straight from the backend
                remote.close()
        finally:
            with self.lock:
                self.fetching.pop(name, None)
        self._trim()
        return self.local.reader(name) or self.backend.reader(name)

    def exists(self, name):
        return self.local.exists(name) or self.backend.exists(name)

    def delete(self, name):
        self.local.delete(name)
        self.backend.delete(name)

    def delete_many(self, names):
        for name in names:
            self.local.delete(name)
        self.backend.delete_many(names)

    def entries(self):
        return self.backend.entries()

    def sizes(self, names):
        # A local copy is the attachment itself, so its size is the answer;
        # only what is not here is asked of the backend.
        found = self.local.sizes(names)
        missing = [name for name in names if name not in found]
        if missing:
            found.update(self.backend.sizes(missing))
        return found

    def unattached(self, attached):
        return self.backend.unattached(attached)

    def attached_bytes(self, attached):
        return self.backend.attached_bytes(attached)

    def sweep(self, keep, older_than_seconds):
        self.backend.sweep(keep, older_than_seconds)
        self.local.sweep(keep, older_than_seconds)

    def _trim(self):
        with self.lock:
            entries = self.local.entries()
            total = sum(size for _, size, _ in entries)
            for name, size, _ in sorted(entries, key=lambda entry: entry[2]):
                if total <= self.max_bytes:
                    break
                self.local.delete(name)
                total -= size


# ---- people: who has done how much -------------------------------------------

PROFILE_COUNTS = ("posts", "comments", "likes", "dislikes")


class ProfileStorage(object):
    """What each visitor has done on the board, one record per visitor:

      id          str   the visitor's id (board.visitor_id): never sent out
      name        str   the name they last used, may be ""
      posts       int   jobs they posted         } what they did, counted up
      comments    int   comments they wrote      } and never down, also when
      likes       int   likes they gave          } the job itself has gone
      dislikes    int   dislikes they gave       }
      first_seen  int   unix seconds
      last_seen   int   unix seconds

    The board works without one: it then knows people only by the jobs of
    theirs that are still on it.
    """

    def ready(self):
        """Whether activity can be kept at the moment (a database may lack the table)."""
        return True

    def all_profiles(self):
        """Return every record, as a list of dicts."""
        raise NotImplementedError

    def add_activity(self, changes):
        """Add to the records, creating those that are missing.

        `changes` is a list of (id, name, counts, when): counts is a dict of
        PROFILE_COUNTS to add, name replaces the stored one unless it is "".
        """
        raise NotImplementedError

    def remove_profiles(self, ids):
        """Forget these records."""
        raise NotImplementedError

    def totals(self):
        """Return {"people": how many records, and each of PROFILE_COUNTS
        summed over all of them}, if the backend can work that out for less
        than all_profiles() costs. Otherwise None, which is the default."""
        return None

    def close(self):
        """Called once at shutdown."""


def _apply_activity(record, name, counts, when):
    for field in PROFILE_COUNTS:
        record[field] = int(record.get(field, 0)) + int(counts.get(field, 0))
    record["name"] = name or record.get("name") or ""
    record["first_seen"] = int(record.get("first_seen") or when)
    record["last_seen"] = max(int(record.get("last_seen") or 0), int(when))


class FileProfileStorage(ProfileStorage):
    """All records in one JSON file, rewritten whole. It is small (a few
    hundred bytes a person, and the number of people is capped) and written
    only in batches, by CachedProfileStorage."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.people = {}
        try:
            with open(path, encoding="utf-8") as handle:
                loaded = json.load(handle)
            self.people = dict((str(key), value) for key, value in loaded.items() if isinstance(value, dict))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as exc:
            sys.stderr.write("starting with no people: %s could not be read: %s\n" % (path, exc))

    def all_profiles(self):
        with self.lock:
            return [dict(record, id=key) for key, record in self.people.items()]

    def _write(self):
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        tmp = "%s.tmp-%s" % (self.path, secrets.token_hex(4))
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(self.people, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        except OSError as exc:
            _remove_quietly(tmp)
            raise StorageError("could not save %s: %s" % (self.path, exc))

    def add_activity(self, changes):
        with self.lock:
            for profile_id, name, counts, when in changes:
                _apply_activity(self.people.setdefault(str(profile_id), {}), name, counts, when)
            self._write()

    def remove_profiles(self, ids):
        with self.lock:
            for profile_id in ids:
                self.people.pop(profile_id, None)
            self._write()


class CachedProfileStorage(ProfileStorage):
    """Every record held in memory, in front of a file or a database.

    Something a visitor does is noted in memory at once and written to the
    backend in batches, every `flush_seconds` and at shutdown, so a like is
    never a disk write or a trip to the database. Every `refresh_seconds`
    the backend is asked what its records add up to, and if that is not what
    memory adds up to (another worker process wrote some) they are read
    again, which is how several processes come to agree; the list of people
    may lag by that much and nothing depends on it being exact.

    At most `keep` people are remembered. Past that, those who did least go
    first (the longest-idle among equals), so a flood of one-off visitors
    cannot push out the people who actually use the board.
    """

    FULL_READ_EVERY = 10   # every so many refreshes the records are read whatever the totals say

    def __init__(self, backend, keep=2000, flush_seconds=20, refresh_seconds=60):
        self.backend = backend
        self.refreshes = -1   # so that the first one, with nothing in memory yet, reads everything
        self.keep = max(1, int(keep))
        self.write_through = float(flush_seconds) <= 0   # see CachedJobStorage
        self.flush_seconds = max(0.5, float(flush_seconds))
        self.refresh_seconds = max(1.0, float(refresh_seconds))
        self.lock = threading.RLock()
        self.people = {}      # id -> record
        self.pending = {}     # id -> [name, counts, when] still to be written
        self.last_refresh = 0.0
        try:
            self.refresh()
        except StorageError as exc:
            sys.stderr.write("people not loaded yet: %s\n" % exc)
        worker = threading.Thread(target=self._keep_in_step, name="people-cache")
        worker.daemon = True
        worker.start()

    def ready(self):
        return self.backend.ready()

    def all_profiles(self):
        with self.lock:
            return [dict(record, id=key) for key, record in self.people.items()]

    def add_activity(self, changes):
        if not self.backend.ready():
            return   # nowhere to keep it: better not to show what would vanish again
        with self.lock:
            for profile_id, name, counts, when in changes:
                _apply_activity(self.people.setdefault(profile_id, {}), name, counts, when)
                waiting = self.pending.setdefault(profile_id, ["", {}, 0])
                for field in PROFILE_COUNTS:
                    waiting[1][field] = waiting[1].get(field, 0) + int(counts.get(field, 0))
                waiting[0] = name or waiting[0]
                waiting[2] = max(waiting[2], int(when))
            if len(self.people) > self.keep + max(20, self.keep // 10):
                self._forget_the_least_active()
        if self.write_through:
            try:
                self.flush()
            except StorageError as exc:
                sys.stderr.write("activity not written yet: %s\n" % exc)

    def _forget_the_least_active(self):
        """Call with the lock held. Returns the ids dropped."""
        def standing(item):
            return (sum(int(item[1].get(field, 0)) for field in PROFILE_COUNTS), int(item[1].get("last_seen") or 0))
        ranked = sorted(self.people.items(), key=standing, reverse=True)
        dropped = [key for key, _ in ranked[self.keep:]]
        for key in dropped:
            del self.people[key]
            self.pending.pop(key, None)
        return dropped

    def remove_profiles(self, ids):
        with self.lock:
            for profile_id in ids:
                self.people.pop(profile_id, None)
                self.pending.pop(profile_id, None)
        self.backend.remove_profiles(ids)

    def flush(self):
        """Write what has been noted since the last flush."""
        with self.lock:
            pending, self.pending = self.pending, {}
        if not pending:
            return
        try:
            self.backend.add_activity([(key, name, counts, when) for key, (name, counts, when) in pending.items()])
        except StorageError:
            with self.lock:   # keep it for the next try, under whatever arrived meanwhile
                for key, (name, counts, when) in pending.items():
                    newer = self.pending.get(key)
                    if newer is not None:
                        for field in PROFILE_COUNTS:
                            counts[field] = counts.get(field, 0) + newer[1].get(field, 0)
                        name, when = newer[0] or name, max(when, newer[2])
                    self.pending[key] = [name, counts, when]
            raise

    def _in_step(self):
        """Whether the backend's records add up to what memory holds, less
        what is still waiting to be written. If so, nobody else has written
        any, and there is nothing to read."""
        theirs = self.backend.totals() if self.backend.ready() else None
        if theirs is None:
            return False
        with self.lock:
            ours = dict((field, 0) for field in PROFILE_COUNTS + ("people",))
            for key, record in self.people.items():
                waiting = self.pending.get(key, ("", {}, 0))[1]
                written = [int(record.get(field, 0)) - waiting.get(field, 0) for field in PROFILE_COUNTS]
                if any(written):   # someone only waiting to be written is not there yet
                    ours["people"] += 1
                    for field, amount in zip(PROFILE_COUNTS, written):
                        ours[field] += amount
        return theirs == ours

    def refresh(self):
        """Write what is waiting; then, unless the backend holds just what
        memory does, read everything again. Either way keep to the cap."""
        self.flush()
        self.refreshes += 1
        if self.refreshes % self.FULL_READ_EVERY == 0 or not self._in_step():
            fresh = dict((record["id"], dict((k, v) for k, v in record.items() if k != "id"))
                         for record in self.backend.all_profiles()) if self.backend.ready() else {}
            with self.lock:
                for key, (name, counts, when) in self.pending.items():   # noted while we were reading
                    _apply_activity(fresh.setdefault(key, {}), name, counts, when)
                self.people = fresh
        with self.lock:
            dropped = self._forget_the_least_active() if len(self.people) > self.keep else []
            self.last_refresh = time.time()
        if dropped:
            self.backend.remove_profiles(dropped)

    def _keep_in_step(self):
        while True:
            time.sleep(min(self.flush_seconds, self.refresh_seconds))
            try:
                if time.time() - self.last_refresh >= self.refresh_seconds:
                    self.refresh()
                else:
                    self.flush()
            except StorageError as exc:
                sys.stderr.write("people not saved yet, will try again: %s\n" % exc)
                self.last_refresh = time.time()
            except Exception as exc:  # never let the keeper die
                sys.stderr.write("people cache error: %r\n" % (exc,))

    def close(self):
        try:
            self.flush()
        except StorageError as exc:
            sys.stderr.write("could not write the last activity: %s\n" % exc)
        self.backend.close()


def make_profiles(kind, data_dir, env=None, jobs=None, keep=2000):
    """Build the record of people for a backend name.

    `jobs` is the job storage made by make_storage for the same backend; a
    database backend borrows its connections instead of opening more.
    """
    env = os.environ if env is None else env
    if kind == "file":
        backend = FileProfileStorage(os.path.join(data_dir, "profiles.json"))
    elif kind in ("mysql", "sqlite"):
        from . import storage_sql
        backend = storage_sql.make_profiles(kind, data_dir, env, jobs)
    else:
        raise SystemExit("Unknown HANDYMAN_STORAGE %r. Available: file, mysql, sqlite" % kind)
    # Written in batches every 20 seconds; at once where the counters are too (HANDYMAN_CACHE_FLUSH_SECONDS=0).
    at_once = float(env.get("HANDYMAN_CACHE_FLUSH_SECONDS") or 20) <= 0
    return CachedProfileStorage(backend, keep=keep, flush_seconds=0 if at_once else 20,
                                refresh_seconds=float(env.get("HANDYMAN_CACHE_REFRESH_SECONDS", "60")))


# ---- accounts: who has signed in, and from which browsers ----------------------

class UserStorage(object):
    """People who signed in, and the browsers they did it from.

    A user:
      id         str   64 hex, made at their first sign-in; never sent out.
                       Jobs they post while signed in carry it as `owner`.
      wa         str   the id WhatsApp gives this person, may be ""
      phone      str   their number, digits with country code; "" if WhatsApp withheld it
      name       str   the name they go by: their WhatsApp profile name when the
                       account was made, until they choose another; may be ""
      created    int   unix seconds
      last_seen  int   unix seconds of the last sign-in
      sealed     str   only on a site that was given a secret (Seals, above), and
                       only as a backend keeps it: wa, phone and name sealed
                       into one text, with those three then kept empty. Absent
                       or "" otherwise. CachedUserStorage opens and seals; a
                       backend only keeps what it is handed.

    A session, one per browser that ever signed in:
      browser    str   the browser's id (board.visitor_id)
      user_id    str   whose it is
      active     int   1 while signed in there, 0 once signed out
      created    int   unix seconds
      used       int   unix seconds when that browser last used the board
                       signed in, to within a few minutes. A sign-in that
                       goes unused for longer than the site allows is signed
                       out (CachedUserStorage). 0 or absent on one made
                       before this was kept: then `created` stands in.

    A signed-out session is kept, because what that browser posted before it
    signed in stays its user's. The board works without any of this: nobody
    can sign in then, and everything else is as it always was.
    """

    def ready(self):
        """Whether accounts can be kept at the moment (a database may lack the tables)."""
        return True

    def load(self):
        """Return (users, sessions): every one of each, as lists of dicts."""
        raise NotImplementedError

    def save(self, users=(), sessions=()):
        """Store these, replacing those with the same id or browser."""
        raise NotImplementedError

    def remove(self, user_ids=(), browsers=()):
        """Forget these users with all their sessions, and these single sessions."""
        raise NotImplementedError

    def seals_kept(self):
        """Whether a user's `sealed` text is kept at the moment (a database
        may lack the column for it)."""
        return True

    def uses_kept(self):
        """Whether a session's `used` time is kept at the moment (a database
        may lack the column for it). Where it is not, no sign-in lapses:
        there is nothing to tell an unused one by."""
        return True

    def replace_users(self, changes):
        """For each (before, after) in `changes`: store the user `after` in
        place of `before`, but only if what is stored still is `before` in
        its wa, phone, name and sealed. Returns how many were replaced.

        This is how users are brought from one way of being kept to another
        (sealed, sealed with a newer secret, plain again) while the site
        runs and other copies of it write: a user someone changed in the
        meantime is left alone. A backend that cannot promise that leaves
        this as it is, which returns None for "none, and not for want of
        trying"; its users change form when they are next saved."""
        return None

    def close(self):
        """Called once at shutdown."""


SEALED_FIELDS = ("wa", "phone", "name")   # what of a user is sealed, on a site with a secret
SEALED_MOST = 1024                        # characters of a seal that every backend keeps


def _same_user(stored, before):
    return all(str(stored.get(field) or "") == str(before.get(field) or "") for field in SEALED_FIELDS + ("sealed",))


class FileUserStorage(UserStorage):
    """Everything in one JSON file, read whole and rewritten whole. It is
    small (a few hundred bytes a person, and the number of people is capped)
    and changes only when someone signs in or out."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def _read(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                loaded = json.load(handle)
            users, sessions = loaded.get("users"), loaded.get("sessions")
            return (dict((str(k), v) for k, v in users.items() if isinstance(v, dict)),
                    dict((str(k), v) for k, v in sessions.items() if isinstance(v, dict)))
        except FileNotFoundError:
            return {}, {}
        except (ValueError, AttributeError) as exc:
            # Not ours any more (cut short, or edited by hand): start again
            # rather than refuse every sign-in from now on.
            sys.stderr.write("starting with no accounts: %s could not be understood: %s\n" % (self.path, exc))
            return {}, {}
        except OSError as exc:
            raise StorageError("%s could not be read: %s" % (self.path, exc))

    def _write(self, users, sessions):
        folder = os.path.dirname(self.path)
        tmp = "%s.tmp-%s" % (self.path, secrets.token_hex(4))
        try:
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump({"users": users, "sessions": sessions}, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        except OSError as exc:
            _remove_quietly(tmp)
            raise StorageError("could not save %s: %s" % (self.path, exc))

    def load(self):
        with self.lock:
            users, sessions = self._read()
        return ([dict(user, id=key) for key, user in users.items()],
                [dict(session, browser=key) for key, session in sessions.items()])

    def save(self, users=(), sessions=()):
        with self.lock:
            have_users, have_sessions = self._read()
            for user in users:
                have_users[str(user["id"])] = dict((k, v) for k, v in user.items() if k != "id")
            for session in sessions:
                have_sessions[str(session["browser"])] = dict((k, v) for k, v in session.items() if k != "browser")
            self._write(have_users, have_sessions)

    def remove(self, user_ids=(), browsers=()):
        with self.lock:
            users, sessions = self._read()
            gone = set(user_ids)
            for user_id in gone:
                users.pop(user_id, None)
            for browser in [b for b, s in sessions.items() if b in set(browsers) or s.get("user_id") in gone]:
                del sessions[browser]
            self._write(users, sessions)

    def replace_users(self, changes):
        with self.lock:
            users, sessions = self._read()
            replaced = 0
            for before, after in changes:
                stored = users.get(str(before["id"]))
                if stored is not None and _same_user(stored, before):
                    users[str(after["id"])] = dict((k, v) for k, v in after.items() if k != "id")
                    replaced += 1
            if replaced:
                self._write(users, sessions)
        return replaced


class CachedUserStorage(object):
    """Every user and session held in memory, in front of a file or a database,
    and the handful of questions the board asks of them.

    Asking who a browser belongs to happens on every request, so it must not
    be a trip to the database. Signing in and out are rare and go straight to
    the backend. Whenever one process changes something it bumps a number in
    the shared cache; the others notice within `CHECK_SECONDS` and read
    everything again, which is small. Without a shared cache each process
    reads again every `refresh_seconds`.

    At most `keep` users are remembered (the one who signed in longest ago
    goes first) and `browsers_each` sessions per user (signed-out ones first,
    then the oldest).

    On a site that was given a secret (`seals`: Seals, above) a user's
    WhatsApp id, number and name are handed to the backend sealed, and
    opened again when read: see "sealed and opened" below. In memory, and to
    the board, a user is the same either way.
    """

    CHECK_SECONDS = 1.0
    VERSION_KEY = "users:version"
    SEAL_AT_ONCE = 50   # users brought to the form the settings ask for, each time all are read
    IDLE_SECONDS = 3600   # a sign-in not used for this long is signed out; the owner asked for an hour (January 2027)
    NOTED_EVERY = 300     # how often, at most, a browser's use of the board is written down

    def __init__(self, backend, cache=None, keep=5000, browsers_each=8, refresh_seconds=60, seals=None, idle_seconds=None):
        self.backend = backend
        self.cache = cache
        # 0 means a sign-in never lapses, as it was before there was a limit.
        self.idle_seconds = max(0, int(self.IDLE_SECONDS if idle_seconds is None else idle_seconds))
        self.noted_every = min(self.NOTED_EVERY, max(1, self.idle_seconds // 12)) if self.idle_seconds else 0
        self.seals = seals or Seals()   # with no secret: everything kept as it always was
        self.shut = {}        # id -> the seal of a user this site cannot open
        self.waiting = set()  # ids of users not yet kept the way the settings ask
        self.keep = max(1, int(keep))
        self.browsers_each = max(1, int(browsers_each))
        self.refresh_seconds = max(1.0, float(refresh_seconds))
        self.lock = threading.RLock()
        self._catching_up = threading.Lock()
        self._refreshing = threading.Lock()
        self.users = {}       # id -> user
        self.sessions = {}    # browser -> session
        self.loaded_at = 0.0
        self.last_check = 0.0
        self.seen_version = self._shared_version()
        self._load()

    # ---- staying in step -------------------------------------------------------

    def _shared_version(self):
        if self.cache is None:
            return 0
        try:
            return int(self.cache.get(self.VERSION_KEY) or 0)
        except Exception:
            return 0

    def _announce(self):
        """Tell the other processes that something changed."""
        if self.cache is None:
            return
        try:
            version = int(self.cache.incr(self.VERSION_KEY))
        except Exception:
            return
        if version == self.seen_version + 1:   # ours alone; otherwise the next look catches up
            self.seen_version = version

    def _load(self):
        """Read everything again. On trouble, keep what is in memory."""
        try:
            for _ in range(2):
                users, sessions = self.backend.load() if self.backend.ready() else ([], [])
                users, shut, waiting, overtaken = self._opened(users)
                if not overtaken:
                    break   # otherwise another copy changed some of them as we read: what it wrote is read, once more
        except StorageError as exc:
            sys.stderr.write("accounts not read, keeping what is in memory: %s\n" % exc)
            users = None
        with self.lock:
            if users is not None:
                self.users = dict((user["id"], dict(user)) for user in users)
                self.sessions = dict((session["browser"], dict(session)) for session in sessions
                                     if session.get("user_id") in self.users)
                if sorted(shut) != sorted(self.shut) and shut:
                    sys.stderr.write(
                        "%d account(s) are sealed and cannot be opened here: %s (their key id: %s; this site holds: %s). "
                        "They stay signed in where they are, without their name and number, and nobody new can "
                        "sign in, until they can be opened again\n"
                        % (len(shut), NO_CIPHER if self.seals.no_cipher else
                           "HANDYMAN_SECRET or HANDYMAN_SECRET_OLD has to be the secret they were sealed with",
                           ", ".join(sorted(set(key_id_of(seal) or "?" for seal in shut.values()))),
                           ", ".join(self.seals.key_ids()) or "none"))
                self.shut, self.waiting = shut, waiting
            self.loaded_at = time.time()

    # ---- sealed and opened ---------------------------------------------------------
    #
    # A backend keeps a user in one of two forms: plain (wa, phone and name
    # as they are), or sealed (those three empty, and all of them inside
    # `sealed`, which only the site's secret opens). Which one the site
    # writes is decided by its settings: sealed with HANDYMAN_SECRET, plain
    # without. What it can read is anything plain, and anything sealed with
    # HANDYMAN_SECRET or HANDYMAN_SECRET_OLD.
    #
    # So turning the secret on, changing it (the former one goes in
    # HANDYMAN_SECRET_OLD for a while) and turning it off again (the same)
    # need no step by hand and no moment at which everything changes: each
    # copy of the site reads whatever form a user is in, and each time it
    # reads them all it brings a few more to the form the settings ask for
    # (replace_users: only if nobody changed that user meanwhile). A user
    # is also written in that form whenever they are saved.
    #
    # A user sealed with a secret this site does not hold is "shut"; so is
    # every sealed user on a site that has the secret and not the package
    # that opens a seal. Nothing
    # of their wa, phone and name is known, so they cannot be recognised
    # when they sign in: while there is even one, nobody new is signed in
    # (ready), since that would give someone who has an account a second
    # one. A shut user's browsers stay signed in, and what they posted stays
    # theirs: a session names the account's id, which is not sealed. They
    # are never written back, so nothing is lost if the secret returns.

    def _opened(self, stored):
        """The users a backend handed over, as the board knows them. Returns
        (users, the shut ones as id -> seal, the ids of those that still
        wait to be kept the way the settings ask, whether another copy of
        the site changed some of them in the meantime)."""
        users, shut, waiting = [], {}, []
        for record in stored:
            user = dict((key, value) for key, value in record.items() if key != "sealed")
            seal = record.get("sealed") or ""
            if seal:
                fields, which = self.seals.open(user["id"], seal)
                if fields is None:
                    shut[user["id"]] = seal
                    fields = {}
                elif which != "current":
                    waiting.append((record, user))
                user.update((field, fields.get(field, "")) for field in SEALED_FIELDS)
            elif self.seals.wanted() and any(user.get(field) for field in SEALED_FIELDS):
                waiting.append((record, user))   # also where it cannot be sealed yet: health then says why
            users.append(user)
        still = set(user["id"] for _, user in waiting)
        if shut or not waiting:
            return users, shut, still, False   # with one shut, the secrets are not what they should be: write nothing
        changes = [(record, self._kept(user)) for record, user in waiting[:self.SEAL_AT_ONCE]]
        changes = [(before, after) for before, after in changes if (after.get("sealed") or "") != (before.get("sealed") or "")]
        if not changes:
            return users, shut, still, False   # nothing here can seal them (no package, no column): they wait
        try:
            replaced = self.backend.replace_users(changes)
        except StorageError as exc:   # the next reading tries again
            sys.stderr.write("accounts not brought to the form the settings ask for yet: %s\n" % exc)
            replaced = None
        if replaced is None:
            return users, shut, still, False
        if replaced == len(changes):
            still -= set(after["id"] for _, after in changes)
        return users, shut, still, replaced < len(changes)   # some, and not known which: all of them wait until read again

    def _kept(self, user):
        """A user as the backend is to keep it."""
        plain = dict((key, value) for key, value in user.items() if key != "sealed")
        private = dict((field, str(user.get(field) or "")) for field in SEALED_FIELDS)
        if self.seals.on() and any(private.values()) and self.backend.seals_kept():
            seal = self.seals.seal(user["id"], private)
            if len(seal) <= SEALED_MOST:   # a seal cut short opens nothing: better kept plain than lost
                return dict(plain, wa="", phone="", name="", sealed=seal)
        return plain

    def _save(self, user, sessions=()):
        """Hand a user to the backend, and note whether they are now kept the way the settings ask."""
        kept = self._kept(user)
        self.backend.save([kept], list(sessions))
        with self.lock:
            if self.seals.wanted() and not kept.get("sealed") and any(kept.get(field) for field in SEALED_FIELDS):
                self.waiting.add(user["id"])
            else:
                self.waiting.discard(user["id"])

    def sealing(self):
        """What /api/health says of all this, or None on a site that has no
        secret and no sealed user: whether users are sealed from now on, how
        many are not yet kept the way the settings ask, and how many this
        site cannot open. Where it was given HANDYMAN_SECRET and is not
        sealing, also why not. Numbers and that one line, nothing of anyone."""
        self._look()   # what another copy of the site has done since counts too
        why_not = self.seals.why_not()
        if self.seals.on() and not self.backend.seals_kept():
            why_not = "the database has no column for it yet: run create-tables"
        with self.lock:
            if not (self.seals.given or self.shut or self.waiting):
                return None
            report = {"on": self.seals.on() and not why_not, "waiting": len(self.waiting), "unreadable": len(self.shut)}
        if why_not:
            report["off_because"] = why_not
        return report

    def _look(self, now=False):
        """Called before every answer: catch up if another process changed
        something, or if what is in memory has grown old. With `now` the
        shared number is asked for at once, not at most once a second."""
        moment = time.time()
        if moment - self.loaded_at >= self.refresh_seconds and self._refreshing.acquire(False):
            # Grown old: read again, but not while a visitor waits. Whoever
            # asks meanwhile gets what is in memory, which no one has said
            # is out of date.
            self.loaded_at = moment
            worker = threading.Thread(target=self._refresh, name="accounts-refresh")
            worker.daemon = True
            worker.start()
        if self.cache is None or (not now and moment - self.last_check < self.CHECK_SECONDS):
            return
        with self._catching_up:
            version = self._shared_version()
            if version != self.seen_version:
                self.seen_version = version
                self._load()   # another process says so: this one is worth waiting for
            self.last_check = time.time()

    def _refresh(self):
        try:
            self._load()
        finally:
            self._refreshing.release()

    # ---- what the board asks -----------------------------------------------------

    def ready(self):
        """Whether someone can sign in at the moment."""
        self._look()   # another copy may just have sealed a user with a secret this one was not given
        return self.backend.ready() and not self.shut

    def session(self, browser):
        """The session of a browser that is signed in, with its user under
        "user"; None if it never signed in or has signed out."""
        self._look()
        with self.lock:
            session = self.sessions.get(browser)
            if not session or not int(session.get("active") or 0):
                return None
            user = self.users.get(session["user_id"])
            found = dict(session, user=dict(user)) if user else None
        if found is None or not self._still_in_use(browser, found):
            return None
        return found

    # ---- a sign-in that is not used lapses -------------------------------------
    #
    # A browser that stays signed in for ever is a risk on a phone or a
    # computer that someone else picks up. So a sign-in counts as in use only
    # while the browser keeps coming back: one that has not asked the board
    # anything for idle_seconds is signed out, exactly as if it had signed
    # out itself (the session is kept, so what it posted stays its
    # account's, and is theirs to manage again once they sign back in).
    #
    # When a browser last used the board is written down at most every
    # noted_every seconds, so that reading the board signed in costs the
    # database nothing most of the time. Another copy of the site may have
    # seen the browser since this one last read the sessions, so before
    # anyone is signed out for not having been here, the sessions are read
    # again. No copy signs out someone another copy has just served.

    @staticmethod
    def _last_use(session):
        return int(session.get("used") or 0) or int(session.get("created") or 0)

    def _still_in_use(self, browser, session):
        """Whether this signed-in browser's sign-in still stands; notes that
        it was here just now. Signs it out if it has gone unused too long."""
        if not self.idle_seconds or not self.backend.uses_kept():
            return True
        now = time.time()
        last = self._last_use(session)
        if now - last > self.idle_seconds:
            self._load()   # everything read again: another copy of the site notes a use without telling the rest
            with self.lock:
                current = self.sessions.get(browser)
                active = bool(current) and bool(int(current.get("active") or 0))
                last = self._last_use(current) if active else 0
            if not active:
                return False
            if now - last > self.idle_seconds:
                try:
                    self._sign_out([browser])
                except StorageError as exc:   # not written down, and still not let in: the next try signs it out
                    sys.stderr.write("a sign-in that ran out could not be noted as signed out: %s\n" % exc)
                return False
        if now - last >= self.noted_every:
            self._note_use(browser, int(now))
        return True

    def _note_use(self, browser, when):
        """Write down that this browser used the board. Never a reason for
        what it asked to fail, and nothing other copies need telling of at
        once: they read it when they next read the sessions."""
        with self.lock:
            current = self.sessions.get(browser)
            if not current or not int(current.get("active") or 0):
                return
            noted = dict(current, used=when)
            self.sessions[browser] = noted   # first, so that a failure is not tried again with every request
        try:
            self.backend.save([], [noted])
        except StorageError as exc:
            sys.stderr.write("the use of a sign-in was not noted: %s\n" % exc)

    def browsers_of(self, user_id):
        """Every browser this user ever signed in from, signed out or not."""
        with self.lock:
            return [browser for browser, session in self.sessions.items() if session["user_id"] == user_id]

    def person(self, who):
        """The user a browser id belongs to, if it ever signed in; else the id as it came."""
        with self.lock:
            session = self.sessions.get(who)
            return session["user_id"] if session else who

    def count(self):
        with self.lock:
            return len(self.users)

    def user(self, user_id):
        """The user with this id, or None."""
        with self.lock:
            user = self.users.get(user_id)
            return dict(user) if user else None

    def rename(self, user_id, name):
        """Give a user the name they chose ("" for none). Returns the user, or None if there is none."""
        self._look(now=True)
        with self.lock:
            user = self.users.get(user_id)
            changed = dict(user, name=name) if user else None
        if changed is None:
            return None
        if user_id in self.shut:   # written now, it would be written without what the seal holds
            raise StorageError("That account is sealed and cannot be opened here, so it cannot be changed.")
        self._save(changed)
        with self.lock:
            if user_id in self.users:
                self.users[user_id] = changed
        self._announce()
        return dict(changed)

    def _find(self, wa, phone):
        """Call with the lock held. The earliest made wins, should there be two."""
        found = [user for user in self.users.values()
                 if (wa and user.get("wa") == wa) or (phone and user.get("phone") == phone)]
        return min(found, key=lambda user: (int(user.get("created") or 0), user["id"])) if found else None

    # ---- signing in and out --------------------------------------------------------

    def sign_in(self, wa, phone, name, browser, when):
        """Sign `browser` in as the person WhatsApp calls `wa` (or who has
        `phone`), making their account if this is the first time. Returns
        the user."""
        if not (wa or phone) or not browser:
            raise ValueError("a sign-in needs someone and a browser")
        self._look(now=True)   # another process may just have made this very account
        if self.shut:
            raise StorageError("Nobody can be signed in while there are sealed accounts that cannot be opened here.")
        with self.lock:
            known = self._find(wa, phone)
            user = dict(known) if known else {"id": secrets.token_hex(32), "created": int(when)}
            # The name is theirs to change, so WhatsApp's only fills an empty one.
            user.update(wa=wa or user.get("wa") or "", phone=phone or user.get("phone") or "",
                        name=user.get("name") or name or "", last_seen=int(when))
            before = self.sessions.get(browser) or {}
            session = {"browser": browser, "user_id": user["id"], "active": 1, "used": int(time.time()),
                       "created": int(before.get("created") or when) if before.get("user_id") == user["id"] else int(when)}
        self._save(user, [session])
        with self.lock:
            self.users[user["id"]] = user
            self.sessions[browser] = session
            dropped_users, dropped_browsers = self._over_the_caps(user["id"])
            self.waiting -= set(dropped_users)
        if dropped_users or dropped_browsers:
            try:
                self.backend.remove(dropped_users, dropped_browsers)
            except StorageError as exc:
                sys.stderr.write("could not forget old accounts: %s\n" % exc)
        self._announce()
        return dict(user)

    def _over_the_caps(self, user_id):
        """Call with the lock held. Drops from memory what is over the caps
        and returns (user ids, browsers) to drop from the backend too."""
        mine = sorted((s for s in self.sessions.values() if s["user_id"] == user_id),
                      key=lambda s: (int(s.get("active") or 0), int(s.get("created") or 0)))
        browsers = [s["browser"] for s in mine[:max(0, len(mine) - self.browsers_each)]]
        for browser in browsers:
            del self.sessions[browser]
        oldest = sorted(self.users.values(), key=lambda u: (int(u.get("last_seen") or 0), u["id"]))
        users = [u["id"] for u in oldest[:max(0, len(oldest) - self.keep)] if u["id"] != user_id]
        for gone in users:
            del self.users[gone]
        for browser in [b for b, s in self.sessions.items() if s["user_id"] in users]:
            del self.sessions[browser]
        return users, browsers

    def _sign_out(self, browsers):
        with self.lock:
            changed = [dict(self.sessions[b], active=0) for b in browsers
                       if b in self.sessions and int(self.sessions[b].get("active") or 0)]
        if not changed:
            return 0
        self.backend.save([], changed)
        with self.lock:
            for session in changed:
                if session["browser"] in self.sessions:
                    self.sessions[session["browser"]] = session
        self._announce()
        return len(changed)

    def sign_out(self, browser):
        """Sign this browser out. Returns whether it was signed in."""
        self._look(now=True)
        return bool(self._sign_out([browser]))

    def sign_out_everywhere(self, wa, phone):
        """Sign out every browser of the person WhatsApp calls `wa` (or who
        has `phone`). Returns how many were signed in, or None if they have
        no account."""
        self._look(now=True)
        with self.lock:
            user = self._find(wa, phone)
            browsers = self.browsers_of(user["id"]) if user else []
        return self._sign_out(browsers) if user else None

    def forget(self, wa="", phone="", user_id=""):
        """Erase an account with every session of it: the one with this
        id, or that of the person WhatsApp calls `wa` (or who has `phone`).
        Returns (the user id, the browsers they signed in from), so that
        what those ids own can be removed as well, or None if there is no
        such account."""
        self._look(now=True)
        with self.lock:
            user = self.users.get(user_id) if user_id else self._find(wa, phone)
            if user is None:
                return None
            user_id, browsers = user["id"], self.browsers_of(user["id"])
        self.backend.remove([user_id], browsers)
        with self.lock:
            self.users.pop(user_id, None)
            self.shut.pop(user_id, None)
            self.waiting.discard(user_id)
            for browser in browsers:
                self.sessions.pop(browser, None)
        self._announce()
        return user_id, browsers

    def close(self):
        self.backend.close()


def make_users(kind, data_dir, env=None, jobs=None, cache=None, keep=5000, browsers_each=8):
    """Build the record of accounts for a backend name.

    `jobs` is the job storage made by make_storage for the same backend (a
    database backend borrows its connections); `cache` is what several worker
    processes share, so that a sign-in through one is seen by the others.
    """
    env = os.environ if env is None else env
    if kind == "file":
        backend = FileUserStorage(os.path.join(data_dir, "users.json"))
    elif kind in ("mysql", "sqlite"):
        from . import storage_sql
        backend = storage_sql.make_users(kind, data_dir, env, jobs)
    else:
        raise SystemExit("Unknown HANDYMAN_STORAGE %r. Available: file, mysql, sqlite" % kind)
    return CachedUserStorage(backend, cache=cache, keep=keep, browsers_each=browsers_each,
                             refresh_seconds=float(env.get("HANDYMAN_CACHE_REFRESH_SECONDS", "60")),
                             seals=Seals.from_env(env), idle_seconds=sign_in_idle_seconds(env))


def sign_in_idle_seconds(env):
    """How long a sign-in may go unused before it is signed out, from
    HANDYMAN_SIGN_IN_IDLE_MINUTES: an hour unless the host says otherwise,
    0 for never. Something that is not a number counts as not said."""
    try:
        minutes = float(str(env.get("HANDYMAN_SIGN_IN_IDLE_MINUTES", "")).strip() or CachedUserStorage.IDLE_SECONDS / 60.0)
    except ValueError:
        minutes = CachedUserStorage.IDLE_SECONDS / 60.0
    return max(0, int(minutes * 60))


def make_job_storage(kind, data_dir):
    """Kept for code written before attachments had their own interface."""
    return make_storage(kind, data_dir)[0]


def copy_all(source_jobs, source_media, target_jobs, target_media):
    """Copy every job, with its counters, comments and attachments, from one
    backend to another. Oldest first, so the order of arrival is kept.
    Returns how many jobs were copied."""
    copied = 0
    for summary in reversed(source_jobs.list_jobs()):
        job = dict(source_jobs.get_job(summary["id"]))
        kept = []
        for item in job.get("media") or []:
            reader = source_media.reader(item["file"])
            if reader is None:
                continue  # the file is gone; keep the job, drop the broken link
            try:
                target_media.put(item["file"], _reader_chunks(reader))
            finally:
                reader.close()
            kept.append(item)
        job["media"] = kept
        target_jobs.add_job(job)
        copied += 1
    return copied


def _reader_chunks(reader, step=256 * 1024):
    offset = 0
    while offset < reader.size:
        chunk = reader.read(offset, step)
        if not chunk:
            break
        offset += len(chunk)
        yield chunk


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass
