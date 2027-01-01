"""The site as a WSGI application (handyman_kochi/wsgi.py): for hosts that
call the application with each request rather than let it listen on a port.

Four things are checked:
  - the pieces of wsgi.py itself, which turn what a host passes on back into
    a request and the handler's answer back into what a host expects;
  - the site served that way, end to end, by the standard library's own
    WSGI server;
  - what a host that runs the site as a function needs: two copies of the
    site that share nothing but the database must agree with each other;
  - what such a host runs when it builds the site, before any request: the
    command that gives the database the tables it lacks.
"""

import hashlib
import hmac
import io
import json
import os
import sqlite3
import sys
import unittest
from unittest import mock

import helpers
from helpers import ANU, BEN, CAT, HEALTH, NUMBER, OwnSiteCase, TempDirCase, a_post, jpeg, message, needs_cipher, until

from handyman_kochi import wsgi
from handyman_kochi.storage import CachedJobStorage, CachedProfileStorage, FileProfileStorage

# Serves handyman_kochi.wsgi:app on the port and address the tests chose, and
# stops cleanly when told to, as server.py does.
SERVE = ("import os, signal, sys\n"
         "from wsgiref.simple_server import WSGIRequestHandler, make_server\n"
         "from handyman_kochi.wsgi import app\n"
         "class Quiet(WSGIRequestHandler):\n"
         "    def log_message(self, *args): pass\n"
         "signal.signal(signal.SIGTERM, lambda *args: sys.exit(0))\n"
         "make_server(os.environ['HANDYMAN_HOST'], int(os.environ['HANDYMAN_PORT']), app, handler_class=Quiet).serve_forever()\n")
SIGNED_WITH = "made-up-for-these-tests"
KEPT_UNDER = "made-up-for-these-tests-" + "k" * 24
SIGNING = {"HANDYMAN_WHATSAPP_NUMBER": NUMBER, "HANDYMAN_WHATSAPP_APP_SECRET": SIGNED_WITH,
           "HANDYMAN_REQUIRE_SIGN_IN": "0"}   # these are about the bridge, on a board anyone may post on


