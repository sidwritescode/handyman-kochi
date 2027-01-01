#!/usr/bin/env python3
"""Handyman Kochi - a small open job board.

Standard library only. This file is the HTTP layer and nothing else: it reads
requests, calls the board, and writes responses.

Run as a program it listens on a port itself: that is the site on a machine
of one's own, and from a checkout. The live site, on Vercel, is not run
that way: wsgi.py hands each request to the Handler below, so the routes
and answers are these, and HOST, PORT, MAX_CONNECTIONS and WORKERS play no
part there.

  server.py    HTTP (this file)
  board.py     the service layer: every rule of the board
  storage.py   persistence: jobs, attachments, rate limits

Environment for this layer (the board's limits are listed in board.py):
  HANDYMAN_HOST             address to bind (default "::", all interfaces)
  HANDYMAN_PORT             port to listen on (falls back to PORT, then 8080)
  HANDYMAN_DATA             data directory (default ./data next to this file)
  HANDYMAN_STORAGE          "file" (default), "mysql" or "sqlite"; see storage.py
  HANDYMAN_MAX_CONNECTIONS  connections served at the same time, per worker (default 100)
  HANDYMAN_WORKERS          worker processes sharing the port (default 1); more
                            than one needs a database backend and a shared cache
  HANDYMAN_CACHE            "memory" (default), "sqlite" or "database"; see cache.py

Signing in with WhatsApp (all optional; without the first two nobody can sign
in and everything else works as ever; with the first, the board asks for a
sign-in before posting, see board.py). These are secrets of whoever runs
the site: they belong in its environment (Vercel's Environment Variables,
or the env file of a machine of one's own), never in the repository.
  HANDYMAN_WHATSAPP_NUMBER        the number people message, with country code
  HANDYMAN_WHATSAPP_APP_SECRET    the Meta app's secret: proves a delivery is from WhatsApp
  HANDYMAN_WHATSAPP_VERIFY_TOKEN  any text of your choosing, typed once more
                                  where the webhook is set up at Meta
  HANDYMAN_WHATSAPP_TOKEN         } to answer "you are signed in" on WhatsApp;
  HANDYMAN_WHATSAPP_PHONE_ID      } without both, signing in works but is silent

Seeing the details of /api/health (optional, and a secret of the same kind):
  HANDYMAN_HEALTH_TOKEN     any text of your choosing; /api/health gives its full
                            report only to a request carrying it as the
                            X-Health-Token header. Without it, or unset, the
                            answer is only whether the site is up and how many
                            jobs there are.

A secret of the site's own (optional; see storage.py, "a secret of the
site's own"). Read there, never here: this layer does not know it.
  HANDYMAN_SECRET                 what accounts are sealed with and limits keyed with
  HANDYMAN_SECRET_OLD             the one before it, while it is changed or taken away
"""

import hashlib
import hmac
import json
import os
import re
import signal
import socket
import socketserver
import sys
import threading
import time
import traceback
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import app_dir, default_data_dir
from .board import Board, BoardError, JOB_ID_RE, MB, REACTIONS, Settings
from .cache import make_cache
from .storage import StorageError, make_profiles, make_storage, make_throttle, make_users

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.path.abspath(os.environ.get("HANDYMAN_DATA") or default_data_dir())

HOST = os.environ.get("HANDYMAN_HOST", "::")
PORT = int(os.environ.get("HANDYMAN_PORT") or os.environ.get("PORT") or "8080")
STORAGE_KIND = os.environ.get("HANDYMAN_STORAGE", "file")
MAX_CONNECTIONS = max(4, int(os.environ.get("HANDYMAN_MAX_CONNECTIONS", "100")))
WORKERS = max(1, int(os.environ.get("HANDYMAN_WORKERS", "1")))
CACHE_KIND = os.environ.get("HANDYMAN_CACHE", "memory")
RUNNING = {"workers": 1, "cache": "memory"}   # what main() settled on
# How long a connection may sit idle waiting to send its next request. Browsers
# keep several connections open per visitor; this stops them holding threads.
IDLE_SECONDS = 5
MAX_JSON_BYTES = 64 * 1024
MAX_WEBHOOK_BYTES = 256 * 1024   # one delivery from WhatsApp; they are a few kilobytes

