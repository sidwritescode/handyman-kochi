"""The parts of server.py that a real server on 127.0.0.1 cannot show:
what it makes of a visitor who is NOT on this machine, what it answers when
the storage fails, and how it holds connections. The handler is the real
one; here it runs inside the test process, in front of a stand-in board.
"""

import email.message
import http.client
import json
import socket
import threading
import time
import unittest
from unittest import mock

from helpers import ANU, Reply, TempDirCase, a_post, jpeg

from handyman_kochi import server
from handyman_kochi.board import BoardError, Settings
from handyman_kochi.storage import StorageError

ELSEWHERE = "203.0.113.9"      # an address reserved for examples: a visitor from the internet


class Asked(server.Handler):
    """A request as the handler sees it, without a connection behind it."""

    def __init__(self, address, **headers):
        self.client_address = (address, 54321)
        self.headers = email.message.Message()
        for name, value in headers.items():
            self.headers[name.replace("_", "-")] = value


class WhoIsAsking(unittest.TestCase):
    def test_this_machine_is_taken_for_a_reverse_proxy_and_nothing_else_is(self):
        for address in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            self.assertTrue(Asked(address).from_local_proxy(), address)
        for address in (ELSEWHERE, "198.51.100.7", "192.0.2.20", "::ffff:" + ELSEWHERE, "2001:db8::1", "127.0.0.2", "0.0.0.0", ""):
            self.assertFalse(Asked(address).from_local_proxy(), address)

    def test_a_direct_visitor_is_their_own_address_whatever_they_claim(self):
        self.assertEqual(Asked(ELSEWHERE).client_key(), ELSEWHERE)
        self.assertEqual(Asked(ELSEWHERE, X_Forwarded_For="127.0.0.1").client_key(), ELSEWHERE)
        self.assertEqual(Asked(ELSEWHERE, X_Forwarded_For="someone-else, 198.51.100.7").client_key(), ELSEWHERE)

    def test_behind_a_proxy_on_this_machine_the_visitor_is_who_the_proxy_says(self):
        self.assertEqual(Asked("127.0.0.1", X_Forwarded_For=ELSEWHERE).client_key(), ELSEWHERE)
        self.assertEqual(Asked("::1", X_Forwarded_For="made-up, " + ELSEWHERE).client_key(), ELSEWHERE)    # the last is the proxy's own
        self.assertEqual(Asked("127.0.0.1", X_Forwarded_For="  " + ELSEWHERE + "  ").client_key(), ELSEWHERE)
        for nothing in (None, "", " ", ",", ELSEWHERE + ", ", "x" * 65):
            asked = Asked("127.0.0.1", X_Forwarded_For=nothing) if nothing is not None else Asked("127.0.0.1")
            self.assertEqual(asked.client_key(), "127.0.0.1", repr(nothing))

    def test_the_visitor_s_key_is_passed_on_as_it_came(self):
        self.assertEqual(Asked(ELSEWHERE, X_Visitor=ANU).visitor(), ANU)
        self.assertEqual(Asked(ELSEWHERE).visitor(), "")

    def test_same_origin(self):
        host = "board.example"
        for origin, allowed in ((None, True), ("https://board.example", True), ("http://board.example", True),
                                ("https://board.example:443", False), ("https://evil.example", False), ("null", False),
                                ("", False), ("board.example", False), ("https://board.example.evil.example", False),
                                ("https://evil.example/board.example", False), ("https://BOARD.example", False)):
            headers = {"Host": host}
            if origin is not None:
                headers["Origin"] = origin
            self.assertEqual(Asked(ELSEWHERE, **headers).same_origin(), allowed, repr(origin))
            self.assertEqual(Asked("127.0.0.1", **headers).same_origin(), allowed, repr(origin))

    def test_a_request_without_a_host_matches_no_origin(self):
        self.assertFalse(Asked(ELSEWHERE, Origin="https://board.example").same_origin())
        self.assertFalse(Asked(ELSEWHERE, Origin="https://", Host="").same_origin())
        self.assertTrue(Asked(ELSEWHERE).same_origin())

    def test_the_forwarded_host_counts_only_when_a_proxy_on_this_machine_sent_it(self):
        headers = {"Host": "127.0.0.1:8080", "Origin": "https://board.example", "X_Forwarded_Host": "board.example"}
        self.assertTrue(Asked("127.0.0.1", **headers).same_origin())
        self.assertTrue(Asked("::1", **headers).same_origin())
        self.assertFalse(Asked(ELSEWHERE, **headers).same_origin())        # anyone can send that header
        self.assertFalse(Asked("127.0.0.1", **dict(headers, X_Forwarded_Host="other.example")).same_origin())

    def test_the_paths_of_jobs(self):
        job = "1700000000000-0a1b2c3d"
        for path, groups in (("/api/jobs/" + job, (job, None)), ("/api/jobs/%s/like" % job, (job, "like")),
                             ("/api/jobs/%s/dislike" % job, (job, "dislike")), ("/api/jobs/%s/view" % job, (job, "view")),
                             ("/api/jobs/%s/comments" % job, (job, "comments")), ("/api/jobs/%s/resolve" % job, (job, "resolve")),
                             ("/api/jobs/%s/reopen" % job, (job, "reopen"))):
            self.assertEqual(server.JOB_PATH_RE.match(path).groups(), groups)
        for path in ("/api/jobs", "/api/jobs/", "/api/jobs/x", "/api/jobs/%s/" % job, "/api/jobs/%s/remove" % job,
                     "/api/jobs/%s/like/x" % job, "/api/jobs/../" + job, "/x/api/jobs/" + job, "/api/jobs/" + job[:-1] + "G",
                     "/api/jobs/" + job.upper()):
            self.assertIsNone(server.JOB_PATH_RE.match(path), path)

    def test_only_these_files_are_static(self):
        self.assertEqual(sorted(server.STATIC_FILES), ["/", "/app.css", "/app.js", "/favicon.svg", "/privacy", "/tos", "/user-data"])
        self.assertEqual(server.MAX_JSON_BYTES, 64 * 1024)
        self.assertEqual(server.IDLE_SECONDS, 5)


