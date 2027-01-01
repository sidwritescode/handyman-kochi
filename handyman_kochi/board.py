"""The rules of Handyman Kochi: the service layer.

Everything the board decides lives here: what a valid post is, how jobs are
ordered, what counts as a like, how many comments a job keeps, when old jobs
roll off. server.py turns HTTP requests into calls on a Board; the Board
turns them into calls on the storage interfaces in storage.py.

Nothing in this file knows about HTTP, files or SQL. That is the point: the
same rules run whether jobs live in JSON files today or a database tomorrow.

Limits, with the environment variable that overrides each default:
  HANDYMAN_MAX_IMAGE_MB   largest single photo (5)
  HANDYMAN_MAX_AUDIO_MB   largest single audio clip (5)
  HANDYMAN_MAX_DATA_MB    total space attachments may use (1024)
  HANDYMAN_MAX_JOBS       most jobs kept on the board (500)
  HANDYMAN_WHATSAPP_NUMBER  the WhatsApp number people message to sign in
                            (none: nobody can sign in, everything else works)
  HANDYMAN_REQUIRE_SIGN_IN  0 to let people post, comment, like and see a
                            poster's number without signing in (default: a
                            board people can sign in to asks them to)

Storage is a fixed budget. When the board is full, the oldest jobs roll off
to make room for new ones, so disk use can never grow past the limits above.
"""

import hashlib
import json
import math
import os
import re
import secrets
import sys
import threading
import time

from . import validation
from .storage import MediaInUse

MB = 1024 * 1024

CATEGORIES = (
    "plumbing", "electrical", "carpentry", "painting", "cleaning",
    "appliance", "garden", "moving", "other",
)

MEDIA_TYPES = {
    "jpg": ("image/jpeg", "image"),
    "png": ("image/png", "image"),
    "gif": ("image/gif", "image"),
    "webp": ("image/webp", "image"),
    "mp3": ("audio/mpeg", "audio"),
    "wav": ("audio/wav", "audio"),
    "ogg": ("audio/ogg", "audio"),
    "webm": ("audio/webm", "audio"),
    "m4a": ("audio/mp4", "audio"),
    "aac": ("audio/aac", "audio"),
    "flac": ("audio/flac", "audio"),
}
# These patterns are the only gate between what a visitor sends and a file
# name or a row, so they end with \Z: "$" would also match before a final newline.
MEDIA_NAME_RE = re.compile(r"^[0-9a-f]{24}\.(%s)\Z" % "|".join(MEDIA_TYPES))
JOB_ID_RE = re.compile(r"^\d{13}-[0-9a-f]{8}\Z")

# What a visitor can do to a job: the counter it adds to, the slot it uses up
# (a like and a dislike share one vote), how many seconds before the same
# visitor counts again, and whether the counter stops at the cap.
REACTIONS = {
    "view": ("views", "view", 3600, False),
    "like": ("likes", "vote", 86400, True),
    "dislike": ("dislikes", "vote", 86400, True),
}


class BoardError(Exception):
    """A request the board refuses. `status` is the matching HTTP status."""

    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status
        self.message = message


class Settings(object):
    """Every limit of the board in one place, with its default."""

    def __init__(self, **overrides):
        self.max_image_bytes = 5 * MB
        self.max_audio_bytes = 5 * MB
        self.max_data_bytes = 1024 * MB      # all attachments of posted jobs together
        self.max_jobs = 500
        self.max_media_per_job = 6
        self.max_comments_per_job = 100      # the oldest comment drops off after that
        self.max_comment_chars = 500
        # Likes and dislikes are counted up to this, then shown as "100+" and
        # left alone: one more is stored (cap + 1) and the counter stops there.
        self.counter_cap = 100
        self.max_budget = 10000000
        self.orphan_age_seconds = 3600       # an upload never attached to a job
        self.sweep_interval_seconds = 600
        self.posts_per_hour = 30             # each per visitor
        self.uploads_per_hour = 120
        self.comments_per_hour = 20
        self.reactions_per_hour = 600
        self.resolves_per_hour = 60          # marking a job resolved, or open again
        self.max_profiles = 2000             # people remembered; the least active go first
        self.people_shown = 50               # how many of them the list of people shows
        self.max_users = 5000                # accounts remembered; whoever signed in longest ago goes first
        self.browsers_per_user = 8           # browsers one account stays known on
        self.sign_ins_per_hour = 30          # sign-in codes one address may ask for (a phone network puts many people behind one)
        self.sign_in_seconds = 600           # how long a sign-in code is good for
        self.messages_per_hour = 30          # WhatsApp messages from one person that are looked at
        self.renames_per_hour = 20           # times one visitor may change the name on their account
        self.erases_per_hour = 5             # times one visitor may ask for everything of theirs to be erased
        self.whatsapp_number = ""            # digits with country code; "" means signing in is off
        # Whether posting, commenting, liking and seeing a poster's number
        # need a sign-in. Reading the board never does. On unless the host
        # turns it off; a board with no WhatsApp number, which nobody can
        # sign in to, never asks (Board.sign_in_required).
        self.require_sign_in = True
        for name, value in overrides.items():
            if not hasattr(self, name):
                raise TypeError("unknown setting %r" % name)
            setattr(self, name, value)

    @property
    def max_upload_bytes(self):
        return max(self.max_image_bytes, self.max_audio_bytes)

    @property
    def max_pending_bytes(self):
        """Budget for uploads not yet attached to a job.

        It is separate from max_data_bytes: only a posted job can make older
        jobs roll off, so a flood of stray uploads cannot push real jobs off
        the board. Worst case on disk is max_data_bytes + max_pending_bytes.
        """
        return max(100 * MB, self.max_media_per_job * self.max_upload_bytes)

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        return cls(
            max_image_bytes=int(env.get("HANDYMAN_MAX_IMAGE_MB", "5")) * MB,
            max_audio_bytes=int(env.get("HANDYMAN_MAX_AUDIO_MB", "5")) * MB,
            max_data_bytes=int(env.get("HANDYMAN_MAX_DATA_MB", "1024")) * MB,
            max_jobs=max(1, int(env.get("HANDYMAN_MAX_JOBS", "500"))),
            whatsapp_number=re.sub(r"[^0-9]", "", env.get("HANDYMAN_WHATSAPP_NUMBER", "")),
            require_sign_in=env.get("HANDYMAN_REQUIRE_SIGN_IN", "").strip().lower() not in ("0", "false", "no", "off"),
        )