# Stripped: a space or a line end pasted in after one of these (a host's
# settings page takes it as typed) would make it differ from what Meta
# holds, and every call from Meta would be refused with nothing to show why.
WHATSAPP_APP_SECRET = os.environ.get("HANDYMAN_WHATSAPP_APP_SECRET", "").strip()
WHATSAPP_VERIFY_TOKEN = os.environ.get("HANDYMAN_WHATSAPP_VERIFY_TOKEN", "").strip()
WHATSAPP_TOKEN = os.environ.get("HANDYMAN_WHATSAPP_TOKEN", "").strip()
WHATSAPP_PHONE_ID = os.environ.get("HANDYMAN_WHATSAPP_PHONE_ID", "").strip()
HEALTH_TOKEN = os.environ.get("HANDYMAN_HEALTH_TOKEN", "").strip()
WHATSAPP_API = os.environ.get("HANDYMAN_WHATSAPP_API", "https://graph.facebook.com").rstrip("/")
# Behind a proxy on another machine (a hosting platform's edge, say) every
# connection comes from the proxy, so the visitor's address is the one it
# reports. Only set this where the proxy overwrites that header itself.
TRUST_PROXY = os.environ.get("HANDYMAN_TRUST_PROXY", "").strip().lower() in ("1", "true", "yes", "on")
# On a host that stops the site between requests an answer sent from a
# thread of its own may never leave: there it is sent before acknowledging.
WHATSAPP_REPLY_INLINE = os.environ.get("HANDYMAN_WHATSAPP_REPLY", "").strip().lower() == "inline"
WHATSAPP_QUERY_RE = re.compile(r"(/api/whatsapp)\?\S*")
WHATSAPP_REPLIES = threading.BoundedSemaphore(4)   # answers being sent at once; more are dropped

# /api/jobs/<id> and /api/jobs/<id>/<action>
JOB_PATH_RE = re.compile(r"^/api/jobs/(\d{13}-[0-9a-f]{8})(?:/(%s|comments|resolve|reopen))?\Z" % "|".join(REACTIONS))

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/privacy": ("privacy.html", "text/html; charset=utf-8"),
    "/tos": ("tos.html", "text/html; charset=utf-8"),
    "/user-data": ("user-data.html", "text/html; charset=utf-8"),
}

