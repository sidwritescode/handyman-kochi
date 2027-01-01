"""Checks that read the files and run nothing: the page keeps to the safety
rules of AGENTS.md (Rule 2), the repository holds no secrets or addresses,
the Python stays within what Python 3.7 understands, and the tests never
reach the live site or a machine that runs a copy of it."""

import ast
import os
import re
import subprocess
import sys
import unittest
from html.parser import HTMLParser

from helpers import PACKAGE, PACKAGE_PYTHON, ROOT, TOP_LEVEL_PYTHON

from handyman_kochi import board
from handyman_kochi import server

# The site is a package. Its modules, by the names they have in it:
SITE_MODULES = ["board.py", "cache.py", "server.py", "storage.py", "storage_sql.py", "validation.py", "wsgi.py"]
SITE_FILES = [os.path.join(PACKAGE, name) for name in SITE_MODULES]
# What is left at the top level: the ways in that existing set-ups know.
LAUNCHERS = ["server.py", "storage_sql.py"]


def site_file(name):
    return os.path.join(PACKAGE, name)


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


def files_of_the_repository():
    """Every file that is, or is about to be, in the repository: tracked or
    new, never what .gitignore leaves out. Without git, every file there is."""
    try:
        listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
        names = [name for name in listed.stdout.decode("utf-8").splitlines() if name]
        if listed.returncode == 0 and names:
            return sorted(name for name in names if os.path.isfile(os.path.join(ROOT, name)))
    except (OSError, subprocess.SubprocessError):
        pass
    found = []
    for folder, folders, names in os.walk(ROOT):
        folders[:] = [name for name in folders if name not in (".git", "data", "__pycache__", ".claude")]
        found += [os.path.relpath(os.path.join(folder, name), ROOT) for name in names if not name.endswith(".pyc")
                  and name != ".DS_Store"]
    return sorted(found)


class Page(HTMLParser):
    """index.html, taken apart."""

    def __init__(self, text):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.elements = []        # (tag, {attribute: value})
        self.inside = []
        self.script_text = ""
        self.forms = {}           # form id -> {field name: attributes}
        self.form = None
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        self.elements.append((tag, attributes))
        self.inside.append(tag)
        if tag == "form":
            self.form = attributes.get("id")
            self.forms[self.form] = {}
        if tag in ("input", "textarea", "select") and self.form is not None and "name" in attributes:
            self.forms[self.form][attributes["name"]] = dict(attributes, tag=tag)
        if tag in ("input", "meta", "link", "br", "img"):
            self.inside.pop()

    def handle_endtag(self, tag):
        if tag == "form":
            self.form = None
        if tag in self.inside:
            while self.inside.pop() != tag:
                pass

    def handle_data(self, data):
        if self.inside and self.inside[-1] == "script":
            self.script_text += data