def comment_count(job):
    """How many comments a job has, whether or not the comments were loaded."""
    if "comment_count" in job:
        return int(job["comment_count"])
    return len(job.get("comments") or [])


class Ranking(object):
    """How the board is ordered: newest first, lifted by engagement.

    Engagement is how much a job has been clicked, liked and commented on. A
    comment takes more effort than a like, and a like more than a click, so
    they weigh 5, 3 and 1. Each doubling of engagement moves a job up as if it
    had been posted `hours_per_doubling` hours later. Dislikes are counted and
    shown, but never move a job in either direction.

    The formula is plain numbers so that a database can apply it too; see
    JobStorage.list_ranked.
    """

    def __init__(self, hours_per_doubling=6, view_weight=1, like_weight=3, comment_weight=5):
        self.hours_per_doubling = hours_per_doubling
        self.view_weight = view_weight
        self.like_weight = like_weight
        self.comment_weight = comment_weight

    def engagement(self, job):
        return (self.view_weight * int(job.get("views", 0))
                + self.like_weight * int(job.get("likes", 0))
                + self.comment_weight * comment_count(job))

    def score(self, job):
        """Higher is first."""
        boost_hours = self.hours_per_doubling * math.log(1 + self.engagement(job), 2)
        return job.get("created", 0) + 3600 * boost_hours


class Standing(object):
    """How active a person is, as one number.

    What they did counts in full: a post takes more effort than a comment,
    and a comment more than a vote, so they weigh 10, 4 and 2. A like and a
    dislike are both taking part, and count the same. What their posts
    received counts too, but only by its size: each doubling of the views
    on their posts adds `views_weight`, so looking at a post again and
    again buys very little.
    """

    def __init__(self, post_weight=10, comment_weight=4, vote_weight=2, views_weight=5):
        self.post_weight = post_weight
        self.comment_weight = comment_weight
        self.vote_weight = vote_weight
        self.views_weight = views_weight

    def score(self, person):
        """Higher is first. `person` has posts, comments, likes, dislikes and views."""
        return int(round(
            self.post_weight * person["posts"]
            + self.comment_weight * person["comments"]
            + self.vote_weight * (person["likes"] + person["dislikes"])
            + self.views_weight * math.log(1 + person["views"], 2)))


# ---- validation -----------------------------------------------------------

def sniff(head):
    """Identify a file from its first bytes. Returns its extension or None.

    The browser's claimed content type and file name are never trusted.
    """
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    if head[:4] == b"fLaC":
        return "flac"
    if head[4:8] == b"ftyp":
        if head[8:12] in (b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"avif"):
            return None
        return "m4a"
    if head[:3] == b"ID3":
        return "mp3"
    if len(head) >= 2 and head[0] == 0xFF:
        if head[1] & 0xF6 == 0xF0:
            return "aac"
        if head[1] & 0xE0 == 0xE0:
            return "mp3"
    return None


def clean_text(value, limit, label, multiline=False):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise BoardError(400, "%s must be text." % label)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    if multiline:
        value = "".join(ch for ch in value if ch == "\n" or ch == "\t" or ord(ch) >= 32)
        value = re.sub(r"\n{4,}", "\n\n\n", value)
    else:
        value = " ".join("".join(ch if ord(ch) >= 32 else " " for ch in value).split())
    value = value.strip()
    if len(value) > limit:
        raise BoardError(400, "%s is too long (limit %d characters)." % (label, limit))
    return value


def clean_words(value, limit, label, multiline=False):
    """clean_text for what a visitor writes to be shown on the board: tidied
    the same way, and refused if it holds a word the board does not allow
    (validation.py). Only what is being posted passes through here; what is
    already stored is never checked again."""
    text = clean_text(value, limit, label, multiline)
    problem = validation.problem(text, label)
    if problem:
        raise BoardError(400, problem)
    return text


def clean_budget(value, most):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise BoardError(400, "Budget must be a number.")
    try:
        amount = int(float(value))
    except (TypeError, ValueError, OverflowError):
        raise BoardError(400, "Budget must be a number.")
    if amount <= 0:
        return None
    if amount > most:
        raise BoardError(400, "Budget is too large.")
    return amount


# ---- who a visitor is --------------------------------------------------------
#
# Underneath any sign-in, and on a board that has none, a visitor is a
# browser: it makes up a private key once and sends it with
# every request. The board never stores the key itself, only a hash of it,
# which is enough to recognise the same browser again: to let the person who
# posted a job remove it, and to give them one name on everything they write.
# It is "this browser on this device", nothing more: clear the browser's data
# and the board sees a stranger.

VISITOR_KEY_RE = re.compile(r"^[0-9A-Za-z_-]{20,128}\Z")

NAME_FIRST = ("Cheerful", "Quiet", "Handy", "Bright", "Kind", "Swift", "Steady", "Sunny",
              "Clever", "Gentle", "Brave", "Calm", "Lucky", "Merry", "Patient", "Tidy")
NAME_SECOND = ("Kingfisher", "Coconut", "Monsoon", "Backwater", "Lantern", "Ferry", "Mango", "Jackfruit",
               "Pepper", "Cardamom", "Houseboat", "Banyan", "Lotus", "Tamarind", "Catamaran", "Heron")


# A contact is a phone number of ten digits, nothing else, so that the
# buttons on a card always lead somewhere. The digits are all that is taken:
# no spaces, no dashes, no +91 or 0 in front, and no email address. The page
# helps people get there; here it is only checked. (Jobs posted before this
# rule keep the contact they have: nothing stored is ever checked again.)
CONTACT_RE = re.compile(r"^[0-9]{10}\Z")
CONTACT_HELP = ("Please give a 10-digit phone number, digits only: no spaces, no dashes, no +91 or 0 in front, "
                "and no email address.")
