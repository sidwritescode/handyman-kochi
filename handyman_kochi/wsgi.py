"""The site as a WSGI application: `app`.

server.py listens on a port itself, which is how the site runs on a machine
of its own. Some hosts want it the other way round: they take the requests
and call the application with each one. Vercel, where the live site runs,
is one. That is WSGI, and this file is the site in that form:

    gunicorn handyman_kochi.wsgi:app
    [tool.vercel] entrypoint = "handyman_kochi.wsgi:app"     (pyproject.toml)

There are no routes here. Each request is turned back into the bytes a
browser would have sent and handed to the very handler server.py uses, with
this file standing in for the socket. So the two ways of running the site
cannot come to differ: every route, limit, header and error is the same
code.

Nothing is set up until the first request arrives, so loading this file
costs nothing and needs no database.

On a host that runs the site as a function (one that starts it when a
request comes and may stop it afterwards, and may run several at once that
share neither memory nor a disk) a few defaults have to be different. They
are listed in HOSTED_DEFAULTS and apply when HANDYMAN_SERVERLESS=1 is set,
which Vercel's own VERCEL variable stands in for. Each can still be set by
hand.

Such a host also builds the site before it runs it, once for each
deployment, and that is when the database is given the tables it lacks:

    python3 -m handyman_kochi.wsgi build     ([tool.vercel.scripts] in pyproject.toml)

See build() below for when it does, and what it does to the deployment when
it cannot.
"""

import io
import json
import os
import sys
import threading
from urllib.parse import quote

# What differs on a host that runs the site as a function.
HOSTED_DEFAULTS = (
    # Its disk is read-only and forgotten between starts: everything must be in the database.
    ("HANDYMAN_STORAGE", "mysql"),
    # What several copies of the site share (votes, limits, sign-in codes) is kept there too.
    ("HANDYMAN_CACHE", "database"),
    # A count waiting in memory to be written later may never be written: write it at once.
    ("HANDYMAN_CACHE_FLUSH_SECONDS", "0"),
    # The one place it may write, for copies of attachments kept close at hand.
    ("HANDYMAN_DATA", "/tmp/handyman-kochi"),
    # Every connection comes from the host's own edge, which reports the visitor's address.
    ("HANDYMAN_TRUST_PROXY", "1"),
    # Such hosts refuse a request body over about 4.5 MB before the site sees it.
    ("HANDYMAN_MAX_IMAGE_MB", "4"),
    ("HANDYMAN_MAX_AUDIO_MB", "4"),
    # An answer on WhatsApp sent from a thread of its own might never leave.
    ("HANDYMAN_WHATSAPP_REPLY", "inline"),
)


def _said(env, name):
    """A setting that is on or off: True, False, or None when it says neither."""
    value = env.get(name, "").strip().lower()
    return True if value in ("1", "true", "yes", "on") else False if value in ("0", "false", "no", "off") else None


def hosted(env):
    return bool(env.get("VERCEL")) or _said(env, "HANDYMAN_SERVERLESS") is True


def apply_hosted_defaults(env):
    """Fill in HOSTED_DEFAULTS where the host is one of those and nothing was
    set by hand. Returns what it filled in."""
    filled = {}
    if hosted(env):
        for name, value in HOSTED_DEFAULTS:
            if not env.get(name):
                env[name] = filled[name] = value
    return filled


class _Incoming(object):
    """What the handler reads: first the request line and headers, written
    out again from what the host passed on, then the body as the host hands
    it over, and no more of it than was announced."""

    def __init__(self, head, body, length):
        self.head = io.BytesIO(head)
        self.body = body
        self.left = max(0, length)

    def readline(self, limit=-1):
        return self.head.readline(limit)      # b"" once the headers are read: the end, as far as lines go

    def read(self, size=-1):
        if self.left <= 0 or self.body is None:
            return b""
        wanted = self.left if size is None or size < 0 else min(size, self.left)
        data = self.body.read(wanted) if wanted else b""
        self.left -= len(data)
        if not data:
            self.left = 0                       # the host ran out before the announced length did
        return data

    def close(self):
        pass