class TheScript(unittest.TestCase):
    """static/app.js: what visitors type is shown as text, never run."""

    @classmethod
    def setUpClass(cls):
        cls.script = read(PACKAGE, "static", "app.js")

    def test_nothing_turns_text_into_markup_or_code(self):
        for forbidden in (r"\.innerHTML", r"\.outerHTML", r"insertAdjacentHTML", r"document\.write", r"\beval\s*\(",
                          r"new\s+Function\b", r"\bFunction\s*\(", r"createContextualFragment", r"DOMParser", r"\.srcdoc",
                          r"set(?:Timeout|Interval)\s*\(\s*['\"`]", r"javascript:", r"\bimport\s*\(", r"importScripts",
                          r"\.setAttribute\(\s*['\"]on", r"\[\s*['\"]on\w+['\"]\s*\]\s*=", r"<script"):
            found = re.search(forbidden, self.script)
            self.assertIsNone(found, "static/app.js uses %s" % (found.group(0) if found else ""))

    def test_text_goes_in_as_text(self):
        self.assertIn("node.textContent = value", self.script)
        self.assertIn("document.createElement(tag)", self.script)
        # the el() helper: an "on..." property becomes a listener, never an attribute holding code
        self.assertRegex(self.script, r"key\.startsWith\('on'\)\)\s*node\.addEventListener\(key\.slice\(2\), value\)")

    def test_it_talks_only_to_its_own_site(self):
        hosts = set(re.findall(r"https?://([^/'\"`\s]+)", self.script))
        self.assertEqual(hosts, {"wa.me"})        # the WhatsApp link a visitor may follow; nothing is loaded from it
        self.assertNotRegex(self.script, r"['\"`]//[a-z]")
        for target in re.findall(r"\bfetch\(\s*(['\"`][^'\"`]*)", self.script):
            self.assertTrue(target[1:].startswith("/"), target)
        self.assertIn("await fetch(path, request)", self.script)     # the one place requests are made
        self.assertEqual(len(re.findall(r"\bfetch\(", self.script)), 1)
        self.assertNotRegex(self.script, r"XMLHttpRequest|WebSocket|EventSource|sendBeacon")

    def test_a_link_to_one_job_is_understood(self):
        found = re.search(r"const JOB_LINK = /(.+?)/;", self.script)
        self.assertIsNotNone(found, "static/app.js has no JOB_LINK pattern")
        pattern = found.group(1)
        self.assertEqual(pattern, r"^#job-(\d{13}-[0-9a-f]{8})$")
        # the id in a link is exactly what the server calls a job id
        # The page's pattern ends in "$", which in JavaScript is the very end; Python's needs "\Z" for that.
        self.assertEqual("^" + pattern[len("^#job-("):-len(")$")] + "\\Z", board.JOB_ID_RE.pattern)
        link = re.compile(pattern)
        self.assertEqual(link.match("#job-1798646880207-307d02f1").group(1), "1798646880207-307d02f1")
        for other in ("", "#", "#board-top", "#job-", "#job-1798646880207", "#job-1798646880207-307D02F1",
                      "#job-1798646880207-307d02f1/../x", "#job-<script>alert(1)</script>", "job-1798646880207-307d02f1",
                      "#job-1798646880207-307d02f1x", "#JOB-1798646880207-307d02f1"):
            self.assertIsNone(link.match(other), other)

    def test_the_page_opens_the_job_its_address_names(self):
        self.assertIn("JOB_LINK.exec(location.hash)", self.script)
        self.assertRegex(self.script, r"window\.addEventListener\('hashchange',\s*\w+\)")
        self.assertRegex(self.script, r"'#job-' \+ id")                       # how the page writes such a link
        self.assertIn("location.origin + location.pathname + '#job-' + id", self.script)

    def test_every_job_can_be_shared(self):
        self.assertIn("function shareJob(job)", self.script)
        self.assertIn("navigator.share", self.script)
        self.assertIn("navigator.clipboard", self.script)
        self.assertIn("'aria-label': 'Share this job'", self.script)
        self.assertRegex(self.script, r"onclick: \(\) => shareJob\(job\)")

    def test_old_jobs_without_what_is_now_required_still_show(self):
        self.assertIn("'Budget open'", self.script)                           # a job with no budget
        self.assertIn("'No contact left'", self.script)                       # a job with no contact at all

    def test_a_contact_on_an_older_job_still_gets_its_buttons(self):
        # Jobs posted before contacts became ten digits carry email addresses
        # and numbers written any way; their cards keep the links they had.
        self.assertIn("function contactLinks(contact)", self.script)
        self.assertIn("links.mail = 'mailto:' + email[0]", self.script)
        self.assertIn("href: links.mail", self.script)
        self.assertIn("href: links.tel", self.script)
        self.assertIn("href: links.whatsapp", self.script)
        self.assertIn("who.append(el('div', { text: job.contact }))", self.script)     # and it is shown as it was written

    def test_the_form_takes_ten_digits_as_the_board_does(self):
        found = re.search(r"const TEN_DIGITS = /(.+?)/;", self.script)
        self.assertIsNotNone(found, "static/app.js has no TEN_DIGITS pattern")
        # "$" in JavaScript is the very end; Python's needs "\Z" for that.
        self.assertEqual(found.group(1)[:-1] + "\\Z", board.CONTACT_RE.pattern)
        self.assertIn("if (TEN_DIGITS.test(text)) return '';", self.script)
        self.assertIn("[fields.contact, contactProblem(fields.contact.value)]", self.script)
        # the field is kept to digits as they are typed, and a number pasted the long way is cut down to its ten
        self.assertIn("form.elements.contact.addEventListener('input', tidyContact)", self.script)
        self.assertIn("form.elements.contact.addEventListener('paste', onContactPaste)", self.script)
        self.assertIn("fields.contact.value = tenDigits(fields.contact.value) || fields.contact.value.trim();", self.script)

    def test_the_form_no_longer_offers_email(self):
        self.assertNotIn("email_providers", self.script)       # the server still sends the list, empty; nothing reads it
        asked = self.script[self.script.index("function contactProblem("):self.script.index("function tidyContact(")]
        self.assertNotRegex(asked, r"(?i)gmail|yahoo|outlook|provider|or an email")
        self.assertIn("no email address", asked)

    def test_a_number_is_filled_in_from_the_account_and_from_the_last_post(self):
        # signing in puts the account's own number in the form; what an older page remembered is made ten digits or dropped
        self.assertIn("account.contact = tenDigits(data.contact || '');", self.script)
        self.assertIn("if (account.contact && (!me.contact || (!before && !first))) rememberContact(account.contact);", self.script)
        self.assertIn("stored.contact = tenDigits(typeof stored.contact === 'string' ? stored.contact : '');", self.script)
        self.assertIn("form.elements.contact.value = me.contact;", self.script)

    def test_the_key_is_sent_as_a_header_and_votes_are_remembered_locally(self):
        self.assertIn("X-Visitor", self.script)
        self.assertIn("localStorage", self.script)
        self.assertNotIn("document.cookie", self.script)