# Email was accepted once, at these providers. The list is empty now and
# stays, because /api/about still sends it as limits.email_providers to
# pages that were opened before the rule changed.
EMAIL_PROVIDERS = ()


def clean_contact(value):
    """A way to reach the poster: exactly ten digits. Anything else is
    refused, also a number that would be right without its spaces or +91.

    Only the space around it is dropped, so what is kept is what was sent.
    """
    text = clean_text(value, 120, "The contact")
    if not text:
        raise BoardError(400, "Please say how to reach you: a 10-digit phone number.")
    if not CONTACT_RE.match(text):
        raise BoardError(400, CONTACT_HELP)
    return text


# A sign-in code: six of these, shown as ABC-DEF. No I, O, 0 or 1, which
# read alike. 32 to the 6th is about a thousand million codes, of which a
# handful are waiting at any moment, each for a few minutes.
CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]{3})-?([A-Za-z0-9]{3})(?![A-Za-z0-9])")
SIGN_OUT_RE = re.compile(r"^\W*(sign\s*out|log\s*out)\W*\Z", re.IGNORECASE)
DELETE_RE = re.compile(r"^\W*(delete|erase|remove)\s+my\s+account\W*\Z", re.IGNORECASE)
SITE_NAME = "Handyman Kochi"
# What /api/health says of the WhatsApp side (Board.whatsapp_seen), and how long a note of it is kept.
WHATSAPP_EVENTS = ("verified", "verify_refused", "delivered", "refused", "message", "signed_in")
WHATSAPP_EVENT_SECONDS = 30 * 24 * 3600


def visitor_id(key):
    """The stored form of a visitor's private key, or "" if none was sent."""
    if not isinstance(key, str) or not VISITOR_KEY_RE.match(key):
        return ""
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def given_name(who):
    """A name for someone who did not give one. Always the same for the same
    visitor, so their posts and comments carry one name without anything
    having to be remembered."""
    digest = hashlib.sha256(("name:" + who).encode("utf-8")).digest()
    return "%s %s %d" % (NAME_FIRST[digest[0] % len(NAME_FIRST)], NAME_SECOND[digest[1] % len(NAME_SECOND)],
                         10 + digest[2] % 90)


def public(job, with_comments=False, viewer=""):
    """A job as visitors may see it.

    The list of jobs carries only a comment count; one job on its own
    (with_comments=True) carries the comments too. Jobs stored before
    engagement existed have none of these fields, hence the defaults.
    `viewer` is whoever is asking: their visitor_id, or the set of every id
    that is them (someone signed in is their account and each browser they
    signed in from). "mine" tells their page which jobs it may offer to
    remove. Who owns a job is never sent out.
    """
    out = dict((key, value) for key, value in job.items() if key not in ("delete_hash", "comments", "owner"))
    out["mine"] = bool(job.get("owner")) and (job["owner"] in viewer if isinstance(viewer, (set, frozenset))
                                               else job["owner"] == viewer)
    out["resolved"] = int(job.get("resolved", 0) or 0)   # when its poster marked it resolved, 0 while open
    out["views"] = int(job.get("views", 0))
    out["likes"] = int(job.get("likes", 0))
    out["dislikes"] = int(job.get("dislikes", 0))
    out["comment_count"] = comment_count(job)
    if with_comments:
        out["comments"] = job.get("comments") or []
    return out


def _media_names(job):
    """The attachments of a stored job, by name: only names of the form the
    board gives them, whatever else an old or damaged record may hold."""
    return [item["file"] for item in job.get("media") or []
            if isinstance(item, dict) and MEDIA_NAME_RE.match(str(item.get("file", "")))]


# ---- the board ---------------------------------------------------------------