PAGE_CSP = (
    "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)
# Attachments are only ever handed out as inert media: a fixed image/audio
# content type, no sniffing, and a CSP sandbox in case one is opened directly.
MEDIA_CSP = "default-src 'none'; sandbox"

BOARD = None  # a board.Board, set in main()


class Handler(BaseHTTPRequestHandler):
    server_version = "HandymanKochi"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, fmt, *args):
        # When Meta checks the webhook, the address it asks for carries the
        # verify token (twice over: hub.verify_token and hub_verify_token).
        # A secret does not belong in the log, so nothing after the "?" of
        # that address is written.
        line = WHATSAPP_QUERY_RE.sub(r"\1?...", fmt % args)
        sys.stderr.write("%s %s\n" % (self.client_address[0], line))

    def handle_one_request(self):
        # Waiting for a request: short timeout. Once one arrives, working()
        # gives it the full timeout for slow uploads and downloads.
        self.connection.settimeout(IDLE_SECONDS)
        BaseHTTPRequestHandler.handle_one_request(self)

    def working(self):
        self.connection.settimeout(self.timeout)

    # ---- responses -------------------------------------------------------

    def respond(self, status, body, content_type, headers=None, csp=PAGE_CSP):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", csp)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.respond(status, body, "application/json; charset=utf-8", {"Cache-Control": "no-store"})

    def fail(self, status, message, close=False):
        if close:
            self.close_connection = True
        self.send_json(status, {"error": message})

    def storage_trouble(self, exc):
        """The database or disk let us down: log why, tell the visitor little."""
        sys.stderr.write("storage error: %s\n" % exc)
        try:
            self.fail(503, "The board can't reach its storage right now. Please try again in a moment.", close=True)
        except Exception:
            self.close_connection = True

    # ---- requests --------------------------------------------------------

    def from_local_proxy(self):
        return TRUST_PROXY or self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def client_key(self):
        """Who this visitor is, for the board's rate limits and votes.

        Behind a reverse proxy on this machine (tailscale serve, nginx) every
        connection comes from localhost, so use the address the proxy reports.
        The same goes for a host's own edge, where HANDYMAN_TRUST_PROXY says
        so (Vercel). The header is ignored for direct connections, where it
        could be faked.
        """
        if self.from_local_proxy():
            forwarded = self.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
            if forwarded and len(forwarded) <= 64:
                return forwarded
        return self.client_address[0]

    def visitor(self):
        """The private key this visitor's browser made for itself, if it sent one.
        The board decides what it is worth; this layer only passes it on."""
        return self.headers.get("X-Visitor", "")

    def same_origin(self):
        """Refuse posts made by other websites through a visitor's browser."""
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        hosts = [self.headers.get("Host", "")]
        if self.from_local_proxy():
            hosts.append(self.headers.get("X-Forwarded-Host", ""))
        return origin != "null" and urlsplit(origin).netloc in [h for h in hosts if h]

    def body_length(self, limit, what):
        raw = self.headers.get("Content-Length", "")
        if not raw.isdigit():
            self.fail(411, "Content-Length is required.", close=True)
            return None
        length = int(raw)
        if length > limit:
            self.fail(413, "%s is too large." % what, close=True)
            return None
        return length

    def read_json(self, what):
        """Read a small JSON object from the request body, or answer and return None."""
        length = self.body_length(MAX_JSON_BYTES, what)
        if length is None:
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8")) if raw.strip() else {}
        except (ValueError, UnicodeDecodeError):
            data = None
        if not isinstance(data, dict):
            self.fail(400, "%s could not be read." % what)
            return None
        return data

    # ---- routing ---------------------------------------------------------

    def do_GET(self):
        self.working()
        path = urlsplit(self.path).path
        try:
            if path == "/api/jobs":
                return self.send_json(200, {"jobs": BOARD.list_jobs(self.visitor())})
            match = JOB_PATH_RE.match(path)
            if match and not match.group(2):
                return self.send_json(200, {"job": BOARD.get_job(match.group(1), self.visitor())})
            if path == "/api/people":
                return self.send_json(200, BOARD.list_people(self.visitor()))
            if path == "/api/me":
                return self.send_json(200, BOARD.me(self.visitor()))
            if path == "/api/whatsapp":
                return self.verify_whatsapp()
            if path == "/api/health":
                report = dict(BOARD.health(), max_connections=MAX_CONNECTIONS,
                              workers=RUNNING["workers"], cache=RUNNING["cache"], worker=os.getpid())
                # The details (how the site runs, when WhatsApp was last
                # heard from) are for whoever runs it, who sends the token.
                # Anyone else learns only that it is up, and the number of
                # jobs, which /api/jobs shows anyway.
                if not (HEALTH_TOKEN and same_text(self.headers.get("X-Health-Token", ""), HEALTH_TOKEN)):
                    report = {"ok": report["ok"], "jobs": report["jobs"]}
                return self.send_json(200, report)
            if path == "/api/about":
                return self.send_json(200, BOARD.about())
            if path.startswith("/media/"):
                return self.serve_media(path[len("/media/"):])
            if path in STATIC_FILES:
                return self.serve_static(*STATIC_FILES[path])
            self.fail(404, "Not found.")
        except BoardError as exc:
            self.fail(exc.status, exc.message)
        except StorageError as exc:
            self.storage_trouble(exc)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except OSError as exc:
            # Anything else the system refused (a full disk, say): answer, rather than hang up.
            self.storage_trouble(exc)

    do_HEAD = do_GET

    def do_POST(self):
        self.working()
        path = urlsplit(self.path).path
        try:
            if path == "/api/whatsapp":
                return self.handle_whatsapp()   # not from a browser: its signature is what is checked
            if not self.same_origin():
                return self.fail(403, "Cross-site requests are not allowed.", close=True)
            if path == "/api/uploads":
                return self.handle_upload()
            if path == "/api/login":
                if self.read_json("That request") is None:
                    return None
                return self.send_json(200, BOARD.start_sign_in(self.visitor(), self.client_key()))
            if path == "/api/me":
                data = self.read_json("That request")
                if data is None:
                    return None
                return self.send_json(200, BOARD.rename(self.visitor(), data, self.client_key()))
            if path == "/api/logout":
                if self.read_json("That request") is None:
                    return None
                return self.send_json(200, BOARD.sign_out(self.visitor()))
            if path == "/api/jobs":
                return self.handle_create()
            match = JOB_PATH_RE.match(path)
            if match and match.group(2) == "comments":
                return self.handle_comment(match.group(1))
            if match and match.group(2) in REACTIONS:
                return self.handle_reaction(match.group(1), match.group(2))
            if match and match.group(2) in ("resolve", "reopen"):
                return self.handle_resolve(match.group(1), match.group(2) == "resolve")
            self.fail(404, "Not found.", close=True)
        except BoardError as exc:
            self.fail(exc.status, exc.message)
        except StorageError as exc:
            self.storage_trouble(exc)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except OSError as exc:
            # Anything else the system refused (a full disk, say): answer, rather than hang up.
            self.storage_trouble(exc)

    def do_DELETE(self):
        self.working()
        path = urlsplit(self.path).path
        try:
            if not self.same_origin():
                return self.fail(403, "Cross-site requests are not allowed.", close=True)
            if path == "/api/me":
                # Everything the board holds of this visitor, at their own request; the board decides what that is.
                return self.send_json(200, BOARD.erase_me(self.visitor(), self.client_key()))
            match = re.match(r"^/api/jobs/([^/]+)$", path)
            if not match or not JOB_ID_RE.match(match.group(1)):
                return self.fail(404, "Not found.", close=True)
            # Only the browser that posted a job may remove it; the board checks.
            BOARD.remove_job(match.group(1), self.visitor())
            self.send_json(200, {"ok": True})
        except BoardError as exc:
            self.fail(exc.status, exc.message)
        except StorageError as exc:
            self.storage_trouble(exc)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except OSError as exc:
            # Anything else the system refused (a full disk, say): answer, rather than hang up.
            self.storage_trouble(exc)

    # ---- handlers --------------------------------------------------------

    def handle_create(self):
        data = self.read_json("That post")
        if data is None:
            return
        job = BOARD.create_job(data, self.client_key(), self.visitor())
        # "delete_token" is kept, empty, for pages loaded while a token was used.
        self.send_json(201, {"job": job, "delete_token": "", "name": job.get("contact_name", "")})

    def handle_reaction(self, job_id, kind):
        if self.read_json("That request") is None:
            return
        job, counted = BOARD.react(job_id, kind, self.client_key(), self.visitor())
        self.send_json(200, {"job": job, "counted": counted})

    def handle_resolve(self, job_id, resolved):
        if self.read_json("That request") is None:
            return
        # Only the browser that posted a job may do this; the board checks.
        self.send_json(200, {"job": BOARD.resolve_job(job_id, self.visitor(), self.client_key(), resolved)})

    def handle_comment(self, job_id):
        data = self.read_json("That comment")
        if data is None:
            return
        job, comment = BOARD.comment(job_id, data, self.client_key(), self.visitor())
        self.send_json(201, {"job": job, "comment": comment})

    # ---- WhatsApp ----------------------------------------------------------
    #
    # Meta calls /api/whatsapp: once with GET when the webhook is set up, to
    # see that this really is the site it was told about, and then with POST
    # for every message someone sends to the board's number. What a message
    # means is the board's business; this layer checks who is calling.

    def verify_whatsapp(self):
        query = parse_qs(urlsplit(self.path).query)

        def first(name):
            return (query.get(name) or [""])[0]
        if not WHATSAPP_VERIFY_TOKEN:
            return self.fail(404, "Not found.")
        if first("hub.mode") != "subscribe" or not same_text(first("hub.verify_token"), WHATSAPP_VERIFY_TOKEN):
            BOARD.whatsapp_saw("verify_refused")
            return self.fail(403, "That is not the verify token of this site.")
        BOARD.whatsapp_saw("verified")
        self.respond(200, first("hub.challenge")[:200].encode("utf-8"), "text/plain; charset=utf-8",
                     {"Cache-Control": "no-store"})

    def handle_whatsapp(self):
        if not WHATSAPP_APP_SECRET:
            return self.fail(404, "Not found.", close=True)
        length = self.body_length(MAX_WEBHOOK_BYTES, "That delivery")
        if length is None:
            return
        raw = self.rfile.read(length)
        # Anyone can call this address. Only Meta can sign the body with the app's secret.
        signed = "sha256=" + hmac.new(WHATSAPP_APP_SECRET.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        if not same_text(self.headers.get("X-Hub-Signature-256", ""), signed):
            BOARD.whatsapp_saw("refused")
            return self.fail(403, "That delivery is not signed by WhatsApp.")
        BOARD.whatsapp_saw("delivered")
        for wa, phone, name, text in whatsapp_messages(raw):
            try:
                answer = BOARD.whatsapp_message(wa, phone, name, text)
            except (BoardError, StorageError) as exc:
                sys.stderr.write("a WhatsApp message could not be handled: %s\n" % exc)
                answer = None
            if answer:
                send_whatsapp(phone, answer)
        # Always acknowledged: a delivery answered with an error is sent again for days.
        self.send_json(200, {"ok": True})

    def handle_upload(self):
        biggest = BOARD.settings.max_upload_bytes
        length = self.body_length(biggest, "That file (limit %d MB)" % (biggest // MB))
        if length is None:
            return
        head = self.rfile.read(min(length, 64))
        try:
            extension = BOARD.begin_upload(head, length, self.client_key(), self.visitor())
        except BoardError as exc:
            # The rest of the body was not read, so this connection cannot be reused.
            return self.fail(exc.status, exc.message, close=length > len(head))
        self.send_json(201, BOARD.save_upload(extension, self.body_chunks(head, length - len(head)), length))

    def body_chunks(self, first, remaining):
        yield first
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                raise ConnectionResetError("upload interrupted")
            remaining -= len(chunk)
            yield chunk

    def serve_static(self, name, content_type):
        path = os.path.join(STATIC_DIR, name)
        try:
            info = os.stat(path)
            with open(path, "rb") as handle:
                body = handle.read()
        except OSError:
            return self.fail(404, "Not found.")
        etag = '"%x-%x"' % (int(info.st_mtime), info.st_size)
        headers = {"Cache-Control": "no-cache", "ETag": etag}
        if self.headers.get("If-None-Match") == etag:
            return self.respond(304, b"", content_type, headers)
        self.respond(200, body, content_type, headers)

    def serve_media(self, name):
        found = BOARD.open_media(name)
        if found is None:
            return self.fail(404, "Not found.")
        reader, content_type = found
        try:
            size = reader.size
            start, end, status = 0, size - 1, 200
            match = re.match(r"^bytes=(\d*)-(\d*)$", (self.headers.get("Range") or "").strip())
            if match and (match.group(1) or match.group(2)):
                if match.group(1):
                    start = int(match.group(1))
                    if match.group(2):
                        end = min(int(match.group(2)), size - 1)
                else:
                    start = max(size - int(match.group(2)), 0)
                if start > end:
                    return self.respond(416, b"", "text/plain", {"Content-Range": "bytes */%d" % size}, MEDIA_CSP)
                status = 206
            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            self.send_header("Content-Disposition", "inline")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", MEDIA_CSP)
            self.end_headers()
            if self.command == "HEAD":
                return
            offset, remaining = start, length
            while remaining > 0:
                chunk = reader.read(offset, min(256 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                offset += len(chunk)
                remaining -= len(chunk)
        finally:
            reader.close()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128  # connections that may wait their turn

    def __init__(self, address, handler):
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        ThreadingHTTPServer.__init__(self, address, handler)

    def process_request(self, request, client_address):
        # One thread per connection, but never more than MAX_CONNECTIONS at
        # once; further connections queue until a slot frees up.
        self.slots.acquire()
        try:
            ThreadingHTTPServer.process_request(self, request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            ThreadingHTTPServer.process_request_thread(self, request, client_address)
        finally:
            self.slots.release()

    def server_bind(self):
        if self.address_family == socket.AF_INET6:
            try:
                # Accept IPv4 as well on the same socket.
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            except (OSError, AttributeError):
                pass
        # Bind directly: the stock HTTPServer does a reverse DNS lookup here,
        # which can stall start-up and is not needed.
        socketserver.TCPServer.server_bind(self)
        self.server_name = "handyman-kochi"
        self.server_port = self.server_address[1]


def same_text(given, expected):
    """Compare a secret with what was sent, taking the same time whatever was sent."""
    return hmac.compare_digest(given.encode("utf-8", "replace"), expected.encode("utf-8", "replace"))


def whatsapp_messages(raw):
    """The text messages in one delivery from WhatsApp, as a list of
    (wa, phone, name, text): the id WhatsApp gives the sender, their number
    (either may be "", since a sender may keep their number to themselves),
    their profile name and what they wrote. Anything not understood is
    skipped: the format is Meta's, and it grows."""
    def items(value):
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    def text_of(value):
        return value if isinstance(value, str) else ""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return []
    found = []
    for entry in items(data.get("entry") if isinstance(data, dict) else None):
        for change in items(entry.get("changes")):
            value = change.get("value")
            if not isinstance(value, dict) or value.get("messaging_product") != "whatsapp":
                continue
            metadata = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
            if WHATSAPP_PHONE_ID and text_of(metadata.get("phone_number_id")) != WHATSAPP_PHONE_ID:
                continue   # written to another number of the same account
            names = {}
            for contact in items(value.get("contacts")):
                profile = contact.get("profile") if isinstance(contact.get("profile"), dict) else {}
                for key in (text_of(contact.get("wa_id")), text_of(contact.get("user_id"))):
                    if key:
                        names[key] = text_of(profile.get("name"))
            for message in items(value.get("messages")):
                body = message.get("text") if isinstance(message.get("text"), dict) else {}
                wa, phone = text_of(message.get("from_user_id")), text_of(message.get("from"))
                if message.get("type") == "text" and (wa or phone) and len(found) < 20:
                    found.append((wa, phone, names.get(wa) or names.get(phone) or "", text_of(body.get("body"))))
    return found


def send_whatsapp(phone, text):
    """Answer someone on WhatsApp, if the site was given the means. Best
    effort and in its own thread: Meta wants its delivery acknowledged at
    once, and signing in does not depend on the answer arriving."""
    if not (WHATSAPP_TOKEN and WHATSAPP_PHONE_ID and phone) or not WHATSAPP_REPLIES.acquire(False):
        return

    def work():
        try:
            body = json.dumps({"messaging_product": "whatsapp", "to": phone, "type": "text",
                               "text": {"body": text}}).encode("utf-8")
            request = urllib.request.Request(
                "%s/%s/messages" % (WHATSAPP_API, WHATSAPP_PHONE_ID), data=body,
                headers={"Authorization": "Bearer " + WHATSAPP_TOKEN, "Content-Type": "application/json"})
            urllib.request.urlopen(request, timeout=10).read()
        except Exception as exc:
            sys.stderr.write("could not answer on WhatsApp: %s\n" % str(exc)[:200])
        finally:
            WHATSAPP_REPLIES.release()
    if WHATSAPP_REPLY_INLINE:
        return work()
    thread = threading.Thread(target=work, name="whatsapp-reply")
    thread.daemon = True
    thread.start()


def build_board(cache_kind, about_file=None):
    """Wire the layers together: cache and storage, then the board on top."""
    cache = make_cache(cache_kind, DATA_DIR)
    settings = Settings.from_env()
    jobs, media = make_storage(STORAGE_KIND, DATA_DIR, cache=cache)
    return Board(
        jobs=jobs,
        media=media,
        profiles=make_profiles(STORAGE_KIND, DATA_DIR, jobs=jobs, keep=settings.max_profiles),
        users=make_users(STORAGE_KIND, DATA_DIR, jobs=jobs, cache=cache, keep=settings.max_users,
                         browsers_each=settings.browsers_per_user),
        cache=cache,
        throttle=make_throttle(cache),
        settings=settings,
        about_file=about_file or os.path.join(app_dir(), "about.json"),   # written there by the updater of deploy/; wsgi.py names its own
        storage_kind=STORAGE_KIND,
    )


def listen():
    try:
        return Server((HOST, PORT), Handler)
    except OSError:
        if HOST != "::":
            raise
        return Server(("0.0.0.0", PORT), Handler)


def serve(server, cache_kind):
    """Be one worker: build a board and answer requests until told to stop."""
    global BOARD
    try:
        BOARD = build_board(cache_kind)
    except StorageError as exc:
        # Say what is wrong in one line; a traceback would only bury it.
        sys.stderr.write("Handyman Kochi cannot start: %s\n" % exc)
        return 1
    threading.stack_size(512 * 1024)  # plenty for a request, light on a small machine
    sys.stderr.write(
        "Handyman Kochi listening on port %d (worker %d of %d), %d job(s) loaded from %r storage, %r cache, data in %s\n"
        % (PORT, os.getpid(), RUNNING["workers"], BOARD.health()["jobs"], STORAGE_KIND, cache_kind, DATA_DIR)
    )
    # systemd stops the service with SIGTERM; leave through the finally below
    # so counters still held in memory are written out.
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        BOARD.close()
        server.server_close()
    return 0


def main():
    # The log is standard error. Before Python 3.9 it was held back in a
    # buffer whenever it went to a file or a pipe, so a line could wait for
    # hours on a quiet site. Send each line as it is written.
    try:
        sys.stderr.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass
    workers, cache_kind = WORKERS, CACHE_KIND
    if workers > 1 and STORAGE_KIND == "file":
        sys.stderr.write("HANDYMAN_WORKERS=%d ignored: the file backend lives in one process's memory. "
                         "Several workers need HANDYMAN_STORAGE=mysql or sqlite.\n" % workers)
        workers = 1
    if workers > 1 and cache_kind == "memory":
        cache_kind = "sqlite"   # workers must share votes, rate limits and change signals
    RUNNING.update(workers=workers, cache=cache_kind)
    server = listen()
    if workers == 1:
        return serve(server, cache_kind)

    # Several workers: this process only opens the port and keeps the workers
    # alive. Each worker is a full copy with its own board and connections,
    # all accepting on the same port.
    children, stopping = set(), []

    def start_worker():
        pid = os.fork()
        if pid:
            children.add(pid)
            return
        code = 1
        try:
            code = serve(server, cache_kind)
        except SystemExit as exc:
            code = exc.code or 0
        except BaseException:
            # os._exit below leaves before Python would print this, and the
            # log would then say only that a worker stopped, never why.
            traceback.print_exc()
            sys.stderr.flush()
        finally:
            os._exit(code if isinstance(code, int) else 1)

    def stop(signum, frame):
        stopping.append(signum)
        for pid in list(children):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    for _ in range(workers):
        start_worker()
    restarts = 0
    while children:
        try:
            pid, _ = os.wait()
        except ChildProcessError:
            break
        children.discard(pid)
        if stopping:
            continue
        restarts += 1
        if restarts > 30:
            sys.stderr.write("workers keep stopping; giving up\n")
            stop(signal.SIGTERM, None)
            continue
        sys.stderr.write("worker %d stopped; starting another\n" % pid)
        time.sleep(2)
        if not stopping:
            start_worker()
    server.server_close()
    return 0 if stopping and restarts <= 30 else 1


if __name__ == "__main__":
    sys.exit(main())