class ThePage(unittest.TestCase):
    """static/index.html: no code of its own, nothing from anywhere else."""

    @classmethod
    def setUpClass(cls):
        cls.text = read(PACKAGE, "static", "index.html")
        cls.page = Page(cls.text)

    def test_the_only_script_is_the_site_s_own_file(self):
        scripts = [attributes for tag, attributes in self.page.elements if tag == "script"]
        self.assertEqual(len(scripts), 1)
        self.assertEqual(scripts[0].get("src"), "/app.js")
        self.assertEqual(self.page.script_text.strip(), "")       # nothing written between the tags

    def test_no_element_carries_code_or_style_of_its_own(self):
        for tag, attributes in self.page.elements:
            for name, value in attributes.items():
                self.assertFalse(name.lower().startswith("on"), "<%s %s=...> is an inline event handler" % (tag, name))
                self.assertNotIn("javascript:", (value or "").lower().replace(" ", ""))
                # the Content-Security-Policy would drop an inline style anyway; it must not be relied on
                self.assertNotEqual(name.lower(), "style", "<%s style=...>" % tag)
            self.assertNotIn(tag, ("style", "iframe", "object", "embed", "base", "frame", "applet"))
        self.assertNotIn("<!--[if", self.text)

    def test_nothing_is_loaded_from_another_site(self):
        loaded = []
        for tag, attributes in self.page.elements:
            for name in ("src", "href", "action", "poster", "data", "srcset", "xlink:href", "formaction", "manifest", "ping"):
                if attributes.get(name) is not None:
                    loaded.append((tag, name, attributes[name]))
        self.assertIn(("link", "href", "/app.css"), loaded)
        for tag, name, address in loaded:
            self.assertTrue(address.startswith("#") or (address.startswith("/") and not address.startswith("//")),
                            "<%s %s=%r> does not point into the site" % (tag, name, address))
        self.assertNotRegex(self.text, r"(?i)https?://")
        self.assertNotRegex(self.text, r"(?i)url\s*\(")
        for tag, attributes in self.page.elements:
            if tag == "link":
                self.assertIn(attributes.get("rel"), ("icon", "stylesheet"))
            if tag == "meta":
                self.assertIsNone(attributes.get("http-equiv"))

    def test_the_form_asks_for_what_a_post_needs(self):
        form = self.page.forms["post-form"]
        for name in ("title", "description", "area", "budget", "contact"):
            self.assertIn("required", form[name], "the %s field is not marked required" % name)
        for name in ("contact_name", "category"):
            self.assertNotIn("required", form[name], "the %s field must stay optional" % name)
        labels = re.findall(r'(?s)<label class="field">(.*?)</label>', self.text)
        for name in ("title", "description", "area", "budget", "contact"):
            label = [text for text in labels if 'name="%s"' % name in text]
            self.assertEqual(len(label), 1, name)
            self.assertNotIn("optional", label[0], "the %s field is still called optional" % name)

    def test_the_form_s_limits_are_the_board_s(self):
        form = self.page.forms["post-form"]
        self.assertEqual([form[name].get("maxlength") for name in ("title", "description", "area", "contact_name", "contact")],
                         ["120", "4000", "80", "80", "10"])
        self.assertEqual((form["budget"].get("type"), form["budget"].get("min"), form["budget"].get("max"), form["budget"].get("step")),
                         ("number", "1", str(board.Settings().max_budget), "1"))
        comment = self.page.forms["comment-form"]
        self.assertEqual((comment["text"].get("maxlength"), comment["name"].get("maxlength")),
                         (str(board.Settings().max_comment_chars), "80"))
        self.assertNotIn("required", comment["name"])

    def test_the_contact_field_is_made_for_a_ten_digit_phone_number(self):
        contact = self.page.forms["post-form"]["contact"]
        self.assertEqual((contact.get("type"), contact.get("inputmode"), contact.get("maxlength"), contact.get("pattern")),
                         ("tel", "numeric", "10", "[0-9]{10}"))      # a number pad on a phone, and no room for more
        self.assertEqual("^" + contact["pattern"] + "\\Z", board.CONTACT_RE.pattern)
        self.assertIn("10-digit phone number", contact.get("placeholder"))
        self.assertNotIn("readonly", contact)                        # filled in for them, and theirs to change
        self.assertNotIn("disabled", contact)
        self.assertNotRegex(self.text, r"(?i)e-?mail|gmail|yahoo|outlook")
        self.assertIn('.field input[type="tel"]', read(PACKAGE, "static", "app.css"))      # styled like the other fields

    def test_the_page_has_its_places_for_people_and_for_one_job(self):
        ids = set(attributes.get("id") for _, attributes in self.page.elements)
        for wanted in ("board", "people", "people-list", "people-you", "post-dialog", "post-form", "job-dialog", "job-body",
                       "comment-list", "comment-form", "search", "sorts", "chips", "empty", "credits", "toast", "lightbox"):
            self.assertIn(wanted, ids)