class Board(object):
    """Everything a visitor can do, as plain method calls.

    `client` arguments identify the visitor for rate limits and votes; the
    HTTP layer passes their network address. Methods raise BoardError for
    anything refused, and return plain dicts ready to be sent out.
    """

    def __init__(self, jobs, media, throttle, settings=None, ranking=None, about_file=None, storage_kind="file",
                 profiles=None, standing=None, users=None, cache=None):
        self.jobs = jobs            # storage.JobStorage
        self.media = media          # storage.MediaStorage
        self.throttle = throttle    # storage.Throttle
        self.profiles = profiles    # storage.ProfileStorage, or None: people are then known only by their jobs
        self.users = users          # storage.CachedUserStorage, or None: nobody can sign in
        self.cache = cache          # cache.Cache, where sign-in codes wait; None: nobody can sign in
        self.settings = settings or Settings()
        self.ranking = ranking or Ranking()
        self.standing = standing or Standing()
        self.about_file = about_file
        self.storage_kind = storage_kind
        self._room_lock = threading.Lock()
        self._sweep_lock = threading.Lock()
        self._last_sweep = 0.0
        self.sweep_orphans(force=True)

    # ---- reading ---------------------------------------------------------

    def list_jobs(self, visitor=""):
        """All jobs in board order, without their comments."""
        viewer, hide = self._person(visitor)[1], self._numbers_hidden_from(visitor)
        return [self._shown(job, viewer, hide) for job in self.jobs.list_ranked(self.ranking)]

    def get_job(self, job_id, visitor=""):
        """One job with its comments."""
        return self._shown(self._find(job_id), self._person(visitor)[1], self._numbers_hidden_from(visitor), with_comments=True)

    def name_for(self, typed, visitor, client):
        """The name to put on something a visitor writes. Someone signed in
        writes under the name on their account, whatever was typed: that is
        the point of an account, and the name is changed there (rename), not
        post by post. Anyone else gets the name they typed, or else the one
        the board gives them."""
        session = self._session(visitor_id(visitor))
        if session is not None:
            return self._name_of(session["user"])
        typed = clean_words(typed, 80, "Your name")
        if typed:
            return typed
        return given_name(visitor_id(visitor) or "address:" + client)

    # ---- who is asking -----------------------------------------------------

    def _session(self, browser):
        """The sign-in of this browser, or None. Trouble reading accounts
        must not stop anyone using the board as the visitor they are."""
        if self.users is None or not browser or not self.settings.whatsapp_number:
            return None   # with no number to sign in through, accounts are not even looked at
        try:
            return self.users.session(browser)
        except Exception as exc:
            sys.stderr.write("could not look up a sign-in: %r\n" % (exc,))
            return None

    def _person(self, visitor):
        """Who a visitor is, as (who, every id that is them).

        `who` is what they act as: it goes on what they post and is what
        their activity is counted under. For a browser that is not signed in
        that is its visitor_id, and the only id that is them. Someone signed
        in acts as their account, and is also every browser they ever signed
        in from, so what they posted before signing in, and from their other
        devices, is theirs here too. No key at all is ("", nobody).
        """
        browser = visitor_id(visitor)
        if not browser:
            return "", frozenset()
        session = self._session(browser)
        if session is None:
            return browser, frozenset((browser,))
        user_id = session["user_id"]
        return user_id, frozenset([browser, user_id] + self.users.browsers_of(user_id))

    # ---- what needs a sign-in ---------------------------------------------------
    #
    # Reading is always free: the jobs, their comments, the list of people.
    # A board people can sign in to asks for a sign-in before someone
    # posts, comments, likes or dislikes, and before it shows them a
    # poster's number, unless its host turned that off
    # (Settings.require_sign_in). A board nobody can sign in to cannot ask
    # for it, whatever its host says: it would only be a board nobody can
    # post on.

    def sign_in_required(self):
        return bool(self.settings.require_sign_in and self.settings.whatsapp_number)

    def _needs_sign_in(self, visitor, to_do):
        if self.sign_in_required() and self._session(visitor_id(visitor)) is None:
            raise BoardError(401, "Please sign in to %s." % to_do)

    def _numbers_hidden_from(self, visitor):
        return self.sign_in_required() and self._session(visitor_id(visitor)) is None

    @staticmethod
    def _shown(job, viewer, hide, with_comments=False):
        """A job as this visitor may see it: as anyone may (public()), but
        with the poster's number left out where it is hidden from them. Their
        own jobs keep it: it is theirs."""
        out = public(job, with_comments, viewer=viewer)
        if hide and not out["mine"]:
            out["contact"] = ""
            out["contact_hidden"] = True
        return out

    # ---- signing in ----------------------------------------------------------
    #
    # Nobody types a password and the board sends nothing. The page shows a
    # code; the visitor sends that code from their own WhatsApp to the
    # board's number; WhatsApp tells the board who sent it, and the browser
    # that was shown the code is signed in as that person. It makes someone
    # the same person on every device, and a board that has it asks for it
    # before posting, commenting, liking and showing a number (above).

    def sign_in_offered(self):
        """Whether someone could sign in right now."""
        return bool(self.settings.whatsapp_number and self.cache is not None
                    and self.users is not None and self.users.ready())

    def me(self, visitor):
        """What a visitor's own page may know about them."""
        out = {"sign_in": self.sign_in_offered(), "signed_in": False}
        if self.sign_in_required():
            out["sign_in_required"] = True
        session = self._session(visitor_id(visitor))
        if session is not None:
            user = session["user"]
            phone = user.get("phone") or ""
            out.update(signed_in=True, name=self._name_of(user),
                       # Their own number: the contact of whatever they post (see _contact_of).
                       contact=self._contact_of(user),
                       phone=("\u2022\u2022\u2022\u2022\u2022\u2022 " + phone[-4:]) if phone else "")
        return out

    @staticmethod
    def _contact_of(user):
        """The number a signed-in person's posts carry: the one WhatsApp
        vouched for, as the ten digits a post's contact is. "" when WhatsApp
        gave the board no number for them (they hide it from businesses) or
        one from another country, which a post cannot carry: then they type
        one, as someone not signed in does."""
        phone = user.get("phone") or ""
        return phone[2:] if len(phone) == 12 and phone.startswith("91") and CONTACT_RE.match(phone[2:]) else ""

    def start_sign_in(self, visitor, client):
        """Give this browser a code to send from WhatsApp."""
        if not self.sign_in_offered():
            raise BoardError(404, "Signing in is not set up on this board.")
        browser = visitor_id(visitor)
        if not browser:
            raise BoardError(400, "This browser cannot sign in yet. Please reload the page and try again.")
        if not self.throttle.allow("signin:" + client, self.settings.sign_ins_per_hour, 3600):
            raise BoardError(429, "Too many tries from this device. Please try again later.")
        for _ in range(5):
            code = "".join(secrets.choice(CODE_LETTERS) for _ in range(6))
            if self.cache.add("signin:" + code, browser, ttl=self.settings.sign_in_seconds):
                break
        else:
            raise BoardError(503, "Could not make a code just now. Please try again.")
        shown = code[:3] + "-" + code[3:]
        return {"code": shown, "number": self.settings.whatsapp_number,
                "text": "Sign me in to %s. My code is %s" % (SITE_NAME, shown),
                "expires": self.settings.sign_in_seconds}

    @staticmethod
    def _name_of(user):
        """What someone signed in is called: the name on their account (their
        WhatsApp name to begin with, or one they chose since), or else the
        name the board makes up for them, always the same one."""
        return user.get("name") or given_name(user["id"])

    def rename(self, visitor, data, client):
        """Change the name on a signed-in visitor's account. An empty name
        puts them back on the one the board gives them. What they already
        posted keeps the name it was posted under: posts are never edited."""
        session = self._session(visitor_id(visitor))
        if session is None:
            raise BoardError(403, "Sign in to keep a name of your own. Until then, the name you type on a post "
                                  "or a comment is the one that is used.")
        name = clean_words(data.get("name"), 80, "Your name")
        if not self.throttle.allow("rename:" + client, self.settings.renames_per_hour, 3600):
            raise BoardError(429, "Too many changes from this device. Please try again later.")
        self.users.rename(session["user_id"], name)
        return self.me(visitor)

    def sign_out(self, visitor):
        """Sign this browser out. What it posted while signed in stays its account's."""
        browser = visitor_id(visitor)
        if self.users is not None and browser:
            self.users.sign_out(browser)
        return self.me(visitor)

    def whatsapp_message(self, wa, phone, name, text):
        """Someone sent a message to the board's WhatsApp number. Returns
        what to answer, or None to say nothing.

        `wa` is the id WhatsApp gives the sender and `phone` their number;
        either may be "" but not both. That they are who WhatsApp says is the
        caller's business (server.py checks the signature of the delivery).

        The number may be one that people also write to about other things,
        so a message that has nothing to do with the board gets no answer.
        """
        wa, phone = str(wa or "")[:64], re.sub(r"[^0-9]", "", str(phone or ""))[:20]
        if not (wa or phone) or not isinstance(text, str) or not self.sign_in_offered():
            return None
        self.whatsapp_saw("message")
        if not self.throttle.allow("wa:" + (wa or phone), self.settings.messages_per_hour, 3600):
            return None
        text = text[:500]
        if SIGN_OUT_RE.match(text):
            signed_out = self.users.sign_out_everywhere(wa, phone)
            if signed_out is None:
                return None   # no account: not about the board
            return "You are signed out of %s on every browser." % SITE_NAME
        if DELETE_RE.match(text):
            return self._erase_account(wa, phone)
        for match in list(CODE_RE.finditer(text))[:5]:
            code = (match.group(1) + match.group(2)).upper()
            if any(letter not in CODE_LETTERS for letter in code):
                continue
            browser = self.cache.get("signin:" + code)
            if not browser:
                continue
            try:
                name = clean_words(name, 80, "The name")   # one the board does not allow is not taken over
            except BoardError:
                name = ""
            self.users.sign_in(wa, phone, name, str(browser), int(time.time()))
            self.cache.delete("signin:" + code)   # a code works once
            self.whatsapp_saw("signed_in")
            return ("You are signed in to %s. Go back to the page: it will show your name in a moment.\n\n"
                    "If this was not you, reply SIGN OUT." % SITE_NAME)
        if SITE_NAME.lower() in text.lower():
            return ("That code was not recognised, or it has run out. Open %s, tap Sign in, "
                    "and send the new code." % SITE_NAME)
        return None

    def _erase_account(self, wa, phone):
        """Someone asked, from their own WhatsApp, to be forgotten: their
        account, every browser's sign-in, their jobs with the attachments,
        and the record of what they did. Comments stay: a comment carries a
        name and nothing that says whose it is. Returns what to answer, or
        None if they have no account."""
        forgotten = self.users.forget(wa, phone)
        if forgotten is None:
            return None   # no account: not about the board
        user_id, browsers = forgotten
        removed = self._erase_what_is_theirs(set([user_id] + list(browsers)))
        return ("Your %s account is erased: the sign-in on every browser, your number and name, "
                "and %s. Comments you wrote stay on the board, as they carry only the name you "
                "typed." % (SITE_NAME, "%d job%s you posted" % (removed, "" if removed == 1 else "s") if removed
                            else "no jobs, as you had none on the board"))

    def _erase_what_is_theirs(self, theirs):
        """Remove every job owned by one of these ids, with its attachments,
        and the record of what those ids did. Returns how many jobs went."""
        removed = 0
        with self._room_lock:
            for job in self.jobs.list_jobs():
                if job.get("owner") in theirs:
                    self._drop_job(job, "erased at its poster's request")
                    removed += 1
        if self.profiles is not None:
            try:
                self.profiles.remove_profiles(sorted(theirs))
            except Exception as exc:
                sys.stderr.write("could not forget activity: %r\n" % (exc,))
        return removed

    def erase_me(self, visitor, client):
        """Erase a visitor and what the board holds of them, at their own
        request: every job they posted with its attachments, the record of
        what they did, and, if they are signed in, their account (their
        number, their name, and the sign-in on every browser).

        Who they are is their browser's key, as for removing one post: signed
        in, that is the whole account; not signed in, it is what this browser
        posted. Comments stay, since a comment carries a name and nothing that
        says whose it is. There is no undoing it.
        """
        browser = visitor_id(visitor)
        if not browser:
            raise BoardError(400, "This browser has no key of its own, so the board holds nothing that is its to erase.")
        if not self.throttle.allow("erase:" + client, self.settings.erases_per_hour, 3600):
            raise BoardError(429, "Too many requests from this device. Please try again later.")
        theirs, account = set([browser]), False
        session = self._session(browser)
        if session is not None:
            forgotten = self.users.forget(user_id=session["user_id"])
            if forgotten is not None:
                theirs.update([forgotten[0]] + list(forgotten[1]))
                account = True
        return {"erased": True, "account": account, "jobs": self._erase_what_is_theirs(theirs)}

    def _same_person(self, who):
        """The account behind a browser id that ever signed in, else the id itself."""
        return self.users.person(who) if self.users is not None and who else who

    # ---- people ----------------------------------------------------------

    def _credit(self, who, field, name=""):
        """Note that a visitor did something, for the list of people. `who`
        is their visitor_id; without one there is nobody to credit. This is
        bookkeeping: it must never be the reason the action itself fails."""
        if self.profiles is None or not who:
            return
        try:
            self.profiles.add_activity([(who, name, {field: 1}, int(time.time()))])
        except Exception as exc:
            sys.stderr.write("could not note activity: %r\n" % (exc,))

    def list_people(self, visitor=""):
        """The most active people, best first, and where the asker stands.

        A person is whoever holds one browser key. Their score (Standing) is
        made of what they did (posts, comments, likes and dislikes given)
        and of the views their posts on the board have had. Someone whose
        activity was never recorded (they posted before it was, or no record
        can be kept) still appears, by the jobs of theirs that are on the
        board. Who they are is never sent out: only a name and numbers.
        """
        viewer = self._person(visitor)[0]
        people = {}

        def person(who):
            if who not in people:
                people[who] = {"name": "", "posts": 0, "comments": 0, "likes": 0, "dislikes": 0,
                               "views": 0, "seen": 0, "on_board": 0}
            return people[who]

        # Someone who signed in is one person, whichever of their browsers did what.
        for record in (self.profiles.all_profiles() if self.profiles is not None else []):
            entry = person(self._same_person(record["id"]))
            entry["name"] = entry["name"] or record.get("name") or ""
            entry["seen"] = max(entry["seen"], int(record.get("last_seen") or 0))
            for field in ("posts", "comments", "likes", "dislikes"):
                entry[field] += int(record.get(field, 0) or 0)
        for job in self.jobs.list_jobs():   # newest first
            who = self._same_person(job.get("owner"))
            if not who:
                continue
            entry = person(who)
            entry["on_board"] += 1
            entry["views"] += int(job.get("views", 0) or 0)
            entry["seen"] = max(entry["seen"], int(job.get("created") or 0))
            entry["name"] = entry["name"] or job.get("contact_name") or ""
        for who, entry in people.items():
            entry["posts"] = max(entry["posts"], entry.pop("on_board"))
            account = self.users.user(who) if self.users is not None else None
            # Someone with an account goes by its name; anyone else by the
            # name they last typed, or the one the board gives them.
            entry["name"] = self._name_of(account) if account else entry["name"] or given_name(who)
            entry["score"] = self.standing.score(entry)

        ranked = sorted(people.items(), key=lambda item: (item[1]["score"], item[1]["seen"], item[0]), reverse=True)
        shown, you = [], None
        for place, (who, entry) in enumerate(ranked, 1):
            entry = dict(entry, rank=place, you=bool(viewer) and who == viewer)
            if place <= self.settings.people_shown:
                shown.append(entry)
            if entry["you"]:
                you = entry
        return {"people": shown, "you": you, "total": len(ranked)}

    def _find(self, job_id, comments=True):
        """The job, or a 404. Without `comments` it may come without them,
        which spares a database the fetching of them for a like or a click."""
        look = self.jobs.get_job if comments else self.jobs.peek_job
        job = look(job_id) if JOB_ID_RE.match(str(job_id)) else None
        if job is None:
            raise BoardError(404, "That job is no longer on the board.")
        return job

    # ---- posting ---------------------------------------------------------

    def create_job(self, data, client, visitor=""):
        """Validate a submission and put it on the board. A post cannot be
        edited. It can be removed, but only by the browser that posted it."""
        self._needs_sign_in(visitor, "post a job")
        settings = self.settings
        if not self.throttle.allow("job:" + client, settings.posts_per_hour, 3600):
            raise BoardError(429, "Too many posts from this device. Please try again later.")
        # Someone deciding whether to take a job needs to know what it is,
        # where it is, what it pays and whom to ask, so all of these are
        # required, in the order the form asks for them. Jobs posted before
        # these rules may lack any of them except the title.
        title = clean_words(data.get("title"), 120, "The title")
        if not title:
            raise BoardError(400, "Please say what needs doing.")
        description = clean_words(data.get("description"), 4000, "The description", True)
        if not description:
            raise BoardError(400, "Please describe the job: what is wrong, and anything a handyman should know.")
        area = clean_words(data.get("area"), 80, "The area")
        if not area:
            raise BoardError(400, "Please say where the job is: the area or locality.")
        budget = clean_budget(data.get("budget"), settings.max_budget)
        if budget is None:
            raise BoardError(400, "Please give a budget in rupees, even a rough one.")
        # Someone signed in posts under their own number, the one WhatsApp
        # vouched for, whatever was typed: a number on a card is then one its
        # poster really has. Where the account has none to give, and for
        # anyone not signed in, it is the number they typed.
        session = self._session(visitor_id(visitor))
        contact = (self._contact_of(session["user"]) if session is not None else "") or clean_contact(data.get("contact"))
        who, ids = self._person(visitor)
        names = data.get("media") or []
        if not isinstance(names, list) or len(names) > settings.max_media_per_job:
            raise BoardError(400, "A job can carry at most %d attachments." % settings.max_media_per_job)
        media = []
        for name in names:
            if not isinstance(name, str) or not MEDIA_NAME_RE.match(name):
                raise BoardError(400, "An attachment was not recognised. Please add it again.")
            if not self.media.exists(name):
                raise BoardError(400, "An attachment has expired. Please add it again.")
            if not any(item["file"] == name for item in media):
                media.append({"file": name, "kind": MEDIA_TYPES[name.rsplit(".", 1)[1]][1]})

        job = {
            "id": "%013d-%s" % (int(time.time() * 1000), secrets.token_hex(4)),
            "created": int(time.time()),
            "title": title,
            "description": description,
            "category": data.get("category") if data.get("category") in CATEGORIES else "other",
            "area": area,
            "contact_name": self.name_for(data.get("contact_name"), visitor, client),
            "contact": contact,
            "budget": budget,
            "media": media,
            "owner": who,   # "" if the browser sent no key: then nobody can remove it
        }
        try:
            with self._room_lock:
                self._make_room_for_job(media)
                self.jobs.add_job(job)
        except MediaInUse:
            raise BoardError(400, "An attachment has expired. Please add it again.")
        # Only a name they typed is remembered: one the board made up is made up again when needed,
        # and someone signed in has the name on their account.
        self._credit(job["owner"], "posts", "" if session is not None else clean_text(data.get("contact_name"), 80, "Your name"))
        return public(job, viewer=ids)

    def remove_job(self, job_id, visitor):
        """Take a job off the board, for the visitor who posted it and nobody else."""
        job = self._find(job_id, comments=False)
        self._poster_only(job, visitor,
                          "This job was posted before removal was possible, so it stays until it rolls off.", "remove it")
        with self._room_lock:
            self._drop_job(job, "removed by its poster")

    def resolve_job(self, job_id, visitor, client, resolved=True):
        """Mark a job resolved (done, or no longer needed), or open again. Only
        its poster may. Nothing else about the job changes: it stays stored,
        the page shows it in its own section, and it rolls off like any other."""
        job = self._find(job_id, comments=False)
        viewer = self._poster_only(job, visitor,
                                   "This job was posted before its poster could be recognised, so it cannot be marked resolved.",
                                   "mark it resolved" if resolved else "reopen it")
        if bool(job.get("resolved")) == bool(resolved):
            return public(job, viewer=viewer)   # already so: nothing to write
        if not self.throttle.allow("resolve:" + client, self.settings.resolves_per_hour, 3600):
            raise BoardError(429, "Too many changes from this device. Please try again later.")
        changed = self.jobs.set_resolved(job_id, int(time.time()) if resolved else 0)
        if changed is None:
            raise BoardError(404, "That job is no longer on the board.")
        return public(changed, viewer=viewer)

    def _poster_only(self, job, visitor, no_owner, to_do):
        """Refuse unless `visitor` is the one who posted `job`. Returns every id that is them."""
        ids = self._person(visitor)[1]
        if not job.get("owner"):
            raise BoardError(403, no_owner)
        if job["owner"] not in ids:
            if self.sign_in_offered():
                raise BoardError(403, "Only the person who posted this job can %s: signed in, or from the browser "
                                      "they posted it with." % to_do)
            raise BoardError(403, "Only the person who posted this job, from the browser they posted it with, can %s." % to_do)
        return ids

    # ---- engagement --------------------------------------------------------

    def react(self, job_id, kind, client, visitor=""):
        """Count a click, like or dislike. Returns (job, whether it counted).

        One like or dislike per visitor per job per day, one click per hour.
        Likes and dislikes are separate counters: neither cancels the other.
        Each stops at the cap, after which it is no longer changed or written.
        """
        if kind not in REACTIONS:
            raise BoardError(404, "Not found.")
        field, slot, window, capped = REACTIONS[kind]
        job = self._find(job_id, comments=False)
        if slot == "vote":
            self._needs_sign_in(visitor, "like or dislike a job")   # opening a job is reading, and stays free
        if not self.throttle.allow("react:" + client, self.settings.reactions_per_hour, 3600):
            raise BoardError(429, "That's a lot of clicking. Please try again later.")
        who, ids = self._person(visitor)
        hide = self._numbers_hidden_from(visitor)
        if not self.throttle.allow("%s:%s:%s" % (slot, client, job_id), 1, window):
            return self._shown(job, ids, hide), False
        limit = self.settings.counter_cap + 1 if capped else None
        if field in ("likes", "dislikes"):
            self._credit(who, field)   # the vote counts for the voter too, even once the job's counter is full
        return self._shown(self.jobs.bump(job_id, field, 1, limit) or job, ids, hide), True

    def comment(self, job_id, data, client, visitor=""):
        """Add a comment. Returns (job with comments, the new comment)."""
        self._find(job_id, comments=False)
        self._needs_sign_in(visitor, "comment")
        if not self.throttle.allow("comment:" + client, self.settings.comments_per_hour, 3600):
            raise BoardError(429, "Too many comments from this device. Please try again later.")
        text = clean_words(data.get("text"), self.settings.max_comment_chars, "The comment", True)
        if not text:
            raise BoardError(400, "Please write something first.")
        comment = {
            "id": secrets.token_hex(6),
            "created": int(time.time()),
            "name": self.name_for(data.get("name"), visitor, client),
            "text": text,
        }
        job = self.jobs.add_comment(job_id, comment, self.settings.max_comments_per_job)
        if job is None:
            raise BoardError(404, "That job is no longer on the board.")
        who, ids = self._person(visitor)
        signed_in = self._session(visitor_id(visitor)) is not None
        self._credit(who, "comments", "" if signed_in else clean_text(data.get("name"), 80, "Your name"))
        return public(job, with_comments=True, viewer=ids), comment

    # ---- attachments ---------------------------------------------------------

    def begin_upload(self, head, length, client, visitor=""):
        """Decide whether an upload may proceed, from its size and first bytes.

        Returns the file extension to store it under. Called before the body
        is read, so a refusal costs nothing. An attachment is part of posting
        a job, so a board that asks for a sign-in to post asks for it here
        too: otherwise anyone could have files served from the board unasked.
        """
        self._needs_sign_in(visitor, "post a job")
        settings = self.settings
        if not self.throttle.allow("upload:" + client, settings.uploads_per_hour, 3600):
            raise BoardError(429, "Too many uploads from this device. Please try again later.")
        if length <= 0:
            raise BoardError(400, "That file is empty.")
        extension = sniff(head)
        if extension is None:
            raise BoardError(
                415, "Only photos (JPEG, PNG, GIF, WebP) and audio (MP3, M4A, WAV, OGG, WebM, AAC, FLAC) can be attached.")
        kind = MEDIA_TYPES[extension][1]
        if kind == "image" and length > settings.max_image_bytes:
            raise BoardError(413, "Photos can be up to %d MB each." % (settings.max_image_bytes // MB))
        if kind == "audio" and length > settings.max_audio_bytes:
            raise BoardError(413, "Audio can be up to %d MB per clip." % (settings.max_audio_bytes // MB))
        with self._room_lock:
            if not self._make_room_for_upload(length):
                raise BoardError(507, "The board has no space for that attachment.")
        return extension

    def save_upload(self, extension, chunks, length):
        """Store an upload approved by begin_upload, from an iterable of byte chunks."""
        name = self.media.save(extension, chunks)
        self.sweep_orphans()
        return {"file": name, "kind": MEDIA_TYPES[extension][1], "url": "/media/" + name, "size": length}

    def open_media(self, name):
        """Return (reader, content type) for an attachment, or None.

        The reader has .size, .read(offset, length) and .close(); the caller
        must close it.
        """
        if not MEDIA_NAME_RE.match(name):
            return None
        reader = self.media.reader(name)
        if reader is None:
            return None
        return reader, MEDIA_TYPES[name.rsplit(".", 1)[1]][0]

    # ---- the storage budget: oldest jobs roll off to make room -----------------

    def _drop_job(self, job, why):
        """Delete a job and its attachments: on rollover, or for its poster.
        `job` is the job as the board last read it: a post never changes, so
        its attachments are known without storage having to hand it back."""
        removed = self.jobs.drop_job(job["id"])
        names = _media_names(job)
        if names:
            self.media.delete_many(names)
        if removed:
            sys.stderr.write("rolled off job %s (%s)\n" % (job["id"], why))

    def _make_room_for_job(self, media):
        """Roll the oldest jobs off until one more job, carrying `media`, fits.

        Keeps the board under max_jobs jobs and its attachments under
        max_data_bytes. Call with _room_lock held.

        Storage is asked only what the answer needs: how big the new
        attachments are, how much is attached in all, and the weight of a
        job only when that job may have to go. With a database that is a
        few numbers, not a list of every attachment on the board.
        """
        settings = self.settings

        def weight(names):
            sizes = self.media.sizes(names) if names else {}
            return sum(sizes.get(name, 0) for name in names)

        jobs = self.jobs.list_jobs()  # newest first, so the oldest is at the end
        used = self.media.attached_bytes(self.jobs.attached_media())
        needed = weight([item["file"] for item in media])
        tight = used + needed > settings.max_data_bytes   # if not, what a job weighs does not matter

        while jobs and len(jobs) >= settings.max_jobs:
            oldest = jobs.pop()
            if tight:
                used -= weight(_media_names(oldest))
            self._drop_job(oldest, "job limit of %d reached" % settings.max_jobs)

        for job in reversed(jobs):
            if used + needed <= settings.max_data_bytes:
                break
            freed = weight(_media_names(job))
            if freed:
                used -= freed
                self._drop_job(job, "attachment storage of %d MB is full" % (settings.max_data_bytes // MB))

    def _make_room_for_upload(self, size):
        """Keep not-yet-posted uploads within their own budget, oldest out first.

        Never touches posted jobs. Returns False if `size` can never fit.
        Call with _room_lock held.
        """
        budget = self.settings.max_pending_bytes
        if size > budget:
            return False
        pending = sorted(self.media.unattached(self.jobs.attached_media()), key=lambda e: e[2])
        pending_bytes = sum(e[1] for e in pending)
        while pending and pending_bytes + size > budget:
            name, nbytes, _ = pending.pop(0)
            self.media.delete(name)
            pending_bytes -= nbytes
        return True

    def sweep_orphans(self, force=False):
        """Delete attachments that were uploaded but never attached to a job."""
        with self._sweep_lock:
            if not force and time.time() - self._last_sweep < self.settings.sweep_interval_seconds:
                return
            self._last_sweep = time.time()
        self.media.sweep(self.jobs.attached_media(), self.settings.orphan_age_seconds)

    # ---- about the board itself ---------------------------------------------

    def limits(self):
        """The limits the page needs to know, so it can check before sending."""
        settings = self.settings
        return {
            "image_mb": settings.max_image_bytes // MB,
            "audio_mb": settings.max_audio_bytes // MB,
            "attachments": settings.max_media_per_job,
            "comment_chars": settings.max_comment_chars,
            "counter_cap": settings.counter_cap,
            "email_providers": list(EMAIL_PROVIDERS),
        }

    def health(self):
        report = {
            "ok": True,
            "jobs": self.jobs.count_jobs(),
            "storage": self.storage_kind,
            "max_jobs": self.settings.max_jobs,
            "max_data_mb": self.settings.max_data_bytes // MB,
        }
        if self.settings.whatsapp_number and self.cache is not None:
            report["whatsapp"] = self.whatsapp_seen()
        # On a site that was given a secret to keep accounts under: whether
        # it is in use, and how far along. Numbers only; absent otherwise.
        sealing = self.users.sealing() if self.users is not None else None
        if sealing:
            report["sealing"] = sealing
        return report

    # ---- whether the WhatsApp side is alive ---------------------------------
    #
    # Whoever sets the webhook up at Meta cannot see from there whether its
    # calls arrive here and are believed. So the board notes when each thing
    # last happened, and /api/health shows it: a time (seconds since 1970)
    # or null, and nothing about who or what. Anyone can cause the two
    # "refused" ones by calling the webhook wrongly; they say only that
    # someone did.
    #   verified        Meta asked whether this is the webhook, with the right verify token
    #   verify_refused  someone asked with the wrong verify token
    #   delivered       a delivery arrived, signed with the app's secret
    #   refused         a delivery arrived that was not signed with it
    #   message         a delivery carried a message someone wrote
    #   signed_in       a message carried a code, and signed its sender in

    def whatsapp_saw(self, event):
        """Note that this happened just now. Never a reason to fail."""
        if self.cache is None or event not in WHATSAPP_EVENTS:
            return
        try:
            self.cache.set("whatsapp:" + event, int(time.time()), ttl=WHATSAPP_EVENT_SECONDS)
        except Exception as exc:   # a note for whoever runs the site: the call it is about goes on
            sys.stderr.write("could not note a WhatsApp %s: %s\n" % (event, exc))

    def whatsapp_seen(self):
        seen = {}
        for event in WHATSAPP_EVENTS:
            try:
                at = self.cache.get("whatsapp:" + event)
            except Exception:
                at = None
            seen[event] = at if isinstance(at, int) and not isinstance(at, bool) else None
        return seen

    def about(self):
        """Running version and contributor names, as written by deploy/update.sh.

        The names come from git commit authors, so they are treated like any
        other outside text: length-limited here, shown as plain text by the page.
        """
        info = {"commit": "", "updated": 0, "repo": "", "contributors": []}
        try:
            with open(self.about_file, encoding="utf-8") as handle:
                raw = json.load(handle)
            people = []
            for item in raw.get("contributors", [])[:200]:
                name = clean_text(item.get("name"), 60, "A name")
                if name:
                    people.append({"name": name, "commits": int(item.get("commits", 0))})
            repo = str(raw.get("repo", ""))
            info = {
                "commit": re.sub(r"[^0-9a-f]", "", str(raw.get("commit", "")))[:40],
                "updated": int(raw.get("updated", 0)),
                "repo": repo if re.match(r"^https://github\.com/[\w.-]+/[\w.-]+\Z", repo) else "",
                "contributors": people,
            }
        except (OSError, ValueError, TypeError, AttributeError, OverflowError, BoardError):
            pass
        info["limits"] = self.limits()
        return info

    def close(self):
        """Write out anything still held in memory. Call once at shutdown."""
        if self.profiles is not None:
            self.profiles.close()   # first: a database backend shares the jobs' connections
        if self.users is not None:
            self.users.close()
        self.jobs.close()