class _Connection(object):
    """Stands in for the socket the handler expects."""

    def __init__(self, incoming):
        self.incoming = incoming
        self.sent = []

    def makefile(self, mode, buffering=-1):
        return self.incoming if "r" in mode else _Outgoing(self)

    def sendall(self, data):
        self.sent.append(bytes(data))

    def settimeout(self, seconds):
        pass

    def setsockopt(self, *args):
        pass

    def close(self):
        pass


class _Outgoing(object):
    def __init__(self, connection):
        self.connection = connection
        self.closed = False

    def write(self, data):
        self.connection.sendall(data)
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.closed = True


def _request_bytes(environ):
    """The request line and headers, as a browser would have sent them."""
    target = environ.get("RAW_URI") or environ.get("REQUEST_URI")
    if not target or not target.startswith("/"):
        # WSGI hands over the path decoded, byte for byte in latin-1: encode it again.
        path = (environ.get("SCRIPT_NAME", "") + environ.get("PATH_INFO", "")) or "/"
        target = quote(path.encode("latin-1", "replace"), safe="/:@!$&'()*+,;=-._~")
        if environ.get("QUERY_STRING"):
            target += "?" + environ["QUERY_STRING"]
    target = "".join(ch for ch in target if " " < ch < "\x7f") or "/"
    method = "".join(ch for ch in str(environ.get("REQUEST_METHOD", "GET")) if ch.isalpha()) or "GET"
    lines = ["%s %s HTTP/1.1" % (method, target)]
    headers = {}
    for key, value in environ.items():
        if key.startswith("HTTP_") and isinstance(value, str):
            headers["-".join(part.capitalize() for part in key[5:].split("_"))] = value
    for key, name in (("CONTENT_TYPE", "Content-Type"), ("CONTENT_LENGTH", "Content-Length")):
        if environ.get(key):
            headers[name] = str(environ[key])
    headers["Connection"] = "close"            # one request each time: the host keeps connections, not the site
    headers.pop("Expect", None)                # "100-continue" is between the client and the host, and already settled
    for name, value in headers.items():
        lines.append("%s: %s" % (name, value.replace("\r", " ").replace("\n", " ")))
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace")


# Headers that are about one connection. The host speaks for those itself.
_THE_HOSTS_OWN = ("connection", "keep-alive", "transfer-encoding", "upgrade", "proxy-authenticate",
                  "proxy-authorization", "te", "trailers", "server", "date")


def _answer(raw):
    """(status, headers, body) from the bytes the handler wrote."""
    head, separator, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ", 2)
    if not separator or len(parts) < 2 or not parts[1].isdigit():
        raise ValueError("the handler did not answer")
    status = "%s %s" % (parts[1], parts[2] if len(parts) > 2 and parts[2] else "OK")
    headers = []
    for line in lines[1:]:
        name, colon, value = line.partition(":")
        if colon and name.strip().lower() not in _THE_HOSTS_OWN:
            headers.append((name.strip(), value.strip()))
    return status, headers, body