def deliver(site, text, wa="IN.1111", phone="919847012345", name="Anu"):
    """A WhatsApp message to the board, as Meta delivers it."""
    body = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"display_phone_number": NUMBER, "phone_number_id": "42"},
        "contacts": [{"profile": {"name": name}, "user_id": wa, "wa_id": phone}],
        "messages": [{"from_user_id": wa, "from": phone, "id": "wamid.X", "timestamp": "1", "type": "text",
                      "text": {"body": text}}]}}]}]}).encode("utf-8")
    signature = "sha256=" + hmac.new(SIGNED_WITH.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return site.request("POST", "/api/whatsapp", body, headers={"Content-Type": "application/json", "X-Hub-Signature-256": signature})


class WsgiCase(OwnSiteCase):
    def wsgi_site(self, storage="file", data="data", wait=True, **env):
        site = self.site(storage, data=data, start=False, **env)
        site.command = [sys.executable, "-B", "-c", SERVE]
        return site.start(wait=wait)


# ---- the pieces ----------------------------------------------------------------

class ThePieces(unittest.TestCase):
    def environ(self, method="GET", path="/", query="", body=b"", **more):
        environ = {"REQUEST_METHOD": method, "PATH_INFO": path, "QUERY_STRING": query, "wsgi.input": io.BytesIO(body),
                   "SERVER_NAME": "board.example", "SERVER_PORT": "443", "wsgi.url_scheme": "https"}
        environ.update(more)
        return environ

    def lines(self, environ):
        return wsgi._request_bytes(environ).decode("latin-1").split("\r\n")

    def test_a_request_is_written_out_again_as_a_browser_would_send_it(self):
        lines = self.lines(self.environ("POST", "/api/jobs", "a=1&b=two", CONTENT_TYPE="application/json", CONTENT_LENGTH="12",
                                        HTTP_X_VISITOR="key", HTTP_X_FORWARDED_FOR="203.0.113.7", HTTP_HOST="board.example"))
        self.assertEqual(lines[0], "POST /api/jobs?a=1&b=two HTTP/1.1")
        self.assertEqual(sorted(lines[1:-2]), ["Connection: close", "Content-Length: 12", "Content-Type: application/json",
                                               "Host: board.example", "X-Forwarded-For: 203.0.113.7", "X-Visitor: key"])
        self.assertEqual(lines[-2:], ["", ""])

    def test_the_token_for_health_s_details_arrives_as_the_header_the_site_reads(self):
        self.assertIn("X-Health-Token: %s" % helpers.HEALTH_TOKEN,
                      self.lines(self.environ(path="/api/health", HTTP_X_HEALTH_TOKEN=helpers.HEALTH_TOKEN)))

    def test_the_path_is_encoded_again_and_nothing_can_add_a_line(self):
        self.assertEqual(self.lines(self.environ(path="/media/a b\xe0\xb4\x95.jpg"))[0], "GET /media/a%20b%E0%B4%95.jpg HTTP/1.1")
        self.assertEqual(self.lines(self.environ(path=""))[0], "GET / HTTP/1.1")
        self.assertEqual(self.lines(self.environ(path="/x", RAW_URI="/x?raw=1"))[0], "GET /x?raw=1 HTTP/1.1")
        self.assertEqual(self.lines(self.environ(path="/x", REQUEST_URI="http://evil.example/x"))[0], "GET /x HTTP/1.1")
        sneaky = self.lines(self.environ(path="/x\r\nX-Injected: 1", HTTP_X_VISITOR="key\r\nX-Injected: 2", REQUEST_METHOD="GET /y"))
        self.assertEqual(sneaky[0], "GETy /x%0D%0AX-Injected:%201 HTTP/1.1")       # one line still: the line breaks are encoded
        self.assertEqual([line for line in sneaky if line.startswith("X-Injected")], [])
        self.assertIn("X-Visitor: key  X-Injected: 2", sneaky)

    def test_the_site_answers_one_request_at_a_time_and_the_host_settles_expect(self):
        lines = self.lines(self.environ(HTTP_CONNECTION="keep-alive", HTTP_EXPECT="100-continue"))
        self.assertEqual(lines[1:-2], ["Connection: close"])

    def test_the_body_is_read_up_to_its_announced_length_and_no_further(self):
        incoming = wsgi._Incoming(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n", io.BytesIO(b"0123456789 and more than was announced"), 10)
        self.assertEqual([incoming.readline(), incoming.readline(), incoming.readline(), incoming.readline()],
                         [b"GET / HTTP/1.1\r\n", b"Host: x\r\n", b"\r\n", b""])
        self.assertEqual([incoming.read(4), incoming.read(100), incoming.read(5), incoming.read()], [b"0123", b"456789", b"", b""])
        short = wsgi._Incoming(b"", io.BytesIO(b"abc"), 10)       # the host had less than it said
        self.assertEqual([short.read(5), short.read(5)], [b"abc", b""])
        self.assertEqual(wsgi._Incoming(b"", None, 5).read(5), b"")

    def test_the_answer_is_split_into_status_headers_and_body(self):
        raw = (b"HTTP/1.1 201 Created\r\nServer: HandymanKochi\r\nDate: now\r\nContent-Type: application/json; charset=utf-8\r\n"
               b"Content-Length: 2\r\nConnection: close\r\nX-Content-Type-Options: nosniff\r\n\r\n{}\r\n\r\nmore")
        status, headers, body = wsgi._answer(raw)
        self.assertEqual((status, body), ("201 Created", b"{}\r\n\r\nmore"))
        # What is about the connection is the host's to say.
        self.assertEqual(headers, [("Content-Type", "application/json; charset=utf-8"), ("Content-Length", "2"),
                                   ("X-Content-Type-Options", "nosniff")])
        for nothing in (b"", b"garbage", b"HTTP/1.1 abc\r\n\r\n", b"HTTP/1.1 200 OK\r\nno end of headers"):
            with self.assertRaises(ValueError):
                wsgi._answer(nothing)

    def test_behind_a_host_s_own_edge_the_visitor_s_address_is_the_one_it_reports(self):
        from handyman_kochi import server

        class Asked(object):
            client_address = ("198.51.100.9", 4321)          # the host's edge, not this machine
            headers = {"X-Forwarded-For": "203.0.113.7"}
            from_local_proxy = server.Handler.from_local_proxy
            client_key = server.Handler.client_key
        self.assertEqual((Asked().from_local_proxy(), Asked().client_key()), (False, "198.51.100.9"))      # not believed by default
        with mock.patch.object(server, "TRUST_PROXY", True):
            self.assertEqual((Asked().from_local_proxy(), Asked().client_key()), (True, "203.0.113.7"))

    def test_loading_it_sets_nothing_up(self):
        code = ("import os, sys; import handyman_kochi.wsgi as w; import server; "
                "print(w.app is w.application is server.app, w.app._server, 'handyman_kochi.server' in sys.modules, "
                "sorted(m for m in ('pymysql', 'sqlite3', 'better_profanity', 'cryptography') if m in sys.modules))")
        with helpers.tempfile.TemporaryDirectory() as tmp:
            done = helpers.subprocess.run([sys.executable, "-B", "-c", code], cwd=helpers.ROOT, stdout=helpers.subprocess.PIPE,
                                          stderr=helpers.subprocess.PIPE, timeout=60,
                                          env=helpers.clean_environment(HANDYMAN_DATA=os.path.join(tmp, "data"), VERCEL="1"))
            self.assertEqual((done.returncode, done.stderr.decode(), done.stdout.decode().split("\n")[0]),
                             (0, "", "True None True []"))
            self.assertEqual(os.listdir(tmp), [])

    def test_a_fault_is_a_503_and_never_a_traceback(self):
        app, started = wsgi.Application(), []
        with mock.patch.object(app, "_site", side_effect=RuntimeError("the database is away")), \
                mock.patch.object(sys, "stderr", io.StringIO()) as log:
            body = b"".join(app(self.environ(), lambda status, headers: started.append((status, dict(headers)))))
        self.assertEqual(started[0][0], "503 Service Unavailable")
        self.assertEqual(started[0][1]["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(sorted(json.loads(body.decode("utf-8"))), ["error"])
        self.assertNotIn(b"database is away", body)
        self.assertIn("the database is away", log.getvalue())


class HostedDefaults(unittest.TestCase):
    """What differs on a host that runs the site as a function."""

    def test_vercel_and_the_setting_both_mean_hosted(self):
        for env, wanted in (({"VERCEL": "1"}, True), ({"HANDYMAN_SERVERLESS": "1"}, True), ({"HANDYMAN_SERVERLESS": "yes"}, True),
                            ({}, False), ({"HANDYMAN_SERVERLESS": "0"}, False), ({"VERCEL": ""}, False)):
            self.assertEqual(wsgi.hosted(env), wanted, env)

    def test_the_defaults(self):
        env = {"VERCEL": "1"}
        filled = wsgi.apply_hosted_defaults(env)
        self.assertEqual(filled, dict(wsgi.HOSTED_DEFAULTS))
        self.assertEqual(dict((key, env[key]) for key in filled), {
            "HANDYMAN_STORAGE": "mysql",                 # nothing on a disk that is forgotten
            "HANDYMAN_CACHE": "database",                # what the copies share
            "HANDYMAN_CACHE_FLUSH_SECONDS": "0",         # counters written at once
            "HANDYMAN_DATA": "/tmp/handyman-kochi",      # the one place such a host lets the site write
            "HANDYMAN_TRUST_PROXY": "1",
            "HANDYMAN_MAX_IMAGE_MB": "4", "HANDYMAN_MAX_AUDIO_MB": "4",
            "HANDYMAN_WHATSAPP_REPLY": "inline"})

    def test_what_was_set_by_hand_is_kept_and_elsewhere_nothing_is_touched(self):
        env = {"HANDYMAN_SERVERLESS": "1", "HANDYMAN_STORAGE": "sqlite", "HANDYMAN_MAX_IMAGE_MB": "2", "HANDYMAN_DATA": ""}
        filled = wsgi.apply_hosted_defaults(env)
        self.assertEqual((env["HANDYMAN_STORAGE"], env["HANDYMAN_MAX_IMAGE_MB"], env["HANDYMAN_DATA"]), ("sqlite", "2", "/tmp/handyman-kochi"))
        self.assertNotIn("HANDYMAN_STORAGE", filled)
        plain = {"HANDYMAN_STORAGE": "file"}
        self.assertEqual((wsgi.apply_hosted_defaults(plain), plain), ({}, {"HANDYMAN_STORAGE": "file"}))


class CountersWrittenAtOnce(TempDirCase):
    """Where the site may be stopped between requests, a count waiting in
    memory for its batch may never be written."""

    def test_a_like_is_in_the_backend_before_the_call_returns(self):
        backend = mock.Mock()
        backend.list_jobs.return_value = [{"id": "1", "title": "Tap", "likes": 0, "views": 0}]
        jobs = CachedJobStorage(backend, flush_seconds=0, refresh_seconds=3600)
        self.assertTrue(jobs.write_through)
        self.assertEqual(jobs.bump("1", "likes", 1, 101)["likes"], 1)
        backend.bump_many.assert_called_once_with([("1", "likes", 1, 101)])
        self.assertEqual(jobs.pending, {})
        batched = CachedJobStorage(backend, flush_seconds=20, refresh_seconds=3600)
        batched.bump("1", "views", 1)
        self.assertEqual((batched.write_through, list(batched.pending)), (False, [("1", "views")]))

    def test_a_backend_that_is_away_keeps_the_count_for_the_next_one(self):
        from handyman_kochi.storage import StorageError
        backend = mock.Mock()
        backend.list_jobs.return_value = [{"id": "1", "title": "Tap", "likes": 0}]
        backend.bump_many.side_effect = StorageError("away")
        jobs = CachedJobStorage(backend, flush_seconds=0, refresh_seconds=3600)
        with mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(jobs.bump("1", "likes", 1)["likes"], 1)      # the visitor still sees their like
        self.assertEqual(jobs.pending, {("1", "likes"): [1, None]})
        backend.bump_many.side_effect = None
        jobs.bump("1", "likes", 1)
        backend.bump_many.assert_called_with([("1", "likes", 2, None)])

    def test_activity_is_written_at_once_too(self):
        path = self.path("profiles.json")
        people = CachedProfileStorage(FileProfileStorage(path), flush_seconds=0, refresh_seconds=3600)
        people.add_activity([("anu", "Anu", {"posts": 1}, 100)])
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["anu"]["posts"], 1)


# ---- the site, served as a WSGI application ---------------------------------------

class TheSiteOverWsgi(WsgiCase):
    def test_the_page_its_files_and_the_policies(self):
        site = self.wsgi_site()
        for path, kind in (("/", "text/html; charset=utf-8"), ("/app.js", "text/javascript; charset=utf-8"),
                           ("/app.css", "text/css; charset=utf-8"), ("/privacy", "text/html; charset=utf-8"),
                           ("/tos", "text/html; charset=utf-8"), ("/user-data", "text/html; charset=utf-8")):
            reply = site.get(path)
            self.assertEqual((reply.status, reply.header("Content-Type")), (200, kind), path)
            self.assertIn("default-src 'self'", reply.header("Content-Security-Policy"))
            self.assertEqual(reply.header("X-Content-Type-Options"), "nosniff")
            self.assertEqual(int(reply.header("Content-Length")), len(reply.body))
        with open(os.path.join(helpers.ROOT, "handyman_kochi", "static", "index.html"), "rb") as handle:
            self.assertEqual(site.get("/").body, handle.read())
        self.assertEqual(site.request("HEAD", "/").body, b"")
        self.assertEqual(site.stop(), 0)

    def test_everything_a_visitor_does(self):
        site = self.wsgi_site()
        self.assertEqual(site.get("/api/health", headers=HEALTH).json()["storage"], "file")
        self.assertEqual(site.get("/api/health").json(), {"ok": True, "jobs": 0})
        photo = site.post("/api/uploads", jpeg(40000), client="a.test").json()["file"]
        job = site.post("/api/jobs", a_post("Tap over WSGI", media=[photo]), visitor=ANU, client="a.test")
        self.assertEqual((job.status, job.json()["job"]["mine"]), (201, True))
        job_id = job.json()["job"]["id"]
        self.assertEqual([j["title"] for j in site.get("/api/jobs").json()["jobs"]], ["Tap over WSGI"])
        self.assertTrue(os.path.isfile(self.path("data", "jobs", job_id + ".json")))
        # The photo, whole and in part.
        whole = site.get("/media/" + photo)
        self.assertEqual((whole.status, whole.header("Content-Type"), whole.body), (200, "image/jpeg", jpeg(40000)))
        part = site.get("/media/" + photo, headers={"Range": "bytes=10-19"})
        self.assertEqual((part.status, part.body, part.header("Content-Range")), (206, jpeg(40000)[10:20], "bytes 10-19/40000"))
        # Likes count once per visitor, and visitors are told apart by the address the proxy reports.
        self.assertEqual(site.post("/api/jobs/%s/like" % job_id, visitor=BEN, client="b.test").json()["counted"], True)
        self.assertEqual(site.post("/api/jobs/%s/like" % job_id, visitor=BEN, client="b.test").json()["counted"], False)
        self.assertEqual(site.post("/api/jobs/%s/like" % job_id, visitor=BEN, client="c.test").json()["job"]["likes"], 2)
        comment = site.post("/api/jobs/%s/comments" % job_id, {"text": "I can do it", "name": "Ben"}, visitor=BEN, client="b.test")
        self.assertEqual((comment.status, site.get("/api/jobs/" + job_id).json()["job"]["comments"][0]["text"]), (201, "I can do it"))
        self.assertEqual(site.delete("/api/jobs/" + job_id, visitor=BEN).status, 403)
        self.assertEqual(site.delete("/api/jobs/" + job_id, visitor=ANU).status, 200)
        self.assertEqual(site.get("/api/jobs").json()["jobs"], [])

    def test_what_is_refused_is_refused_the_same_way(self):
        site = self.wsgi_site()
        for reply, status in ((site.get("/nothing"), 404), (site.post("/api/jobs", {"title": ""}, visitor=ANU), 400),
                              (site.post("/api/jobs", a_post("x"), headers={"Origin": "https://evil.example"}), 403),
                              (site.request("POST", "/api/jobs", b"x" * 70000, headers={"Content-Type": "application/json"}), 413),
                              (site.request("POST", "/api/uploads", b"not a picture"), 415),
                              (site.get("/media/../server.py"), 404), (site.delete("/api/me"), 400)):
            self.assertEqual(reply.status, status, reply.body)
            self.assertEqual(sorted(reply.json()), ["error"])
        self.assertNotIn("Traceback", site.log())

    def test_settings_that_cannot_work_are_a_503_and_a_line_in_the_log_not_a_crash(self):
        # A hosted copy with its data on a disk that is forgotten: refused, and said why.
        site = self.wsgi_site("file", wait=False, HANDYMAN_SERVERLESS="1", HANDYMAN_STORAGE="file")

        def answered():
            try:
                return site.get("/")
            except OSError:
                return None       # not listening yet
        for _ in range(2):                                     # and again: it has not given up
            reply = until(answered, what="an answer")
            self.assertEqual((reply.status, sorted(reply.json())), (503, ["error"]))
        self.assertIn("needs HANDYMAN_STORAGE=mysql or sqlite", site.log())
        self.assertNotIn("Traceback", site.log())
        self.assertEqual(site.stop(), 0)

    def test_signing_in(self):
        site = self.wsgi_site(**SIGNING)
        self.assertEqual(site.get("/api/me", visitor=ANU).json(), {"sign_in": True, "signed_in": False})
        code = site.post("/api/login", visitor=ANU, client="a.test").json()["code"]
        self.assertEqual(site.request("POST", "/api/whatsapp", b"{}").status, 403)          # not signed by WhatsApp
        self.assertEqual(deliver(site, message(code)).status, 200)
        self.assertEqual(site.get("/api/me", visitor=ANU).json()["name"], "Anu")
        self.assertEqual(site.delete("/api/me", visitor=ANU).json(), {"erased": True, "account": True, "jobs": 0})


# ---- run as a function: copies that share only the database ------------------------

class TwoCopiesOfTheSite(WsgiCase):
    """On a host that runs the site as a function, a request may be answered
    by any of several copies, started and stopped as the host sees fit. They
    share neither memory nor a disk: only the database."""

    HOSTED = dict(SIGNING, HANDYMAN_SERVERLESS="1", HANDYMAN_STORAGE="sqlite")

    def copies(self, first=1, **more):
        # Each with a folder of its own for what it may keep on disk; the database file is the one thing in common.
        shared = self.path("shared", "board.sqlite3")
        os.makedirs(self.path("shared"), exist_ok=True)
        return [self.wsgi_site("sqlite", data="copy-%d" % number, HANDYMAN_SQLITE_FILE=shared, **dict(self.HOSTED, **more))
                for number in (first, first + 1)]

    def sql(self, statement):
        connection = sqlite3.connect(self.path("shared", "board.sqlite3"))
        try:
            return connection.execute(statement).fetchall()
        finally:
            connection.close()

    def test_the_settings_a_hosted_copy_runs_with(self):
        one, _ = self.copies()
        health = one.get("/api/health", headers=HEALTH).json()
        self.assertEqual((health["storage"], health["cache"]), ("sqlite", "database"))
        limits = one.get("/api/about").json()["limits"]
        self.assertEqual((limits["image_mb"], limits["audio_mb"]), (4, 4))
        self.assertIn("hosted defaults: HANDYMAN_CACHE, HANDYMAN_CACHE_FLUSH_SECONDS", one.log())
        self.assertFalse(os.path.exists(self.path("copy-1", "cache.sqlite3")))            # nothing shared is kept on its disk

    def test_what_one_copy_is_told_the_other_knows(self):
        one, two = self.copies()
        job = one.post("/api/jobs", a_post("Posted through one"), visitor=ANU, client="a.test").json()["job"]
        until(lambda: [j["title"] for j in two.get("/api/jobs").json()["jobs"]] == ["Posted through one"],
              what="the other copy listing the job")
        self.assertTrue(two.get("/api/jobs/" + job["id"], visitor=ANU).json()["job"]["mine"])
        # A like is in the database the moment it is given, and counts once whichever copy is asked.
        self.assertEqual(one.post("/api/jobs/%s/like" % job["id"], visitor=BEN, client="b.test").json()["counted"], True)
        self.assertEqual(self.sql("SELECT likes FROM handyman_job_meta"), [(1,)])
        self.assertEqual(two.post("/api/jobs/%s/like" % job["id"], visitor=BEN, client="b.test").json()["counted"], False)
        until(lambda: two.get("/api/jobs").json()["jobs"][0]["likes"] == 1, what="the other copy showing the like")
        # A limit is one limit: thirty posts an hour from one address, not thirty from each copy.
        for number in range(29):
            self.assertEqual((one if number % 2 else two).post("/api/jobs", a_post("More %d" % number), visitor=ANU,
                                                                client="a.test").status, 201, number)
        self.assertEqual([copy.post("/api/jobs", a_post("One too many"), visitor=ANU, client="a.test").status for copy in (one, two)],
                         [429, 429])

    def test_a_sign_in_asked_of_one_copy_and_delivered_to_the_other(self):
        one, two = self.copies()
        code = one.post("/api/login", visitor=ANU, client="a.test").json()["code"]
        self.assertEqual(self.sql("SELECT COUNT(*) FROM handyman_cache WHERE v LIKE '%%'")[0][0] >= 1, True)   # the code waits in the database
        self.assertEqual(deliver(two, message(code)).status, 200)
        until(lambda: one.get("/api/me", visitor=ANU).json()["signed_in"], what="the first copy knowing the sign-in")
        self.assertEqual(two.get("/api/me", visitor=ANU).json()["name"], "Anu")
        self.assertEqual(deliver(two, message(code), "IN.2222", "919847054321", "Ben").status, 200)      # a code works once
        self.assertEqual(self.sql("SELECT COUNT(*) FROM handyman_users"), [(1,)])
        one.post("/api/logout", visitor=ANU)
        until(lambda: not two.get("/api/me", visitor=ANU).json()["signed_in"], what="the other copy knowing the sign-out")

    @needs_cipher
    def test_copies_given_a_secret_keep_accounts_sealed_and_still_agree(self):
        one, two = self.copies(HANDYMAN_SECRET=KEPT_UNDER)
        code = one.post("/api/login", visitor=ANU, client="a.test").json()["code"]
        self.assertEqual(deliver(two, message(code)).status, 200)
        until(lambda: one.get("/api/me", visitor=ANU).json()["signed_in"], what="the first copy knowing the sign-in")
        self.assertEqual([copy.get("/api/me", visitor=ANU).json()["name"] for copy in (one, two)], ["Anu", "Anu"])
        (wa, phone, name, sealed), = self.sql("SELECT wa, phone, name, sealed FROM handyman_users")
        self.assertEqual((wa, phone, name, sealed[:3]), ("", "", "", "g1."))
        # A limit is one limit across the copies, counted against nothing that can be read back.
        codes = [copy.post("/api/login", visitor=BEN, client="b.test").status for copy in (one, two) * 16]
        self.assertEqual((codes.count(200), codes.count(429)), (30, 2))
        for copy in (one, two):
            self.assertEqual(copy.get("/api/health", headers=HEALTH).json()["sealing"], {"on": True, "waiting": 0, "unreadable": 0})
            self.assertNotIn(KEPT_UNDER, copy.log())

    @needs_cipher
    def test_the_deployment_that_brings_the_secret_finds_everyone_as_they_were(self):
        # Before: the site as it is today, with someone signed in and a job of theirs.
        one, two = self.copies()
        deliver(two, message(one.post("/api/login", visitor=ANU, client="a.test").json()["code"]))
        until(lambda: one.get("/api/me", visitor=ANU).json()["signed_in"], what="the sign-in")
        job = one.post("/api/jobs", a_post("Posted before"), visitor=ANU, client="a.test").json()["job"]
        self.assertEqual(self.sql("SELECT phone, sealed FROM handyman_users"), [("919847012345", "")])
        # The next deployment has the secret. For a moment copies of both are running.
        three, four = self.copies(first=3, HANDYMAN_SECRET=KEPT_UNDER)
        for copy in (three, four):
            me = copy.get("/api/me", visitor=ANU).json()
            self.assertEqual((me["signed_in"], me["name"], me["contact"]), (True, "Anu", "9847012345"))
            self.assertTrue(copy.get("/api/jobs/" + job["id"], visitor=ANU).json()["job"]["mine"])
        self.assertEqual([(phone, sealed[:3]) for phone, sealed in self.sql("SELECT phone, sealed FROM handyman_users")], [("", "g1.")])
        # She signs in on her phone through the new copies: found, not made a second time.
        self.assertEqual(deliver(four, message(three.post("/api/login", visitor=BEN, client="b.test").json()["code"])).status, 200)
        until(lambda: three.get("/api/me", visitor=BEN).json().get("name") == "Anu", what="her phone being her")
        self.assertEqual(self.sql("SELECT COUNT(*) FROM handyman_users"), [(1,)])
        # Through a copy still running without the secret she stays signed in and keeps her job; nobody new
        # is signed in there, and nothing is written over.
        until(lambda: one.get("/api/health", headers=HEALTH).json().get("sealing") == {"on": False, "waiting": 0, "unreadable": 1},
              what="the older copy seeing the seal")
        self.assertEqual(one.get("/api/me", visitor=ANU).json()["signed_in"], True)
        self.assertEqual(one.post("/api/jobs/%s/resolve" % job["id"], visitor=ANU).status, 200)
        self.assertEqual(one.post("/api/login", visitor=CAT, client="c.test").status, 404)
        self.assertEqual(one.post("/api/me", {"name": "Someone"}, visitor=ANU).status, 503)
        self.assertEqual([copy.get("/api/me", visitor=ANU).json()["name"] for copy in (three, four)], ["Anu", "Anu"])
        self.assertEqual([(phone, sealed[:3]) for phone, sealed in self.sql("SELECT phone, sealed FROM handyman_users")], [("", "g1.")])

    def test_the_version_a_host_says_it_built_is_the_one_in_the_footer(self):
        site = self.wsgi_site("sqlite", HANDYMAN_SERVERLESS="1", HANDYMAN_STORAGE="sqlite", VERCEL_GIT_COMMIT_SHA="0123abc" * 5 + "01234",
                              VERCEL_GIT_REPO_OWNER="someone", VERCEL_GIT_REPO_SLUG="handyman-kochi")
        about = site.get("/api/about").json()
        self.assertEqual((about["commit"], about["repo"], about["contributors"]),
                         ("0123abc" * 5 + "01234", "https://github.com/someone/handyman-kochi", []))


# ---- built before it is run: the tables ---------------------------------------------

BUILD = ["-m", "handyman_kochi.wsgi", "build"]
LEFT_ALONE = "The tables are left as they are"
STOPPED = "this build stops here and what was live stays live"


class TheBuildStep(TempDirCase):
    """A host that runs the site as a function builds it first, once for
    each deployment. pyproject.toml tells Vercel to run, then, the command
    that gives the database the tables, columns and indexes it lacks."""

    def build(self, **env):
        done = helpers.subprocess.run([sys.executable, "-B"] + BUILD, cwd=helpers.ROOT, stdin=helpers.subprocess.DEVNULL,
                                      stdout=helpers.subprocess.PIPE, stderr=helpers.subprocess.PIPE, timeout=120,
                                      env=helpers.clean_environment(**env))
        return done.returncode, " ".join(done.stdout.decode("utf-8").split()), done.stderr.decode("utf-8")

    def database(self, name="board.sqlite3"):
        return dict(HANDYMAN_STORAGE="sqlite", HANDYMAN_SQLITE_FILE=self.path(name))

    def tables(self, name="board.sqlite3"):
        connection = sqlite3.connect(self.path(name))
        try:
            return connection.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
        finally:
            connection.close()

    def test_the_host_is_told_to_run_it(self):
        with open(os.path.join(helpers.ROOT, "pyproject.toml"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn('\n[tool.vercel.scripts]\nbuild = "python %s"\n' % " ".join(BUILD), text)
        self.assertIn('\n[tool.vercel]\nentrypoint = "handyman_kochi.wsgi:app"\n', text)
        if sys.version_info >= (3, 11):
            import tomllib
            self.assertEqual(tomllib.loads(text)["tool"]["vercel"], {"entrypoint": "handyman_kochi.wsgi:app",
                                                                     "scripts": {"build": "python " + " ".join(BUILD)}})
        # Both are read only where Vercel takes the project for a Python one, so that is said, not left to be guessed.
        with open(os.path.join(helpers.ROOT, "vercel.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"framework": "python", "regions": ["sin1"]})

    def test_the_deployment_that_becomes_the_site_gets_the_tables_and_building_again_changes_nothing(self):
        code, output, errors = self.build(VERCEL="1", VERCEL_ENV="production", **self.database())
        self.assertEqual((code, errors), (0, ""))
        for table in ("jobs", "job_meta", "comments", "media", "profiles", "users", "sessions", "cache"):
            self.assertIn("handyman_%s created" % table, output)
        self.assertIn("all tables present", output)
        made = self.tables()
        self.assertEqual(len([row for row in made if row[0] == "table"]), 8)
        code, output, errors = self.build(VERCEL="1", VERCEL_ENV="production", **self.database())
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual((output.count("already there, left as it is"), output.count("created"), output.count("added")), (8, 0, 0))
        self.assertEqual(self.tables(), made)

    def test_it_adds_the_column_for_sealed_accounts_to_a_table_of_users_from_before(self):
        self.assertEqual(self.build(VERCEL="1", VERCEL_ENV="production", **self.database())[0], 0)
        connection = sqlite3.connect(self.path("board.sqlite3"))
        connection.executescript(
            "DROP TABLE handyman_users; CREATE TABLE handyman_users (id VARCHAR(64) NOT NULL PRIMARY KEY, "
            "wa VARCHAR(64) NOT NULL DEFAULT '', phone VARCHAR(32) NOT NULL DEFAULT '', name VARCHAR(255) NOT NULL DEFAULT '', "
            "created BIGINT NOT NULL DEFAULT 0, last_seen BIGINT NOT NULL DEFAULT 0); "
            "INSERT INTO handyman_users VALUES ('u1', 'IN.1111', '919847012345', 'Anu', 5, 9);")
        connection.commit()
        connection.close()
        # A branch's build leaves it; with or without the secret set, the production build adds it, once.
        self.assertIn(LEFT_ALONE, self.build(VERCEL="1", VERCEL_ENV="preview", HANDYMAN_SECRET=KEPT_UNDER, **self.database())[1])
        code, output, errors = self.build(VERCEL="1", VERCEL_ENV="production", **self.database())
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("handyman_users column 'sealed' added", output)
        connection = sqlite3.connect(self.path("board.sqlite3"))
        self.assertEqual(connection.execute("SELECT * FROM handyman_users").fetchall(), [("u1", "IN.1111", "919847012345", "Anu", 5, 9, "")])
        connection.close()
        code, output, errors = self.build(VERCEL="1", VERCEL_ENV="production", HANDYMAN_SECRET=KEPT_UNDER, **self.database())
        self.assertEqual((code, errors, output.count("added")), (0, "", 0))
        self.assertNotIn(KEPT_UNDER, output)

    def test_the_build_of_a_branch_leaves_the_database_alone_unless_told_to(self):
        # Vercel builds every branch that is pushed. What such a build added to
        # the site's own database could never be taken out again.
        for which in ("preview", "development", ""):
            code, output, errors = self.build(VERCEL="1", VERCEL_ENV=which, **self.database())
            self.assertEqual((code, errors), (0, ""), which)
            self.assertIn(LEFT_ALONE, output)
            self.assertIn("HANDYMAN_BUILD_TABLES=1", output)
            self.assertFalse(os.path.exists(self.path("board.sqlite3")), which)
        code, output, errors = self.build(VERCEL="1", VERCEL_ENV="preview", HANDYMAN_BUILD_TABLES="1", **self.database())
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("handyman_jobs created", output)
        self.assertEqual(len([row for row in self.tables() if row[0] == "table"]), 8)

    def test_it_can_be_told_never_to(self):
        code, output, errors = self.build(VERCEL="1", VERCEL_ENV="production", HANDYMAN_BUILD_TABLES="0", **self.database())
        self.assertEqual((code, errors), (0, ""))
        self.assertIn(LEFT_ALONE, output)
        self.assertFalse(os.path.exists(self.path("board.sqlite3")))

    def test_the_settings_are_the_ones_the_site_will_run_with(self):
        # Nothing about storage is set on such a host: the site takes mysql
        # there (HOSTED_DEFAULTS), and so must the command that makes its tables.
        from handyman_kochi import storage_sql
        for given, filled in (({"VERCEL": "1", "VERCEL_ENV": "production"}, {}),
                              ({"VERCEL_ENV": "production"}, {"HANDYMAN_SERVERLESS": "1"}),       # only such a host builds it
                              ({"HANDYMAN_BUILD_TABLES": "yes"}, {"HANDYMAN_SERVERLESS": "1"})):
            env = dict(given)
            with mock.patch.object(storage_sql, "main", return_value=0) as main, mock.patch.object(sys, "stdout", io.StringIO()):
                self.assertEqual(wsgi.build(env), 0)
            main.assert_called_once_with(["build", "create-tables"], env)
            self.assertEqual(env, dict(given, **dict(wsgi.HOSTED_DEFAULTS, **filled)))
            self.assertEqual(env["HANDYMAN_STORAGE"], "mysql")
        by_hand = {"VERCEL": "1", "VERCEL_ENV": "production", "HANDYMAN_STORAGE": "file"}
        with mock.patch.object(storage_sql, "main") as main, mock.patch.object(sys, "stdout", io.StringIO()) as said:
            self.assertEqual(wsgi.build(by_hand), 0)
        self.assertEqual((main.call_count, said.getvalue()), (0, "No tables to create: HANDYMAN_STORAGE is file.\n"))
        with mock.patch.object(storage_sql, "main", return_value=1), mock.patch.object(sys, "stdout", io.StringIO()):
            self.assertEqual(wsgi.build({"VERCEL": "1", "VERCEL_ENV": "production"}), 1)
        self.assertIn(STOPPED, self.logged())

    def test_a_database_it_cannot_use_stops_the_deployment(self):
        # Nothing set: the variables are named. (Where the driver is not installed, that is named instead.)
        code, output, errors = self.build(VERCEL="1", VERCEL_ENV="production")
        self.assertEqual((code, output), (1, ""))
        self.assertTrue(errors.startswith("HANDYMAN_STORAGE=mysql needs "), errors)
        # Set, and nothing answers there.
        nowhere = dict(("HANDYMAN_MYSQL_" + name, value) for name, value in (
            ("HOST", "127.0.0.1"), ("PORT", str(helpers.free_port())), ("USER", "someone"), ("DATABASE", "board")))
        code, output, errors = self.build(VERCEL="1", VERCEL_ENV="production", **nowhere)
        self.assertEqual((code, output), (1, ""))
        self.assertRegex(errors, r"\A(The database cannot be reached: |HANDYMAN_STORAGE=mysql needs the PyMySQL driver)")
        self.assertIn(STOPPED, errors)
        self.assertIn("HANDYMAN_BUILD_TABLES=0", errors)
        self.assertNotIn("Traceback", errors)

    def test_only_the_one_word_is_a_command(self):
        for words in ([], ["create-tables"], ["build", "now"]):
            done = helpers.subprocess.run([sys.executable, "-B", "-m", "handyman_kochi.wsgi"] + words, cwd=helpers.ROOT,
                                          stdout=helpers.subprocess.PIPE, stderr=helpers.subprocess.PIPE, timeout=60,
                                          env=helpers.clean_environment(VERCEL="1", VERCEL_ENV="production", **self.database()))
            self.assertEqual((done.returncode, done.stdout, done.stderr.decode("utf-8")),
                             (2, b"", "usage: python3 -m handyman_kochi.wsgi build\n"), words)
        self.assertFalse(os.path.exists(self.path("board.sqlite3")))


if __name__ == "__main__":
    unittest.main()