class TheOtherStaticFiles(unittest.TestCase):
    def test_the_style_sheet_loads_nothing_from_elsewhere(self):
        css = read(PACKAGE, "static", "app.css")
        self.assertNotRegex(css, r"(?i)@import")
        self.assertNotRegex(css, r"(?i)https?:")
        self.assertNotRegex(css, r"(?i)expression\s*\(|(?<![a-z-])behavior\s*:|-moz-binding")
        for target in re.findall(r"(?i)url\(\s*['\"]?([^'\")]+)", css):
            self.assertTrue(target.startswith(("/", "data:image/svg+xml", "#")) and not target.startswith("//"), target)

    def test_the_icon_is_only_a_picture(self):
        icon = read(PACKAGE, "static", "favicon.svg")
        self.assertNotRegex(icon, r"(?i)<script|\son\w+\s*=|javascript:|<foreignObject|href\s*=")

    def test_static_holds_only_what_the_server_serves(self):
        files = ["app.css", "app.js", "favicon.svg", "index.html", "privacy.html", "tos.html", "user-data.html"]
        self.assertEqual(sorted(os.listdir(os.path.join(ROOT, PACKAGE, "static"))), files)
        self.assertEqual(sorted(name for name, _ in server.STATIC_FILES.values()), files)

    def test_the_privacy_page_says_what_the_board_really_does(self):
        # The page makes promises. Each of these is one the code keeps, and is tested elsewhere;
        # if one of them stops being true, the page has to change with it.
        page = " ".join(read(PACKAGE, "static", "privacy.html").split())
        for promise in ("no cookies", "DELETE MY ACCOUNT", "SIGN OUT", "DELETE /api/me", "X-Visitor",
                        "Erase my account and my posts", "never stores the key itself", "Comments are the exception"):
            self.assertIn(promise, page)
        script = read(PACKAGE, "static", "app.js")
        self.assertNotIn("document.cookie", script)
        self.assertIn("Erase my account and my posts", script)          # the button the page names
        self.assertIn("api('/api/me', { method: 'DELETE' })", script)
        self.assertIn('href="/privacy"', read(PACKAGE, "static", "index.html"))
        self.assertIn('href="/tos"', read(PACKAGE, "static", "index.html"))
        self.assertIn('href="/privacy"', read(PACKAGE, "static", "tos.html"))

    def test_the_deletion_steps_name_what_is_really_there(self):
        page = " ".join(read(PACKAGE, "static", "user-data.html").split())
        for step in ("DELETE MY ACCOUNT", "SIGN OUT", "Erase my account and my posts", "DELETE /api/me", "X-Visitor",
                     "Comments you wrote stay", "cannot be undone"):
            self.assertIn(step, page)
        self.assertTrue(board.DELETE_RE.match("DELETE MY ACCOUNT") and board.SIGN_OUT_RE.match("SIGN OUT"))
        self.assertIn('href="/user-data"', read(PACKAGE, "static", "index.html"))
        self.assertIn('href="/user-data"', read(PACKAGE, "static", "privacy.html"))

    def test_the_server_s_policy_is_what_the_page_is_written_for(self):
        self.assertEqual(server.PAGE_CSP, "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
                                          "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.assertEqual(server.MEDIA_CSP, "default-src 'none'; sandbox")


# ---- nothing in the repository that should not be public ------------------------

# The one address the repository may name, by its owner's decision: the live
# site, in README.md and AGENTS.md. Written in pieces so that this file,
# which is in the repository too, passes its own scan.
LIVE_SITE = "handyman-kochi." + "vercel" + ".app"
MAY_NAME_THE_LIVE_SITE = ("README.md", "AGENTS.md")

# Hosts a web address in the repository may have.
KNOWN_HOSTS = ("localhost", "127.0.0.1", "github.com", "wa.me", "www.w3.org", "graph.facebook.com")
RESERVED_ENDINGS = (".example", ".test", ".invalid", ".localhost", "example.com", "example.org", "example.net")
# Network addresses that are nobody's: this machine, "any", and the ranges reserved for documentation.
NOBODYS_ADDRESSES = re.compile(r"^(127\.\d+\.\d+\.\d+|0\.0\.0\.0|192\.0\.2\.\d+|198\.51\.100\.\d+|203\.0\.113\.\d+)$")

CREDENTIALS = (
    ("a private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("an AWS access key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("a GitHub token", r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"),
    ("a Slack token", r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    ("a Google API key", r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ("a payment key", r"\b(?:sk|rk|pk)_live_[0-9A-Za-z]{16,}"),
    ("a signed token", r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ("a password written out", r"(?i)\b(?:pass(?:word|wd)?|secret|api[_-]?key|access[_-]?key|auth[_-]?token)\b['\"]?"
                               r"\s*[:=]\s*['\"][^'\"\s$%{}<>]{6,}['\"]"),
    ("a database address", r"(?i)\b(?:mysql|mariadb|tidb|postgres(?:ql)?|mongodb(?:\+srv)?|redis|rediss|amqps?|jdbc:[a-z]+)://[^\s'\"<>]+"),
    ("a web address with a login in it", r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/'\"@:]+:[^\s/'\"@]+@"),
    ("a HANDYMAN_MYSQL setting with a value", r"(?m)^\s*(?:export\s+)?HANDYMAN_MYSQL_(?:HOST|USER|PASSWORD|DATABASE)\s*=\s*['\"]?[A-Za-z0-9]"),
)
PRIVATE_HOSTS = re.compile(
    r"(?i)(?<![A-Za-z0-9.-])((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+"
    r"(?:ts\.net|vercel\.app|tidbcloud\.com|home\.arpa|ngrok\.io|ngrok-free\.app|ngrok\.app|duckdns\.org|trycloudflare\.com|"
    r"amazonaws\.com|aliyuncs\.com|azure\.com|googleusercontent\.com|psdb\.cloud|supabase\.co))(?![A-Za-z0-9-])")
WEB_ADDRESS = re.compile(r"(?i)\bhttps?://([^\s/'\"`<>()]+)")
IPV4 = re.compile(r"(?<![0-9.])(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})(?![0-9.])")
IPV6 = re.compile(r"(?i)(?<![0-9a-f:])((?:[0-9a-f]{1,4}:){4,7}[0-9a-f]{1,4})(?![0-9a-f:])")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def findings(name, text):
    """What in this file's text should not be in a public repository."""
    found = []
    for what, pattern in CREDENTIALS:
        for hit in re.finditer(pattern, text):
            found.append("%s: %s (%s...)" % (name, what, hit.group(0)[:24]))
    for hit in PRIVATE_HOSTS.finditer(text):
        if not (hit.group(1).lower() == LIVE_SITE and name in MAY_NAME_THE_LIVE_SITE):
            found.append("%s: the host name %s" % (name, hit.group(1)))
    for hit in WEB_ADDRESS.finditer(text):
        host = hit.group(1).rsplit("@", 1)[-1].replace("\\", "")      # "github\.com" inside a pattern is github.com
        host = re.sub(r":(\d+|%d|\$\{?\w+\}?)$", "", host.rstrip(".,;:")).lower()
        if "%" in host or "$" in host or "{" in host or not host:
            continue      # filled in when the code runs, from a setting or a port number
        allowed = (host in KNOWN_HOSTS or host.endswith(RESERVED_ENDINGS) or NOBODYS_ADDRESSES.match(host)
                   or (host == LIVE_SITE and name in MAY_NAME_THE_LIVE_SITE))
        if not allowed:
            found.append("%s: the web address %s" % (name, hit.group(0)))
    for hit in IPV4.finditer(text):
        numbers = [int(part) for part in hit.group(1).split(".")]
        if max(numbers) <= 255 and not NOBODYS_ADDRESSES.match(hit.group(1)):
            found.append("%s: the network address %s" % (name, hit.group(1)))
    for hit in IPV6.finditer(text):
        if not hit.group(1).lower().startswith("2001:db8:"):
            found.append("%s: the network address %s" % (name, hit.group(1)))
    if not name.startswith("tests" + os.sep) and not name.startswith("tests/"):
        for hit in EMAIL.finditer(text):      # the tests post made-up addresses at real providers; nothing else needs any
            found.append("%s: the email address %s" % (name, hit.group(0)))
    return found


class NothingPrivateInTheRepository(unittest.TestCase):
    def test_no_secret_host_or_address_in_any_file(self):
        names = files_of_the_repository()
        self.assertIn("server.py", names)
        self.assertIn("README.md", names)
        found = []
        for name in names:
            with open(os.path.join(ROOT, name), "rb") as handle:
                found += findings(name.replace(os.sep, "/"), handle.read().decode("utf-8", "replace"))
        self.assertEqual(found, [], "\n" + "\n".join(found))

    def test_the_scan_finds_what_it_is_for(self):
        planted = {
            "a private key": "-----BEGIN OPENSSH PRIV" + "ATE KEY-----",
            "an AWS access key": "AKIA" + "IOSFODNN7EXAMPLE",
            "a GitHub token": "ghp_" + "a" * 36,
            "a password written out": "pass" + "word = 'hunter2hunter2'",
            "a database address": "mysql" + "://handyman:pw@db.example:4000/board",
            "a web address with a login in it": "https://" + "user:pw@example.com/",
            "a HANDYMAN_MYSQL setting with a value": "HANDYMAN_MYSQL_HOST=gateway01",
            "the host name": "gateway01.ap-southeast-1.prod.aws." + "tidbcloud.com",
            "the host name ": "some-pi.tail1234." + "ts.net",
            "the web address": "https://" + "handyman.someone-else.dev/",
            "the network address": "100.101.102." + "103",
            "the network address ": "fd7a:115c:a1e0:ab12:" + "4843:cd96:6258:b240",
            "the email address": "someone" + "@" + "gmail.com",
        }
        for what, text in planted.items():
            self.assertTrue([hit for hit in findings("deploy/site.env", "x\n" + text + "\ny") if what.strip() in hit], what)

    def test_the_live_site_may_be_named_in_the_readme_and_agents_md_and_nowhere_else(self):
        for text in ("https://%s/" % LIVE_SITE, "see %s for the board" % LIVE_SITE,
                     "https://%s/#job-1798646880207-307d02f1" % LIVE_SITE):
            for name in MAY_NAME_THE_LIVE_SITE:
                self.assertEqual(findings(name, text), [])
            for name in ("server.py", "handyman_kochi/server.py", "deploy/update.sh", "handyman_kochi/static/app.js", "tests/helpers.py",
                         "docs/README.md"):
                self.assertNotEqual(findings(name, text), [], name)
        for other in ("https://" + "handymankochi.other-tailnet" + ".ts.net/", "https://" + "evil." + LIVE_SITE + ".attacker.dev/",
                      "https://" + "staging-" + LIVE_SITE + "/", "https://" + "handyman-kochi-git-main-someone" + ".vercel.app/",
                      "see " + "another-board" + ".vercel.app for the board"):
            self.assertNotEqual(findings("README.md", other), [], other)

    def test_the_readme_links_the_live_site_at_its_top(self):
        self.assertIn("https://%s/" % LIVE_SITE, "\n".join(read("README.md").splitlines()[:5]))

    def test_what_is_allowed_passes(self):
        for text in ("http://localhost:8080", "http://127.0.0.1:$PORT/api/health", "https://github.com/someone/handyman-kochi.git",
                     "https://wa.me/91", "xmlns=\"http://www.w3.org/2000/svg\"", "http://<machine-name>.local:8080",
                     "Origin: https://evil.example", "version 3.14.6", "HANDYMAN_MYSQL_HOST       required", "0.0.0.0", "::1",
                     "::ffff:127.0.0.1", "203.0.113.9", "password=env.get(\"HANDYMAN_MYSQL_PASSWORD\", \"\")", "12:34:56"):
            self.assertEqual(findings("deploy/install.sh", text), [], text)

    def test_local_data_and_caches_are_never_committed(self):
        ignored = read(".gitignore").split()
        for wanted in ("data/", "__pycache__/", "*.pyc"):
            self.assertIn(wanted, ignored)
        for name in files_of_the_repository():
            parts = name.replace(os.sep, "/").split("/")
            self.assertFalse(parts[0] == "data" or "__pycache__" in parts or name.endswith((".pyc", ".sqlite3", ".env", ".pem", ".key")),
                             name)
        self.assertNotIn("about.json", files_of_the_repository())      # written on the host by the updater


# ---- the Python --------------------------------------------------------------

REMOVED_MODULES = ("aifc", "asynchat", "asyncore", "audioop", "cgi", "cgitb", "chunk", "crypt", "distutils", "imghdr", "imp",
                   "mailcap", "msilib", "nis", "nntplib", "ossaudiodev", "pipes", "smtpd", "sndhdr", "spwd", "sunau",
                   "telnetlib", "uu", "xdrlib")
BUILTIN_GENERICS = ("list", "dict", "set", "frozenset", "tuple", "type")


def python_files():
    tests = sorted(os.path.join("tests", name) for name in os.listdir(os.path.join(ROOT, "tests")) if name.endswith(".py"))
    return TOP_LEVEL_PYTHON + PACKAGE_PYTHON + tests


def siblings(tree):
    """[(module of the package itself, whether at module level)] for every
    import of one in a file of the package: `from . import storage_sql`,
    `from .storage import StorageError`."""
    found = []
    top = set(id(node) for node in tree.body)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 1:
            names = [node.module.split(".")[0]] if node.module else [alias.name for alias in node.names]
            found += [(name, id(node) in top) for name in names]
        elif isinstance(node, ast.ImportFrom) and node.level > 1:
            raise AssertionError("an import from above the package")
    return found


def imported(tree):
    """[(top-level module name, whether at module level)] for every import in a file
    of something outside its own package."""
    found = []
    top = set(id(node) for node in tree.body)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(alias.name.split(".")[0], id(node) in top) for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.append((node.module.split(".")[0], id(node) in top))
    return found


class ThePython(unittest.TestCase):
    def test_the_site_is_these_files(self):
        self.assertEqual(PACKAGE_PYTHON, sorted([site_file("__init__.py"), site_file("__main__.py")] + SITE_FILES))
        self.assertEqual(TOP_LEVEL_PYTHON, LAUNCHERS)

    def test_the_launchers_only_hand_over_to_the_package(self):
        # `python3 server.py` and `python3 storage_sql.py create-tables` are what
        # hosts already set up run, so they stay; nothing of the site is in them.
        for name, wanted in (("server.py", "handyman_kochi.server"), ("storage_sql.py", "handyman_kochi.storage_sql")):
            tree = ast.parse(read(name), name)
            self.assertEqual(sorted(set(imported(tree))), [("handyman_kochi", True), ("sys", True)], name)
            self.assertIn("from %s import main" % wanted, read(name))
            self.assertLess(len([node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.ClassDef))]), 1, name)
        self.assertEqual(sorted(imported(ast.parse(read(site_file("__main__.py"))))), [("sys", True)])

    def test_every_file_compiles_here(self):
        for name in python_files():
            compile(read(name), name, "exec")       # in memory: no __pycache__ is written

    def test_nothing_newer_than_python_3_7_is_used(self):
        for name in python_files():
            source = read(name)
            if sys.version_info >= (3, 8):
                ast.parse(source, name, feature_version=(3, 7))     # refuses the walrus, match, positional-only arguments...
            tree = ast.parse(source, name)
            for node in ast.walk(tree):
                for too_new in ("NamedExpr", "Match", "TryStar"):
                    self.assertFalse(isinstance(node, getattr(ast, too_new, ())), "%s uses %s (line %s)"
                                     % (name, too_new, getattr(node, "lineno", "?")))
                annotations = []
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    arguments = node.args.args + node.args.kwonlyargs + [node.args.vararg, node.args.kwarg]
                    annotations = [argument.annotation for argument in arguments if argument is not None] + [node.returns]
                elif isinstance(node, ast.AnnAssign):
                    annotations = [node.annotation]
                for annotation in annotations:
                    for part in ast.walk(annotation) if annotation is not None else ():
                        generic = (isinstance(part, ast.Subscript) and isinstance(part.value, ast.Name)
                                   and part.value.id in BUILTIN_GENERICS)
                        self.assertFalse(generic, "%s uses a built-in generic type hint (line %s)" % (name, node.lineno))
                        self.assertFalse(isinstance(part, ast.BinOp) and isinstance(part.op, ast.BitOr),
                                         "%s uses X | Y in a type hint (line %s)" % (name, node.lineno))

    def test_no_module_that_newer_pythons_dropped(self):
        for name in python_files():
            for module, _ in imported(ast.parse(read(name), name)):
                self.assertNotIn(module, REMOVED_MODULES, "%s imports %s" % (name, module))

    def test_only_the_standard_library(self):
        ours = set([PACKAGE])
        standard = getattr(sys, "stdlib_module_names", None)       # Python 3.10 and newer know their own
        for name in python_files():
            in_tests = name.startswith("tests")
            for module, at_module_level in imported(ast.parse(read(name), name)):
                if module == "pymysql":
                    # an exception, and only where a database backend is being set up
                    self.assertEqual((name, at_module_level), (site_file("storage_sql.py"), False))
                elif module == "better_profanity":
                    # the other: the word list behind the word filter, and only inside a
                    # "try", so that the site starts where the package is not installed
                    self.assertEqual((name, at_module_level), (site_file("validation.py"), False))
                elif module == "cryptography":
                    # the third, and the last: approved by the owner on 1 January 2027 for one
                    # thing, sealing what is kept of an account on a site that was given a
                    # secret. In the site, only inside the one function that asks for it; and
                    # in the tests of that, which open a seal with the package alone.
                    self.assertIn((name, at_module_level), ((site_file("storage.py"), False),
                                                            (os.path.join("tests", "test_secret.py"), False)))
                elif module in ours or (in_tests and module in ("helpers",)):
                    continue
                elif standard is not None:
                    self.assertIn(module, standard, "%s imports %s, which is not in the standard library" % (name, module))
                self.assertNotIn(module, ("pytest", "requests", "flask", "django", "numpy", "yaml"), name)

    def test_the_cipher_is_asked_for_in_one_place_and_made_nowhere_else(self):
        tree = ast.parse(read(site_file("storage.py")))
        inside = dict((id(node), function.name) for function in ast.walk(tree) if isinstance(function, ast.FunctionDef)
                      for node in ast.walk(function))
        asked = [(inside.get(id(node)), node.module) for node in ast.walk(tree)
                 if isinstance(node, (ast.Import, ast.ImportFrom)) and "cryptography" in ast.dump(node)]
        self.assertEqual(sorted(asked), [("seal_cipher", "cryptography.exceptions"),
                                         ("seal_cipher", "cryptography.hazmat.primitives.ciphers.aead"),
                                         ("seal_cipher", "cryptography.hazmat.primitives.hashes"),
                                         ("seal_cipher", "cryptography.hazmat.primitives.kdf.hkdf")])
        # Nothing of a cipher is put together in the site itself: what is sealed goes through the
        # package's own encrypt and decrypt, and the only hashing done by hand is HMAC, whole.
        for name in SITE_MODULES:
            source = read(site_file(name))
            for made_here in (" ^ ", "Cipher(", "modes.", "algorithms."):
                self.assertNotIn(made_here, source, "%s: %s" % (name, made_here))
        source = read(site_file("storage.py"))
        self.assertEqual((source.count(".aead.encrypt("), source.count(".aead.decrypt(")), (1, 1))

    def test_the_default_site_never_loads_the_database_code(self):
        # storage_sql is imported only inside the functions that build a database backend
        for name in ("__init__.py", "__main__.py", "server.py", "board.py", "cache.py", "storage.py"):
            tree = ast.parse(read(site_file(name)), name)
            for module, at_module_level in siblings(tree):
                self.assertFalse(module == "storage_sql" and at_module_level, name)
            for module, at_module_level in imported(tree):
                self.assertNotIn(module, ("sqlite3",) if at_module_level else (), name)
        self.assertIn(("storage_sql", False), siblings(ast.parse(read(site_file("storage.py")))))   # it is there, and only so

    def test_the_layers_talk_only_downwards(self):
        allowed = {"server.py": {"board", "cache", "storage"}, "board.py": {"storage", "validation"},
                   "storage.py": {"storage_sql"}, "storage_sql.py": {"storage"}, "validation.py": set(),
                   # cache.py only knows the name of the cache that is kept in the database;
                   # wsgi.py is another way in to server.py, as the launchers are, and for a
                   # host that builds the site before running it, to the command that makes the tables.
                   "cache.py": {"storage_sql"}, "wsgi.py": {"server", "storage_sql"}}
        ours = set(os.path.splitext(name)[0] for name in SITE_MODULES)
        for name, may in allowed.items():
            tree = ast.parse(read(site_file(name)), name)
            uses = set(module for module, _ in siblings(tree) if module in ours)
            self.assertLessEqual(uses, may, "%s imports %s" % (name, sorted(uses - may)))
            self.assertEqual(uses, may, "%s no longer uses %s" % (name, sorted(may - uses)))   # the check still sees them
            # and never by the package's full name, which would slip past this check
            self.assertNotIn(PACKAGE, [module for module, _ in imported(tree)], name)
        board_source = read(site_file("board.py"))
        for word in ("http.server", "socket", "sqlite3", "BaseHTTPRequestHandler", "SELECT ", "INSERT "):
            self.assertNotIn(word, board_source, "board.py knows about %s" % word)
        server_source = read(site_file("server.py"))
        for word in ("clean_text", "clean_contact", "clean_budget", "sniff(", "sqlite3", "SELECT ", "posts_per_hour"):
            self.assertNotIn(word, server_source, "server.py knows about %s" % word)


class TheTestsAreNeverDeployed(unittest.TestCase):
    """The updater of a machine set up with deploy/ copies every top-level
    *.py, every *.py of the handyman_kochi package, and its static/*.
    Tests live in tests/ so that they are never among them. (The live site,
    on Vercel, is built from the whole repository and runs the package:
    there it is the second test below that keeps the tests out of it.)"""

    def test_the_updater_copies_only_top_level_python_the_package_and_static(self):
        script = read("deploy", "update.sh")
        loops = re.findall(r'(?m)^\s*for path in (.+?); do$', script)
        self.assertEqual(loops, ['"$SRC"/*.py', '"$SRC/$code"/*.py', '"$SRC/$code"/static/*'])
        self.assertEqual(re.findall(r'(?m)^\s*code="(.*)"$', script), ["handyman_kochi"])        # the one folder besides the top
        self.assertIn('install -m 0644 "$path" "$stage/"', script)
        self.assertNotRegex(script, r"\btests\b")
        self.assertNotRegex(script, r'(?m)^\s*(?:cp|rsync|install)\b[^\n]*"\$SRC"/?\s')     # never the checkout as a whole
        self.assertNotRegex(script, r"\*\*|-name '\*\.py'|find ")
        for other in ("install.sh", "setup.sh"):       # these copy the units and the updater, never the code
            self.assertNotRegex(read("deploy", other), r"\btests\b|\*\.py")

    def test_nothing_at_the_top_level_is_a_test_or_needs_one(self):
        for name in TOP_LEVEL_PYTHON + PACKAGE_PYTHON:
            self.assertFalse(os.path.basename(name).startswith("test") or os.path.basename(name) in ("helpers.py", "conftest.py"), name)
            modules = [module for module, _ in imported(ast.parse(read(name), name))]
            for module in ("unittest", "helpers", "tests", "doctest"):
                self.assertNotIn(module, modules, "%s imports %s" % (name, module))

    def test_the_tests_are_all_in_their_folder(self):
        for name in files_of_the_repository():
            base = os.path.basename(name)
            if base.startswith("test_") and base.endswith(".py"):
                self.assertEqual(os.path.dirname(name), "tests", name)
        self.assertFalse(os.path.exists(os.path.join(ROOT, "tests", "__init__.py")))     # run with: discover -s tests

    def test_the_tests_use_neither_the_repository_s_data_folder_nor_a_fixed_port(self):
        for name in python_files():
            if not name.startswith("tests"):
                continue
            source = read(name)
            self.assertNotRegex(source, r"""os\.path\.join\(ROOT,\s*['"]data['"]""", name)
            self.assertNotRegex(source, r"""HANDYMAN_PORT\s*=\s*['"]\d""", name)


class TheSandbox(unittest.TestCase):
    """deploy/handyman-kochi.service: what the site may do on its machine.
    Rule 2: do not weaken it. A change here should be a decision, not a slip."""

    @classmethod
    def setUpClass(cls):
        lines = [line.strip() for line in read("deploy", "handyman-kochi.service").splitlines()]
        cls.lines = [line for line in lines if line and not line.startswith("#")]

    def test_it_runs_as_its_own_user_with_no_privileges(self):
        for line in ("User=handyman", "Group=handyman", "NoNewPrivileges=yes", "CapabilityBoundingSet=", "AmbientCapabilities=",
                     "PrivateUsers=yes", "RestrictSUIDSGID=yes"):
            self.assertIn(line, self.lines)

    def test_it_can_write_only_its_own_data(self):
        for line in ("ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes", "PrivateDevices=yes",
                     "StateDirectory=handyman-kochi", "UMask=0027", "ProtectKernelTunables=yes", "ProtectKernelModules=yes",
                     "ProtectControlGroups=yes", "MemoryDenyWriteExecute=yes", "RestrictNamespaces=yes",
                     "SystemCallFilter=@system-service"):
            self.assertIn(line, self.lines)
        for line in self.lines:
            self.assertFalse(line.startswith(("ReadWritePaths=", "BindPaths=", "SupplementaryGroups=")), line)

    def test_it_speaks_only_tcp_on_its_port(self):
        for line in ("RestrictAddressFamilies=AF_INET AF_INET6", "SocketBindAllow=tcp:8080", "SocketBindDeny=any"):
            self.assertIn(line, self.lines)

    def test_it_is_bounded(self):
        for start in ("CPUQuota=", "MemoryMax=", "TasksMax=", "LimitNOFILE="):
            self.assertEqual(len([line for line in self.lines if line.startswith(start)]), 1, start)

    def test_python_runs_without_the_user_s_environment_or_bytecode(self):
        self.assertIn("ExecStart=/usr/bin/python3 -E -s -B -u /opt/handyman-kochi/server.py", self.lines)
        self.assertIn("EnvironmentFile=-/etc/handyman-kochi/site.env", self.lines)      # host settings stay on the host
        for line in self.lines:
            self.assertNotRegex(line, r"(?i)^Environment=.*(PASSWORD|SECRET|TOKEN|MYSQL)")


class TheBuild(unittest.TestCase):
    """The workflow that runs these tests on every push and pull request."""

    @classmethod
    def setUpClass(cls):
        cls.workflow = read(".github", "workflows", "tests.yml")

    def test_it_runs_the_whole_suite_with_only_the_word_filter_s_package_installed(self):
        self.assertIn("python -m unittest discover -s tests -v", self.workflow)
        self.assertIn("python -m py_compile " + " ".join(LAUNCHERS + PACKAGE_PYTHON), self.workflow)
        # One thing is installed, by name, version and hash: what requirements.txt
        # lists, so that the tests of the word filter run. Nothing else.
        self.assertEqual(re.findall(r"(?m)^\s*run: (.*\b(?:pip3?|apt-get|brew|npm|curl|wget)\b.*)$", self.workflow),
                         ["python -m pip install --require-hashes -r requirements.txt"])

    def test_it_runs_on_pushes_and_pull_requests(self):
        self.assertRegex(self.workflow, r"(?m)^on:\n(?:  .*\n)*?  push:")
        self.assertRegex(self.workflow, r"(?m)^  pull_request:")
        self.assertNotIn("pull_request_target", self.workflow)      # that one would run a stranger's code with the repository's rights

    def test_it_may_only_read_the_repository_and_holds_no_secrets(self):
        self.assertRegex(self.workflow, r"(?m)^permissions:\n  contents: read\n")
        self.assertEqual(len(re.findall(r"(?m)^\s*permissions:", self.workflow)), 1)
        self.assertNotIn("secrets.", self.workflow)
        self.assertNotRegex(self.workflow, r"(?i)\bwrite\b|id-token|GITHUB_TOKEN")
        self.assertIn("persist-credentials: false", self.workflow)

    def test_it_covers_an_older_python_and_the_newest(self):
        versions = re.search(r"python-version: \[(.+)\]", self.workflow).group(1)
        self.assertIn('"3.9"', versions)         # what an older machine of one's own runs; the live site's host picks its own
        self.assertIn('"3.x"', versions)         # the newest there is
        for uses in re.findall(r"uses: (\S+.*)", self.workflow):
            # GitHub's own, pinned by the full commit, so a tag moved later cannot change what runs; the version is noted beside it
            self.assertRegex(uses, r"^actions/(checkout|setup-python)@[0-9a-f]{40}\s+# v\d+(\.\d+)*$")

    def test_the_documents_say_how_to_run_the_tests(self):
        for name in ("AGENTS.md", "README.md"):
            self.assertIn("python3 -m unittest discover -s tests", read(name), name)
        self.assertNotIn("no test framework", read("AGENTS.md"))


if __name__ == "__main__":
    unittest.main()