# ---- the handler in front of a stand-in board ----------------------------------

class Unreachable(object):
    """A board whose storage has gone away."""

    settings = Settings()
    WHY = "the database at db.internal.example refused the password for user handyman"

    def __getattr__(self, name):
        def fail(*args, **kwargs):
            raise StorageError(self.WHY)
        return fail


class Refusing(Unreachable):
    """A board that refuses everything, with a status of its own."""

    def __getattr__(self, name):
        def fail(*args, **kwargs):
            raise BoardError(418, "The board is a teapot.")
        return fail


class DiskFull(Unreachable):
    """A board on the file backend whose disk is full."""

    def __getattr__(self, name):
        def fail(*args, **kwargs):
            raise OSError(28, "No space left on device")
        return fail


class InProcess(TempDirCase):
    def serve(self, board, **settings):
        """Run the real handler in this process; returns the port."""
        for name, value in dict(settings, BOARD=board).items():
            patch = mock.patch.object(server, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        httpd = server.Server(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.daemon = True
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join(10)
        self.addCleanup(stop)
        self.port = httpd.server_address[1]
        return self.port

    def ask(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            if isinstance(body, dict):
                body = json.dumps(body).encode("utf-8")
            connection.request(method, path, body=body, headers=headers or {})
            return Reply(connection.getresponse())
        finally:
            connection.close()

    EVERYTHING = (("GET", "/api/jobs", None), ("GET", "/api/jobs/1700000000000-0a1b2c3d", None), ("GET", "/api/people", None),
                  ("GET", "/api/health", None), ("GET", "/media/0123456789abcdef01234567.jpg", None),
                  ("POST", "/api/jobs", a_post()), ("POST", "/api/jobs/1700000000000-0a1b2c3d/like", {}),
                  ("POST", "/api/jobs/1700000000000-0a1b2c3d/comments", {"text": "hi"}),
                  ("POST", "/api/jobs/1700000000000-0a1b2c3d/resolve", {}), ("POST", "/api/uploads", jpeg(500)),
                  ("DELETE", "/api/jobs/1700000000000-0a1b2c3d", None))

    def test_storage_trouble_is_a_503_that_tells_the_visitor_little(self):
        self.serve(Unreachable())
        for method, path, body in self.EVERYTHING:
            reply = self.ask(method, path, body)
            self.assertEqual((reply.status, reply.json()), (503, {"error": "The board can't reach its storage right now. "
                                                                           "Please try again in a moment."}), path)
            self.assertEqual((reply.header("Connection"), reply.header("Content-Type")), ("close", "application/json; charset=utf-8"))
            self.assertNotIn(b"internal.example", reply.body)
        self.assertEqual(self.logged().count("storage error: " + Unreachable.WHY), len(self.EVERYTHING))    # the log has the reason
        self.assertEqual(self.ask("GET", "/").status, 200)            # the page itself needs no storage
        self.assertEqual(self.ask("GET", "/app.js").status, 200)

    def test_a_refusal_is_sent_with_the_board_s_own_status_and_words(self):
        self.serve(Refusing())
        for method, path, body in self.EVERYTHING:
            reply = self.ask(method, path, body)
            self.assertEqual((reply.status, reply.json()), (418, {"error": "The board is a teapot."}), path)
        self.assertNotIn("Traceback", self.logged())

    def test_a_full_disk_is_answered_too(self):
        # BUG (server.py together with storage.FileJobStorage / MediaFiles):
        # the handler answers BoardError and StorageError, but the file
        # backend lets a failed write through as a plain OSError (see
        # test_storage_file.FileJobs.test_disk_trouble_is_reported_as_a_storage_error).
        # Nothing catches it: the visitor gets no HTTP answer at all (the
        # connection just closes) and the log gets a traceback.
        # Input: POST /api/jobs while writing the job file fails with ENOSPC.
        # Expected: 503 with the usual "can't reach its storage" message.
        # Actual: connection closed without a response.
        self.serve(DiskFull())
        try:
            status = self.ask("POST", "/api/jobs", a_post()).status
        except (http.client.HTTPException, OSError) as nothing_came_back:
            status = repr(nothing_came_back)
        self.assertEqual(status, 503)

    def test_a_connection_that_says_nothing_is_closed(self):
        self.serve(Refusing(), IDLE_SECONDS=0.2)
        quiet = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        try:
            started = time.time()
            self.assertEqual(quiet.recv(100), b"")                # closed by the server, with nothing said
            self.assertGreaterEqual(time.time() - started, 0.15)
        finally:
            quiet.close()

    def test_a_connection_is_kept_between_requests_but_not_for_long(self):
        self.serve(Refusing(), IDLE_SECONDS=1.0)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            for _ in range(3):
                connection.request("GET", "/api/jobs")
                self.assertEqual(Reply(connection.getresponse()).status, 418)
            time.sleep(1.6)                                       # idle for longer than the server waits
            with self.assertRaises((http.client.HTTPException, OSError)):
                connection.request("GET", "/api/jobs")
                connection.getresponse()
        finally:
            connection.close()

    def test_no_more_connections_are_served_at_once_than_allowed_and_the_rest_wait_their_turn(self):
        self.serve(Refusing(), MAX_CONNECTIONS=2, IDLE_SECONDS=1.5)
        holding = [socket.create_connection(("127.0.0.1", self.port), timeout=10) for _ in range(2)]
        answered = []
        try:
            waiting = threading.Thread(target=lambda: answered.append(self.ask("GET", "/api/jobs").status))
            waiting.start()
            waiting.join(0.3)
            self.assertEqual(answered, [])                        # both places are taken: the third waits
            waiting.join(10)
            self.assertEqual(answered, [418])                     # and is served once an idle one is closed
        finally:
            for connection in holding:
                connection.close()


if __name__ == "__main__":
    unittest.main()