class Application(object):
    """Callable as WSGI asks: app(environ, start_response)."""

    def __init__(self):
        self._starting = threading.Lock()
        self._server = None       # the server module, once the board is up

    def _site(self):
        """Set the site up, once, when the first request arrives."""
        if self._server is None:
            with self._starting:
                if self._server is None:
                    filled = apply_hosted_defaults(os.environ)
                    from . import server      # reads its settings as it loads, so only now
                    try:
                        sys.stderr.reconfigure(line_buffering=True)
                    except (AttributeError, ValueError):
                        pass
                    if server.BOARD is None:
                        server.BOARD = server.build_board(server.CACHE_KIND, about_file=self._about_file(server))
                        server.RUNNING.update(workers=1, cache=server.CACHE_KIND)
                        sys.stderr.write("Handyman Kochi ready as a WSGI application (%s storage, %s cache%s)\n" % (
                            server.STORAGE_KIND, server.CACHE_KIND,
                            "; hosted defaults: " + ", ".join(sorted(filled)) if filled else ""))
                    self._server = server
        return self._server

    @staticmethod
    def _about_file(server):
        """Where the running version is written for the footer. A host set
        up with deploy/ has its updater write it. Vercel says which commit
        it built in its environment: write that down, once, where the site
        may write."""
        commit = os.environ.get("VERCEL_GIT_COMMIT_SHA", "")
        if not commit:
            return None
        try:
            os.makedirs(server.DATA_DIR, exist_ok=True)
            path = os.path.join(server.DATA_DIR, "about.json")
            owner, name = os.environ.get("VERCEL_GIT_REPO_OWNER", ""), os.environ.get("VERCEL_GIT_REPO_SLUG", "")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"commit": commit, "contributors": [],
                           "repo": "https://github.com/%s/%s" % (owner, name) if owner and name else ""}, handle)
            return path
        except OSError:
            return None

    def __call__(self, environ, start_response):
        try:
            server = self._site()
            try:
                length = int(environ.get("CONTENT_LENGTH") or 0)
            except ValueError:
                length = 0
            connection = _Connection(_Incoming(_request_bytes(environ), environ.get("wsgi.input"), length))
            address = (str(environ.get("REMOTE_ADDR") or "127.0.0.1"), 0)
            server.Handler(connection, address, None)      # reads the request and writes the answer
            status, headers, body = _answer(b"".join(connection.sent))
        except (Exception, SystemExit) as exc:             # never a traceback to a visitor, and never the end of the host's process
            # SystemExit is how the site says its settings are wrong (no database
            # where one is needed, say). The next request tries again.
            sys.stderr.write("could not answer a request: %s\n" % (exc if isinstance(exc, SystemExit) else repr(exc),))
            body = b'{"error": "The board could not answer just now. Please try again in a moment."}'
            status, headers = "503 Service Unavailable", [("Content-Type", "application/json; charset=utf-8"),
                                                           ("Content-Length", str(len(body))), ("Cache-Control", "no-store")]
        start_response(status, headers)
        return [body]


app = Application()
application = app      # the other name hosts look for


def build(env=None):
    """What a host that builds the site before running it is given to run,
    once for each deployment: create the tables, columns and indexes the
    database lacks, exactly as `python3 storage_sql.py create-tables` does
    by hand, with the settings the site will run with there.

    Only the deployment that becomes the site does this (Vercel says which
    one it is building in VERCEL_ENV), or one told to with
    HANDYMAN_BUILD_TABLES=1. A branch nobody has merged is built too, and
    must not add its tables to the site's own database: what is added is
    never taken away again. HANDYMAN_BUILD_TABLES=0 means never.

    Returns what the build ends with. 1, when the tables were to be seen to
    and could not be, stops the deployment, and the one before it goes on
    serving: a failed build is noticed, a site that is live and quietly
    lacks what it was deployed to add is not."""
    env = os.environ if env is None else env
    wanted = _said(env, "HANDYMAN_BUILD_TABLES")
    if wanted is False:
        print("The tables are left as they are: HANDYMAN_BUILD_TABLES says so.")
        return 0
    if wanted is None and env.get("VERCEL_ENV") != "production":
        print("The tables are left as they are: this is not the production deployment (VERCEL_ENV is %r). "
              "Where a build should see to them all the same, set HANDYMAN_BUILD_TABLES=1."
              % env.get("VERCEL_ENV", ""))
        return 0
    if not hosted(env):
        env["HANDYMAN_SERVERLESS"] = "1"       # only such a host builds the site at all
    apply_hosted_defaults(env)
    if env["HANDYMAN_STORAGE"] not in ("mysql", "sqlite"):
        print("No tables to create: HANDYMAN_STORAGE is %s." % env["HANDYMAN_STORAGE"])
        return 0
    from . import storage_sql                  # only here: the site itself reaches it through server.py
    ended = storage_sql.main(["build", "create-tables"], env)
    if ended:
        sys.stderr.write("The tables could not be seen to, so this build stops here and what was live stays live. "
                         "To deploy without them, set HANDYMAN_BUILD_TABLES=0 and create them by hand.\n")
    return ended


if __name__ == "__main__":
    if sys.argv[1:] != ["build"]:
        sys.stderr.write("usage: python3 -m handyman_kochi.wsgi build\n")
        sys.exit(2)
    sys.exit(build())
