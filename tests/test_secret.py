"""A site that was given a secret of its own (HANDYMAN_SECRET): what is then
kept sealed or as a keyed hash, that nothing else changes, and what turning
it on, changing it, losing it and taking it away do. On every backend.

Sealing is done by the `cryptography` package, which is optional: the
tests that seal something are skipped where it is not installed, and what
a site with a secret does without the package is tested wherever these run.

The secrets here are made up for the tests, like every other one in them.
"""

import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

import helpers
from helpers import ANU, ANU_PHONE, ANU_WA, BEN, CAT, AccountCase, TempDirCase, a_post, message, needs_cipher, post, sign_in

from handyman_kochi import storage
from handyman_kochi.board import given_name, visitor_id
from handyman_kochi.cache import MemoryCache, SqliteCache
from handyman_kochi.storage import NO_CIPHER, SEALED_MOST, CacheThrottle, CachedUserStorage, FileUserStorage, Seals, \
    StorageError, UserStorage, key_id_of, make_throttle

KEPT_UNDER = "made-up-for-these-tests-" + "k" * 24
ANOTHER = "another-made-up-one-" + "n" * 24
WITH = {"HANDYMAN_SECRET": KEPT_UNDER}
BEN_WA, BEN_PHONE = "IN.2222", "919847054321"
ANU_OWN = ANU_PHONE[2:]            # the ten digits her posts carry
UNREADABLE = "are sealed and cannot be opened here"
TOO_SHORT = "HANDYMAN_SECRET is shorter than 32 characters"
# An account's details as a site with KEPT_UNDER sealed them, once, for the account "uuu...": what is
# stored out there has to open for as long as it may be out there.
STORED = ("g1.b44f7544.AAECAwQFBgcICQoLoaMEQeQuBzygq-n-VEd8BiegdqadnrLhvrgOt9OUGKTNVCh6x0r6RrSKdI13dGRPObHTfXbBmqjI-jg4VbP2CZ1v"
          "iQB-NwGYmyCGx8HMwpI")


def without_the_package():
    """From here to its stop(), the package that seals is not installed."""
    return mock.patch.object(storage, "seal_cipher", return_value=None)


def on_each_backend(kinds=("file", "sqlite", "minimal")):
    def make(group):
        for kind in kinds:
            name = "%s_on_%s" % (group.__name__, kind)
            globals()[name] = type(name, (group, AccountCase), {"KIND": kind, "__doc__": group.__doc__})
        return group
    return make


def mine(board, visitor):
    return sorted(job["title"] for job in board.list_jobs(visitor) if job["mine"])


def kept(board):
    """What the backend itself holds of each user, by id: as someone reading the database would find it."""
    return dict((user["id"], user) for user in board.users.backend.load()[0])


def account_of(board, visitor):
    return board.users.session(visitor_id(visitor))["user_id"]


# ---- the seal itself -------------------------------------------------------------

class TheSeal(TempDirCase):
    FIELDS = {"wa": "IN.1111", "phone": "919847012345", "name": "Anu Varghese"}
    ABOUT = "u" * 64

    @needs_cipher
    def test_it_is_the_package_s_aes_256_gcm_under_a_key_from_its_hkdf_and_nothing_of_our_own(self):
        # Opened here with the package alone, from what storage.py says of it: anything else
        # done to it on the way in would show.
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.hashes import SHA256
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        made = Seals(KEPT_UNDER).seal(self.ABOUT, self.FIELDS)
        way, key_id, body = made.split(".")
        blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        key = HKDF(algorithm=SHA256(), length=32, salt=None,
                   info=b"handyman-kochi account seal g1: AES-256-GCM key").derive(KEPT_UNDER.encode("utf-8"))
        text = AESGCM(key).decrypt(blob[:12], blob[12:], self.ABOUT.encode("utf-8"))       # a 96-bit nonce, then the cipher's own output
        self.assertEqual((way, len(text) % 32, json.loads(text.decode("utf-8"))), ("g1", 0, self.FIELDS))
        self.assertEqual(len(blob), 12 + len(text) + 16)                                    # and its 128-bit tag, nothing more
        self.assertEqual(key_id, hmac.new(KEPT_UNDER.encode("utf-8"), b"handyman-kochi/key-id/1", hashlib.sha256).digest()[:4].hex())
        self.assertEqual(storage.SEAL_INFO, b"handyman-kochi account seal g1: AES-256-GCM key")
        # The other way round: sealed with the package alone, the site opens it.
        nonce = os.urandom(12)
        ours = "g1.%s.%s" % (key_id, base64.urlsafe_b64encode(nonce + AESGCM(key).encrypt(nonce, text, self.ABOUT.encode("utf-8")))
                             .decode("ascii").rstrip("="))
        self.assertEqual(Seals(KEPT_UNDER).open(self.ABOUT, ours), (self.FIELDS, "current"))

    @needs_cipher
    def test_what_was_stored_once_still_opens(self):
        self.assertEqual(Seals(KEPT_UNDER).open(self.ABOUT, STORED), (self.FIELDS, "current"))
        self.assertEqual(Seals(ANOTHER, KEPT_UNDER).open(self.ABOUT, STORED), (self.FIELDS, "old"))

    @needs_cipher
    def test_it_opens_with_the_secret_it_was_made_with_and_no_other(self):
        seals = Seals(KEPT_UNDER)
        made = seals.seal(self.ABOUT, self.FIELDS)
        self.assertEqual(seals.open(self.ABOUT, made), (self.FIELDS, "current"))
        self.assertEqual(Seals(ANOTHER, KEPT_UNDER).open(self.ABOUT, made), (self.FIELDS, "old"))
        self.assertEqual(Seals("", KEPT_UNDER).open(self.ABOUT, made), (self.FIELDS, "old"))
        for others in (Seals(ANOTHER), Seals(), Seals(KEPT_UNDER + "x"), Seals(ANOTHER, ANOTHER + "x")):
            self.assertEqual(others.open(self.ABOUT, made), (None, None))

    @needs_cipher
    def test_what_is_inside_cannot_be_read_off_it(self):
        seals = Seals(KEPT_UNDER)
        made = seals.seal(self.ABOUT, self.FIELDS)
        body = base64.urlsafe_b64decode(made.split(".")[2] + "==")
        for private in ("919847012345", "9847012345", "IN.1111", "Anu", "Varghese"):
            self.assertNotIn(private, made)
            self.assertNotIn(private.encode("utf-8"), body)
        self.assertNotIn(KEPT_UNDER, made)
        # The same thing sealed twice is not the same text, so two accounts cannot be seen to hold
        # the same number; and the cipher is never given the same nonce twice.
        many = [seals.seal(self.ABOUT, self.FIELDS) for _ in range(200)]
        self.assertEqual(len(set(many)), 200)
        self.assertEqual(len(set(one.split(".")[2][:16] for one in many)), 200)
        # And a short name and a longer one are the same length sealed.
        self.assertEqual(len(seals.seal(self.ABOUT, dict(self.FIELDS, name="Anu"))), len(made))

    @needs_cipher
    def test_one_that_was_altered_or_moved_to_another_account_opens_nothing(self):
        seals = Seals(KEPT_UNDER)
        made = seals.seal(self.ABOUT, self.FIELDS)
        self.assertEqual(seals.open("v" * 64, made), (None, None))            # copied into another user's row
        self.assertEqual(seals.open("", made), (None, None))
        head, key_id, body = made.split(".")
        for at in range(0, len(body) - 1):
            changed = body[:at] + ("A" if body[at] != "A" else "B") + body[at + 1:]
            self.assertEqual(seals.open(self.ABOUT, ".".join((head, key_id, changed))), (None, None), at)
        for broken in ("", "g1", "g1..", made[:-1], made[:40], "g2." + made[3:], "x9." + made[3:], "g1.00000000." + body,
                       made + ".x", "g1.%s.%s" % (key_id, "!" * 40), "g1.%s.%s" % (key_id, "A" * 16), u"g1.\u0d05.AAAA", None, 5):
            self.assertEqual(seals.open(self.ABOUT, broken), (None, None), broken)

    @needs_cipher
    def test_whatever_an_account_may_hold_fits_where_it_is_kept(self):
        # The longest id, number and name the board lets through, in letters that take the most room.
        most = {"wa": u"\u0d05" * 64, "phone": "9" * 20, "name": u"\U0001F600" * 80}
        made = Seals(KEPT_UNDER).seal(self.ABOUT, most)
        self.assertLessEqual(len(made), SEALED_MOST)
        self.assertEqual(Seals(KEPT_UNDER).open(self.ABOUT, made), (most, "current"))

    def test_a_secret_has_to_be_long_and_space_around_it_is_dropped(self):
        for short in ("", "   ", "short", "x" * 31, " " + "x" * 31 + " \n"):
            seals = Seals(short)
            self.assertEqual((seals.on(), seals.wanted(), seals.no_cipher), (False, False, False), short)
            self.assertEqual(seals.keyed("job:203.0.113.9"), "job:203.0.113.9")
        self.assertEqual((Seals("").given, Seals("short").given, Seals("", "short").given), (False, True, True))
        self.assertEqual((Seals("").why_not(), Seals("short").why_not(), Seals("", "short").why_not()), ("", TOO_SHORT, ""))
        pasted = Seals(" %s\r\n" % KEPT_UNDER)
        self.assertTrue(pasted.wanted())
        self.assertEqual((pasted.key_ids(), pasted.keyed("x")), (Seals(KEPT_UNDER).key_ids(), Seals(KEPT_UNDER).keyed("x")))

    def test_one_that_is_too_short_is_said_in_the_log_by_name_only(self):
        seals = Seals.from_env({"HANDYMAN_SECRET": "much-too-short", "HANDYMAN_SECRET_OLD": "and-so-is-this"})
        self.assertFalse(seals.on())
        self.assertIn("HANDYMAN_SECRET is shorter than 32 characters and is NOT used", self.logged())
        self.assertIn("HANDYMAN_SECRET_OLD is shorter than 32 characters and is NOT used", self.logged())
        self.assertNotIn("much-too-short", self.logged())
        self.assertNotIn("and-so-is-this", self.logged())
        with without_the_package():       # nothing is asked of a package for a secret that is not used, or for none
            Seals.from_env({"HANDYMAN_SECRET": "much-too-short"}, say=False)
            Seals.from_env({})
        self.assertEqual((self.logged().count("NOT used"), self.logged().count(NO_CIPHER)), (2, 0))

    def test_a_keyed_hash_is_hmac_sha256_under_the_secret_and_needs_no_package(self):
        with without_the_package():
            seals = Seals(KEPT_UNDER)
        keyed = seals.keyed("job:203.0.113.9")
        self.assertEqual(keyed, hmac.new(KEPT_UNDER.encode("utf-8"), b"handyman-kochi/limit/1\njob:203.0.113.9",
                                         hashlib.sha256).hexdigest())
        self.assertEqual(keyed, Seals(KEPT_UNDER, ANOTHER).keyed("job:203.0.113.9"))      # with the package or without
        self.assertNotEqual(keyed, seals.keyed("job:203.0.113.10"))
        self.assertNotEqual(keyed, Seals(ANOTHER).keyed("job:203.0.113.9"))
        self.assertNotEqual(keyed, hashlib.sha256(b"job:203.0.113.9").hexdigest())     # not the hash anyone can work out
        self.assertEqual((key_id_of(STORED), seals.key_ids()), ("b44f7544", ["b44f7544"]))
        self.assertEqual((key_id_of(""), key_id_of("Anu"), key_id_of(None), key_id_of("x9.b44f7544.AAAA")), ("", "", "", ""))

    def test_with_a_secret_and_no_package_nothing_is_sealed_and_nothing_sealed_opens(self):
        with without_the_package():
            seals = Seals.from_env({"HANDYMAN_SECRET": KEPT_UNDER, "HANDYMAN_SECRET_OLD": ANOTHER})
            quiet = Seals.from_env({"HANDYMAN_SECRET": KEPT_UNDER}, say=False)
        self.assertEqual((seals.wanted(), seals.on(), seals.no_cipher, seals.why_not()), (True, False, True, NO_CIPHER))
        self.assertEqual(seals.open(self.ABOUT, STORED), (None, None))
        self.assertEqual((quiet.on(), quiet.no_cipher), (False, True))
        log = self.logged()
        self.assertEqual(log.count("the site was given a secret, but the cryptography package is not installed"), 1)
        self.assertIn("accounts are NOT sealed", log)
        self.assertIn("python3 -m pip install -r requirements.txt", log)
        for secret in (KEPT_UNDER, ANOTHER):
            self.assertNotIn(secret, log)

    def test_a_package_that_is_not_there_or_is_there_and_broken_is_no_cipher(self):
        import builtins
        real = builtins.__import__

        def broken(name, *args, **kwargs):
            if name.split(".")[0] == "cryptography":
                raise RuntimeError("built for another machine")
            return real(name, *args, **kwargs)
        gone = dict((name, None) for name in list(sys.modules) + ["cryptography"] if name.split(".")[0] == "cryptography")
        with mock.patch.dict(sys.modules, gone):                            # as where it is not installed
            self.assertIsNone(storage.seal_cipher())
        with mock.patch.object(builtins, "__import__", broken):
            self.assertIsNone(storage.seal_cipher())
            self.assertEqual(Seals(KEPT_UNDER).why_not(), NO_CIPHER)

    def test_the_package_is_asked_for_only_by_a_site_that_was_given_a_secret(self):
        asked = ("import sys, handyman_kochi.server as server, handyman_kochi.wsgi\n"
                 "board = server.build_board('memory')\n"
                 "board.health(); board.me('anu-' + 'A' * 28); board.start_sign_in('anu-' + 'A' * 28, 'c')\n"
                 "print('cryptography' in sys.modules)")
        for given, loaded in (({}, False), ({"HANDYMAN_SECRET": "much-too-short"}, False),
                              ({"HANDYMAN_SECRET": KEPT_UNDER}, storage.seal_cipher() is not None),
                              ({"HANDYMAN_SECRET_OLD": KEPT_UNDER}, storage.seal_cipher() is not None)):
            done = subprocess.run([sys.executable, "-B", "-c", asked], cwd=helpers.ROOT, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=120,
                                  env=helpers.clean_environment(HANDYMAN_DATA=self.path("data"), HANDYMAN_WHATSAPP_NUMBER="910000000001",
                                                                **given))
            self.assertEqual((done.returncode, done.stdout.decode("utf-8").strip()), (0, str(loaded)), done.stderr.decode("utf-8"))


# ---- without a secret: the site as it was -----------------------------------------

@on_each_backend()
class WithoutASecret(object):
    """Nothing is set: nothing is different."""

    def test_accounts_are_kept_as_they_always_were_and_health_says_nothing_of_it(self):
        board = self.board()
        sign_in(board, ANU)
        stored = kept(board)[account_of(board, ANU)]
        self.assertEqual((stored["wa"], stored["phone"], stored["name"]), (ANU_WA, ANU_PHONE, "Anu Varghese"))
        self.assertNotIn("sealed", stored)
        self.assertNotIn("sealing", board.health())
        self.assertEqual(sorted(board.health()), ["jobs", "max_data_mb", "max_jobs", "ok", "storage", "whatsapp"])
        self.assertEqual((board.users.waiting, board.users.shut), (set(), {}))

    def test_limits_are_counted_against_what_they_always_were(self):
        cache = MemoryCache()
        board = self.board(cache=cache)
        post(board, client="203.0.113.9")
        board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", "hello")
        self.assertIn("throttle:job:203.0.113.9", cache.entries)
        self.assertIn("throttle:wa:" + ANU_WA, cache.entries)

    def test_a_secret_too_short_to_use_changes_nothing_but_what_health_says(self):
        board = self.board(env={"HANDYMAN_SECRET": "much-too-short"})
        sign_in(board, ANU)
        self.assertEqual(kept(board)[account_of(board, ANU)]["phone"], ANU_PHONE)
        self.assertEqual(board.health()["sealing"], {"on": False, "waiting": 0, "unreadable": 0, "off_because": TOO_SHORT})
        self.assertIn("HANDYMAN_SECRET is shorter than 32 characters and is NOT used", self.logged())


# ---- with one: accounts ----------------------------------------------------------------

@on_each_backend()
@needs_cipher
class AccountsUnderASecret(object):
    """With HANDYMAN_SECRET set, what is stored of an account cannot be read
    without it, and the board is the board it was."""

    def test_what_is_stored_says_nothing_of_who_they_are(self):
        board = self.board(env=WITH)
        sign_in(board, ANU)
        sign_in(board, BEN, BEN_WA, BEN_PHONE, u"\u0d2c\u0d46\u0d7b")
        stored = kept(board)
        self.assertEqual(len(stored), 2)
        for user in stored.values():
            self.assertEqual((user["wa"], user["phone"], user["name"]), ("", "", ""))
            self.assertEqual(key_id_of(user["sealed"]), Seals(KEPT_UNDER).key_ids()[0])
        everything = json.dumps(board.users.backend.load())
        for private in (ANU_PHONE, ANU_OWN, ANU_WA, "Anu", "Varghese", BEN_PHONE, BEN_WA, u"\u0d2c\u0d46\u0d7b", KEPT_UNDER):
            self.assertNotIn(private, everything)
        if self.KIND != "minimal":      # nor in the files themselves, whatever they are
            on_disk = b""
            for folder, _, names in os.walk(self.data_dir):
                for name in names:
                    with open(os.path.join(folder, name), "rb") as handle:
                        on_disk += handle.read()
            self.assertIn(account_of(board, ANU).encode("ascii"), on_disk)       # the accounts are in there
            for private in (ANU_PHONE, ANU_OWN, ANU_WA, "Varghese", BEN_PHONE, BEN_WA, KEPT_UNDER):
                self.assertNotIn(private.encode("utf-8"), on_disk)

    def test_the_board_is_the_board_it_was(self):
        board = self.board(env=WITH)
        before = post(board, "Before signing in", visitor=ANU, contact="9895011111")
        self.assertIn("You are signed in", sign_in(board, ANU))
        self.assertEqual(board.me(ANU), {"sign_in": True, "signed_in": True, "name": "Anu Varghese", "contact": ANU_OWN,
                                         "phone": u"\u2022\u2022\u2022\u2022\u2022\u2022 2345"})
        job = post(board, "Signed in", visitor=ANU, contact="9895011111")
        self.assertEqual((job["contact"], job["contact_name"]), (ANU_OWN, "Anu Varghese"))      # the account's own, read back
        sign_in(board, BEN)                                           # the same person on another browser: recognised
        self.assertEqual((board.users.count(), mine(board, BEN)), (1, ["Before signing in", "Signed in"]))
        sign_in(board, CAT, BEN_WA, BEN_PHONE, "Ben")                 # and someone else is someone else
        self.assertEqual((board.users.count(), mine(board, CAT)), (2, []))
        self.assertEqual(board.rename(ANU, {"name": "Anu the plumber"}, "c")["name"], "Anu the plumber")
        self.assertEqual(board.me(BEN)["name"], "Anu the plumber")
        self.assertEqual(board.list_people(BEN)["you"]["posts"], 2)
        board.remove_job(before["id"], BEN)
        self.assertEqual(board.health()["sealing"], {"on": True, "waiting": 0, "unreadable": 0})
        for user in kept(board).values():
            self.assertEqual((user["name"], user["phone"]), ("", ""))

    def test_whatsapp_still_knows_who_is_writing(self):
        board = self.board(env=WITH)
        sign_in(board, ANU)
        sign_in(board, BEN)
        sign_in(board, CAT, wa="")                                    # by the number alone
        self.assertEqual(board.users.count(), 1)
        self.assertEqual(board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", "SIGN OUT"),
                         "You are signed out of Handyman Kochi on every browser.")
        self.assertEqual([board.me(v)["signed_in"] for v in (ANU, BEN, CAT)], [False, False, False])
        sign_in(board, ANU)
        post(board, "Tap", visitor=ANU)
        self.assertIn("account is erased", board.whatsapp_message("", ANU_PHONE, "Anu", "DELETE MY ACCOUNT"))
        self.assertEqual((board.users.count(), kept(board), board.list_jobs()), (0, {}, []))

    def test_it_is_all_there_when_the_site_starts_again(self):
        board = self.board(env=WITH)
        sign_in(board, ANU)
        post(board, "Tap", visitor=ANU)
        board.rename(ANU, {"name": u"\u0d05\u0d28\u0d41 <b>"}, "c")
        again = self.restarted(board, env=WITH)
        self.assertEqual(again.me(ANU), {"sign_in": True, "signed_in": True, "name": u"\u0d05\u0d28\u0d41 <b>",
                                         "contact": ANU_OWN, "phone": u"\u2022\u2022\u2022\u2022\u2022\u2022 2345"})
        self.assertEqual(mine(again, ANU), ["Tap"])
        sign_in(again, BEN)
        self.assertEqual((again.users.count(), mine(again, BEN)), (1, ["Tap"]))

    def test_someone_with_nothing_to_seal_is_kept_as_they_are(self):
        board = self.board(env=WITH)
        backend = board.users.backend
        backend.save([{"id": "e" * 64, "wa": "", "phone": "", "name": "", "created": 1, "last_seen": 1}],
                     [{"browser": visitor_id(CAT), "user_id": "e" * 64, "active": 1, "created": 1}])
        again = self.restarted(board, env=WITH)
        self.assertEqual(again.me(CAT)["name"], given_name("e" * 64))
        self.assertNotIn("sealed", kept(again)["e" * 64])
        self.assertEqual(again.health()["sealing"], {"on": True, "waiting": 0, "unreadable": 0})


# ---- with a secret and without the package that seals -------------------------------

@on_each_backend()
class ASecretWithoutThePackage(object):
    """A machine of one's own has only what someone installed there. Given
    HANDYMAN_SECRET and not the `cryptography` package, the site seals
    nothing, says so, and harms nothing."""

    REPORT = {"on": False, "waiting": 1, "unreadable": 0, "off_because": NO_CIPHER}

    def test_accounts_are_kept_as_they_always_were_and_the_site_says_why(self):
        with without_the_package():
            cache = MemoryCache()
            board = self.board(cache=cache, env=WITH)
            before = post(board, "Before signing in", visitor=ANU, client="203.0.113.9")
            self.assertIn("You are signed in", sign_in(board, ANU))
            self.assertEqual(board.me(ANU), {"sign_in": True, "signed_in": True, "name": "Anu Varghese", "contact": ANU_OWN,
                                             "phone": u"\u2022\u2022\u2022\u2022\u2022\u2022 2345"})
            self.assertEqual(post(board, "Signed in", visitor=ANU, contact="9895011111")["contact"], ANU_OWN)
            sign_in(board, BEN)
            self.assertEqual((board.users.count(), mine(board, BEN)), (1, ["Before signing in", "Signed in"]))
            self.assertEqual(board.rename(BEN, {"name": "Anu the plumber"}, "c")["name"], "Anu the plumber")
            board.remove_job(before["id"], BEN)
            stored = kept(board)[account_of(board, ANU)]
            self.assertEqual((stored["wa"], stored["phone"], stored["name"]), (ANU_WA, ANU_PHONE, "Anu the plumber"))
            self.assertNotIn("sealed", stored)
            self.assertEqual(board.health()["sealing"], self.REPORT)
            board.users._load()                                       # however often they are read: nothing to bring anywhere
            self.assertEqual((board.health()["sealing"], kept(board)[account_of(board, ANU)]), (self.REPORT, stored))
            again = self.restarted(board, env=WITH)
            self.assertEqual((again.me(ANU)["name"], again.me(ANU)["contact"], mine(again, ANU)), ("Anu the plumber", ANU_OWN, ["Signed in"]))
        self.assertEqual(self.logged().count("the site was given a secret, but " + NO_CIPHER), 2)     # once each time it starts
        self.assertNotIn(KEPT_UNDER, self.logged())
        # Limits need no package: they are counted against keyed hashes all the same.
        self.assertEqual([key for key in cache.entries if "203.0.113.9" in key or ANU_WA in key or ANU_PHONE in key], [])
        self.assertTrue([key for key in cache.entries if key.startswith("throttle:")])

    @needs_cipher
    def test_when_the_package_arrives_they_are_sealed_and_when_it_goes_they_are_as_with_a_wrong_secret(self):
        with without_the_package():
            plain = self.board(env=WITH)
            post(plain, "Before signing in", visitor=ANU)
            sign_in(plain, ANU)
            post(plain, "Signed in", visitor=ANU)
        # Installed, and the site started again: nothing else is done.
        board = self.restarted(plain, env=WITH)
        self.assertEqual(board.health()["sealing"], {"on": True, "waiting": 0, "unreadable": 0})
        sealed_as = kept(board)
        self.assertEqual([(user["phone"], user["sealed"][:3]) for user in sealed_as.values()], [("", "g1.")])
        anu = account_of(board, ANU)
        # Gone again (another machine, a new Python): what is sealed cannot be opened, and is left alone.
        with without_the_package():
            lacking = self.restarted(board, env=WITH)
            self.assertEqual(lacking.me(ANU), {"sign_in": False, "signed_in": True, "name": given_name(anu), "contact": "", "phone": ""})
            self.assertEqual(mine(lacking, ANU), ["Before signing in", "Signed in"])
            typed = post(lacking, "Typed", visitor=ANU, contact="9895011111")
            self.assertEqual((typed["contact"], typed["mine"]), ("9895011111", True))
            lacking.remove_job(typed["id"], ANU)
            self.refused(404, lacking.start_sign_in, BEN, "c")
            self.assertIsNone(lacking.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", "SIGN OUT"))
            with self.assertRaises(StorageError):
                lacking.rename(ANU, {"name": "Someone"}, "c")
            with self.assertRaises(StorageError):
                lacking.users.sign_in(BEN_WA, BEN_PHONE, "Ben", visitor_id(BEN), 5)
            self.assertEqual(lacking.health()["sealing"], {"on": False, "waiting": 0, "unreadable": 1, "off_because": NO_CIPHER})
            self.assertIn("1 account(s) %s: %s" % (UNREADABLE, NO_CIPHER), self.logged())
            lacking.users._load()
            self.assertEqual(kept(lacking), sealed_as)                # not a letter of it changed
        back = self.restarted(lacking, env=WITH)
        self.assertEqual((back.me(ANU)["name"], back.me(ANU)["contact"], mine(back, ANU)),
                         ("Anu Varghese", ANU_OWN, ["Before signing in", "Signed in"]))
        self.assertEqual((back.health()["sealing"], kept(back)), ({"on": True, "waiting": 0, "unreadable": 0}, sealed_as))


# ---- turning it on: no day on which everything changes ------------------------------

@on_each_backend()
@needs_cipher
class TurningItOn(object):
    """The site has accounts, sessions, jobs and activity from before it was
    given a secret. Nobody runs anything: it starts with the secret set."""

    def before(self):
        board = self.board()
        post(board, "Anu before signing in", visitor=ANU)
        sign_in(board, ANU)
        post(board, "Anu signed in", visitor=ANU)
        sign_in(board, BEN)                                           # her phone
        board.sign_out(BEN)
        sign_in(board, CAT, BEN_WA, BEN_PHONE, "Ben")
        job = post(board, "Ben's gate", visitor=CAT)
        board.comment(job["id"], {"text": "I can do it"}, "c", ANU)
        board.rename(CAT, {"name": "Ben the painter"}, "c")
        return board

    def test_everyone_is_who_they_were_and_owns_what_they_owned(self):
        before = self.before()
        plain = kept(before)
        self.assertEqual(sorted(user["phone"] for user in plain.values()), [ANU_PHONE, BEN_PHONE])
        board = self.restarted(before, env=WITH)
        self.assertEqual([board.me(v)["signed_in"] for v in (ANU, BEN, CAT)], [True, False, True])
        self.assertEqual((board.me(ANU)["name"], board.me(ANU)["contact"], board.me(CAT)["name"]),
                         ("Anu Varghese", ANU_OWN, "Ben the painter"))
        self.assertEqual(mine(board, ANU), ["Anu before signing in", "Anu signed in"])
        self.assertEqual(mine(board, CAT), ["Ben's gate"])
        you = board.list_people(ANU)["you"]
        self.assertEqual((you["posts"], you["comments"], you["name"]), (2, 1, "Anu Varghese"))      # and what they did
        own = [job for job in board.list_jobs(ANU) if job["title"] == "Anu signed in"][0]
        self.assertTrue(board.resolve_job(own["id"], ANU, "c")["resolved"])
        sign_in(board, BEN)                                           # signing in again finds the same account
        self.assertEqual((board.users.count(), mine(board, BEN)), (2, ["Anu before signing in", "Anu signed in"]))
        # What was stored plain is sealed now: the site did that itself, as it started.
        stored = kept(board)
        self.assertEqual(sorted(stored), sorted(plain))               # the same accounts, under the same ids
        for user in stored.values():
            self.assertEqual((user["wa"], user["phone"], user["name"], user["sealed"][:3]), ("", "", "", "g1."))
        self.assertEqual(board.health()["sealing"], {"on": True, "waiting": 0, "unreadable": 0})
        for user_id, user in plain.items():                           # made when they were made
            self.assertEqual(stored[user_id]["created"], user["created"])

    def test_a_few_at_each_reading_and_everyone_readable_all_the_while(self):
        before = self.board()
        people = [("%s-%s" % (name, "x" * 28), "IN.%d" % number, "9198470%05d" % number, name)
                  for number, name in enumerate(("Anu", "Ben", "Cat", "Dee", "Eve"))]
        for visitor, wa, phone, name in people:
            sign_in(before, visitor, wa, phone, name)
        with mock.patch.object(CachedUserStorage, "SEAL_AT_ONCE", 2):
            board = self.restarted(before, env=WITH)
            for waiting in (3, 1, 0, 0):
                self.assertEqual(board.health()["sealing"], {"on": True, "waiting": waiting, "unreadable": 0})
                self.assertEqual(len([user for user in kept(board).values() if user.get("sealed")]), 5 - waiting)
                self.assertEqual([board.me(visitor)["name"] for visitor, _, _, _ in people], ["Anu", "Ben", "Cat", "Dee", "Eve"])
                board.users._load()                                   # as every copy does each minute, and when it starts
        self.assertTrue(board.sign_in_offered())

    def test_whoever_is_saved_meanwhile_is_sealed_then(self):
        before = self.board()
        sign_in(before, ANU)
        sign_in(before, CAT, BEN_WA, BEN_PHONE, "Ben")
        with mock.patch.object(CachedUserStorage, "SEAL_AT_ONCE", 0):
            board = self.restarted(before, env=WITH)
            self.assertEqual(board.health()["sealing"]["waiting"], 2)
            board.rename(ANU, {"name": "Anu the plumber"}, "c")       # saved: sealed
            sign_in(board, BEN, BEN_WA, BEN_PHONE, "Ben")             # signed in again: sealed
            board.users._load()
            self.assertEqual(board.health()["sealing"]["waiting"], 0)
        self.assertEqual([user["phone"] for user in kept(board).values()], ["", ""])
        self.assertEqual((board.me(ANU)["name"], board.me(BEN)["name"]), ("Anu the plumber", "Ben"))

    def test_a_user_someone_changed_meanwhile_is_left_alone(self):
        board = self.before()
        backend, seals = board.users.backend, Seals(KEPT_UNDER)
        read = kept(board)
        anu = account_of(board, ANU)

        def sealed(user):
            private = dict((field, user[field]) for field in ("wa", "phone", "name"))
            return dict(user, wa="", phone="", name="", sealed=seals.seal(user["id"], private))
        board.rename(ANU, {"name": "Anu the plumber"}, "c")           # another copy of the site, in between
        self.assertEqual(backend.replace_users([(user, sealed(user)) for user in read.values()]), 1)
        now = kept(board)
        self.assertEqual((now[anu]["name"], now[anu]["phone"]), ("Anu the plumber", ANU_PHONE))      # hers was not written over
        self.assertNotIn("sealed", now[anu])
        self.assertEqual([user["phone"] for user_id, user in now.items() if user_id != anu], [""])
        # Asked again with what is there now, it goes through; and a user who is gone is not brought back.
        self.assertEqual(backend.replace_users([(now[anu], sealed(now[anu]))]), 1)
        self.assertEqual(backend.replace_users([(now[anu], sealed(now[anu]))]), 0)
        board.erase_me(ANU, "c")
        self.assertEqual(backend.replace_users([(sealed(now[anu]), now[anu])]), 0)
        self.assertEqual(backend.replace_users([]), 0)
        self.assertNotIn(anu, kept(board))


# ---- a copy that has the secret beside one that has not -------------------------------

@on_each_backend(("file", "sqlite"))
@needs_cipher
class CopiesOfTheSite(object):
    """Several copies of the site run at once and share the storage and the
    cache. For a moment at each deployment, and for as long as a setting is
    wrong, they do not all hold the same secret."""

    def copies(self, *envs):
        looking = mock.patch.object(CachedUserStorage, "CHECK_SECONDS", 0)   # each looks for the others' changes every time
        looking.start()
        self.addCleanup(looking.stop)
        shared = SqliteCache(self.path("cache.sqlite3"))
        self.addCleanup(shared.close)
        return [self.board(cache=shared, env=env) for env in envs]

    def test_with_the_same_secret_they_agree(self):
        one, two = self.copies(WITH, WITH)
        code = one.start_sign_in(ANU, "c")["code"]                    # asked of one copy,
        self.assertIn("signed in", two.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", message(code)))   # delivered to the other
        self.assertEqual((one.me(ANU)["name"], two.me(ANU)["name"], one.me(ANU)["contact"]), ("Anu", "Anu", ANU_OWN))
        sign_in(one, BEN)
        sign_in(two, CAT)
        self.assertEqual((one.users.count(), two.users.count()), (1, 1))
        two.rename(CAT, {"name": "Anu the plumber"}, "c")
        self.assertEqual(one.me(ANU)["name"], "Anu the plumber")

    def test_one_without_the_secret_harms_nothing(self):
        has, lacks = self.copies(WITH, {})
        sign_in(has, ANU)
        # Through the copy without it she is still signed in, under the name the board gives, and nobody new gets in.
        self.assertEqual(lacks.me(ANU), {"sign_in": False, "signed_in": True, "name": given_name(account_of(has, ANU)),
                                         "contact": "", "phone": ""})
        self.assertEqual(self.refused(404, lacks.start_sign_in, BEN, "c"), "Signing in is not set up on this board.")
        code = has.start_sign_in(BEN, "c")["code"]
        self.assertIsNone(lacks.whatsapp_message(BEN_WA, BEN_PHONE, "Ben", message(code)))      # not signed in as a second account
        self.assertIsNone(lacks.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", "SIGN OUT"))
        with self.assertRaises(StorageError):
            lacks.rename(ANU, {"name": "Someone"}, "c")
        with self.assertRaises(StorageError):
            lacks.users.sign_in(BEN_WA, BEN_PHONE, "Ben", visitor_id(BEN), 5)
        self.assertEqual(lacks.health()["sealing"], {"on": False, "waiting": 0, "unreadable": 1})
        self.assertIn(UNREADABLE, self.logged())
        self.assertNotIn(KEPT_UNDER, self.logged())
        # Signing out is hers to do wherever she is, and touches nothing that is sealed.
        self.assertEqual(lacks.sign_out(ANU)["signed_in"], False)
        self.assertEqual(has.me(ANU)["signed_in"], False)
        # The copy with the secret never noticed: it is all there.
        self.assertIn("signed in", has.whatsapp_message(BEN_WA, BEN_PHONE, "Ben", message(code)))
        sign_in(has, ANU)
        self.assertEqual((has.users.count(), has.me(ANU)["name"], has.me(ANU)["contact"], has.me(BEN)["name"]),
                         (2, "Anu Varghese", ANU_OWN, "Ben"))
        self.assertEqual(has.health()["sealing"], {"on": True, "waiting": 0, "unreadable": 0})


# ---- changing it, losing it, taking it away ---------------------------------------------

@on_each_backend()
@needs_cipher
class ChangingTheSecret(object):
    """A new HANDYMAN_SECRET, with the one before it in HANDYMAN_SECRET_OLD
    until everything is kept under the new one."""

    def under(self, kept_under):
        board = self.board(env={"HANDYMAN_SECRET": kept_under})
        post(board, "Before signing in", visitor=ANU)
        sign_in(board, ANU)
        post(board, "Signed in", visitor=ANU)
        sign_in(board, CAT, BEN_WA, BEN_PHONE, "Ben")
        return board

    def test_with_the_old_one_at_hand_nobody_notices(self):
        board = self.restarted(self.under(KEPT_UNDER), env={"HANDYMAN_SECRET": ANOTHER, "HANDYMAN_SECRET_OLD": KEPT_UNDER})
        self.assertEqual((board.me(ANU)["name"], board.me(ANU)["contact"], board.me(CAT)["name"]), ("Anu Varghese", ANU_OWN, "Ben"))
        self.assertEqual(mine(board, ANU), ["Before signing in", "Signed in"])
        sign_in(board, BEN)
        self.assertEqual(board.users.count(), 2)
        # Everything is kept under the new one by now, so the old one can go.
        self.assertEqual(board.health()["sealing"], {"on": True, "waiting": 0, "unreadable": 0})
        self.assertEqual(set(key_id_of(user["sealed"]) for user in kept(board).values()), set(Seals(ANOTHER).key_ids()))
        board = self.restarted(board, env={"HANDYMAN_SECRET": ANOTHER})
        self.assertEqual((board.me(ANU)["name"], board.me(BEN)["name"], mine(board, BEN)),
                         ("Anu Varghese", "Anu Varghese", ["Before signing in", "Signed in"]))

    def test_the_old_one_is_needed_only_until_everyone_is_kept_under_the_new(self):
        before = self.under(KEPT_UNDER)
        with mock.patch.object(CachedUserStorage, "SEAL_AT_ONCE", 1):
            board = self.restarted(before, env={"HANDYMAN_SECRET": ANOTHER, "HANDYMAN_SECRET_OLD": KEPT_UNDER})
            self.assertEqual(board.health()["sealing"], {"on": True, "waiting": 1, "unreadable": 0})      # not yet: health says so
            board.users._load()
            self.assertEqual(board.health()["sealing"], {"on": True, "waiting": 0, "unreadable": 0})

    def test_lost_or_changed_without_the_old_one_nobody_is_locked_out_of_their_posts(self):
        before = self.under(KEPT_UNDER)
        anu = account_of(before, ANU)
        sealed_as = kept(before)
        for env in ({}, {"HANDYMAN_SECRET": ANOTHER}, {"HANDYMAN_SECRET_OLD": ANOTHER}, {"HANDYMAN_SECRET": "much-too-short"}):
            board = self.restarted(before, env=env)
            # Still signed in where they were, and what they posted is still theirs to manage.
            told = board.me(ANU)
            self.assertEqual(told, {"sign_in": False, "signed_in": True, "name": given_name(anu), "contact": "", "phone": ""}, env)
            self.assertEqual(mine(board, ANU), ["Before signing in", "Signed in"])
            job = [job for job in board.list_jobs(ANU) if job["title"] == "Signed in"][0]
            self.assertTrue(board.resolve_job(job["id"], ANU, "c")["resolved"])
            self.assertEqual(board.resolve_job(job["id"], ANU, "c", resolved=False)["resolved"], 0)
            # They post under a number they type, as an account without one does, and it is theirs like the rest.
            typed = post(board, "Typed", visitor=ANU, contact="9895011111")
            self.assertEqual((typed["contact"], typed["contact_name"], typed["mine"]), ("9895011111", given_name(anu), True))
            board.remove_job(typed["id"], ANU)
            # Nobody new is signed in: they could not be told from someone who has an account already.
            self.assertFalse(board.sign_in_offered())
            self.refused(404, board.start_sign_in, BEN, "c")
            self.assertIsNone(board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", "SIGN OUT"))
            self.assertIsNone(board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", "DELETE MY ACCOUNT"))
            with self.assertRaises(StorageError):
                board.rename(ANU, {"name": "Someone"}, "c")
            says = {"on": env.get("HANDYMAN_SECRET") == ANOTHER, "waiting": 0, "unreadable": 2}
            if env.get("HANDYMAN_SECRET") == "much-too-short":
                says["off_because"] = TOO_SHORT
            self.assertEqual(board.health()["sealing"], says)
            self.assertIn("2 account(s) " + UNREADABLE, self.logged())
            self.assertIn("HANDYMAN_SECRET or HANDYMAN_SECRET_OLD has to be the secret they were sealed with", self.logged())
            for secret in (KEPT_UNDER, ANOTHER):
                self.assertNotIn(secret, self.logged())
            self.assertEqual(kept(board), sealed_as, env)             # and nothing of theirs was written over
            before = board
        # With the secret back, so is everything else.
        board = self.restarted(before, env=WITH)
        self.assertEqual((board.me(ANU)["name"], board.me(ANU)["contact"], board.me(CAT)["name"]), ("Anu Varghese", ANU_OWN, "Ben"))
        self.assertEqual(mine(board, ANU), ["Before signing in", "Signed in"])
        sign_in(board, BEN)
        self.assertEqual((board.users.count(), mine(board, BEN)), (2, ["Before signing in", "Signed in"]))
        self.assertEqual(board.health()["sealing"], {"on": True, "waiting": 0, "unreadable": 0})

    def test_they_can_still_erase_themselves_while_it_is_lost(self):
        board = self.restarted(self.under(KEPT_UNDER))
        self.assertEqual(board.erase_me(ANU, "c"), {"erased": True, "account": True, "jobs": 2})
        self.assertEqual((board.me(ANU)["signed_in"], board.list_jobs(), len(kept(board))), (False, [], 1))
        self.assertEqual(board.health()["sealing"]["unreadable"], 1)

    def test_lost_for_good_the_seals_are_emptied_by_hand_and_the_posts_stay_theirs(self):
        lost = self.restarted(self.under(KEPT_UNDER))
        # What the README tells whoever runs the site to do then: empty the seals that cannot be opened.
        backend = lost.users.backend
        backend.save([dict((key, value) for key, value in user.items() if key != "sealed") for user in kept(lost).values()], [])
        board = self.restarted(lost, env={"HANDYMAN_SECRET": ANOTHER})
        self.assertTrue(board.sign_in_offered())
        self.assertEqual(board.health()["sealing"], {"on": True, "waiting": 0, "unreadable": 0})
        # Their browsers are still signed in and still own their posts; the name and number are gone.
        self.assertEqual(board.me(ANU), {"sign_in": True, "signed_in": True, "name": given_name(account_of(board, ANU)),
                                         "contact": "", "phone": ""})
        self.assertEqual(mine(board, ANU), ["Before signing in", "Signed in"])
        self.assertEqual(board.rename(ANU, {"name": "Anu again"}, "c")["name"], "Anu again")
        # Signing in from somewhere else cannot find that account any more: it is a new one.
        sign_in(board, BEN)
        self.assertEqual((board.users.count(), mine(board, BEN)), (3, []))


@on_each_backend()
@needs_cipher
class TakingItAway(object):
    """The secret moved to HANDYMAN_SECRET_OLD and nothing in HANDYMAN_SECRET:
    everything is kept plain again, and then neither is needed."""

    def test_accounts_are_plain_again_and_the_site_is_as_it_was(self):
        sealed = self.board(env=WITH)
        sign_in(sealed, ANU)
        post(sealed, "Tap", visitor=ANU)
        sign_in(sealed, CAT, BEN_WA, BEN_PHONE, "Ben")
        board = self.restarted(sealed, env={"HANDYMAN_SECRET_OLD": KEPT_UNDER})
        self.assertEqual(board.health()["sealing"], {"on": False, "waiting": 0, "unreadable": 0})
        self.assertEqual(sorted((user["wa"], user["phone"], user["name"], user.get("sealed", "")) for user in kept(board).values()),
                         [(ANU_WA, ANU_PHONE, "Anu Varghese", ""), (BEN_WA, BEN_PHONE, "Ben", "")])
        board.rename(CAT, {"name": "Ben the painter"}, "c")
        board = self.restarted(board)                                 # and now with neither
        self.assertNotIn("sealing", board.health())
        self.assertEqual((board.me(ANU)["name"], board.me(ANU)["contact"], board.me(CAT)["name"], mine(board, ANU)),
                         ("Anu Varghese", ANU_OWN, "Ben the painter", ["Tap"]))
        sign_in(board, BEN)
        self.assertEqual(board.users.count(), 2)
        self.assertEqual(self.logged().count(UNREADABLE), 0)


# ---- with one: what limits and votes are counted against ----------------------------

@on_each_backend()
class LimitsUnderASecret(object):
    """The cache is handed a keyed hash of the address, or of whoever wrote
    on WhatsApp, and never the thing itself."""

    def test_the_cache_holds_neither_an_address_nor_a_number(self):
        cache = MemoryCache()
        board = self.board(cache=cache, env=WITH)
        job = post(board, client="203.0.113.9")
        board.react(job["id"], "like", "203.0.113.9", BEN)
        board.start_sign_in(ANU, "203.0.113.9")
        board.whatsapp_message("", ANU_PHONE, "Anu", "hello, is the plumber free?")
        board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", "hello again")
        counted = [key for key in cache.entries if key.startswith("throttle:")]
        self.assertEqual(len(counted), 6)      # a post, a click, the vote, a code, and the sender of a message, twice over
        for key in counted:
            self.assertRegex(key, r"^throttle:[0-9a-f]{64}\Z")
        everything = json.dumps(sorted(cache.entries))
        for private in ("203.0.113.9", ANU_PHONE, ANU_OWN, ANU_WA, KEPT_UNDER):
            self.assertNotIn(private, everything)

    def test_a_limit_is_still_a_limit_and_a_vote_counts_once(self):
        board = self.board(env=WITH, posts_per_hour=2)
        job = post(board, "One", client="203.0.113.9")
        post(board, "Two", client="203.0.113.9")
        self.refused(429, board.create_job, a_post("Three"), "203.0.113.9", ANU)
        post(board, "From elsewhere", client="203.0.113.10")
        self.assertEqual([board.react(job["id"], "like", "203.0.113.9", BEN)[1] for _ in range(2)], [True, False])
        self.assertTrue(board.react(job["id"], "like", "203.0.113.10", BEN)[1])

    def test_copies_with_the_same_secret_count_together_and_a_new_secret_starts_the_counts_again(self):
        cache = MemoryCache()
        one, two, changed = (make_throttle(cache, env) for env in (WITH, WITH, {"HANDYMAN_SECRET": ANOTHER}))
        self.assertEqual([one.allow("job:203.0.113.9", 2, 3600), two.allow("job:203.0.113.9", 2, 3600),
                          one.allow("job:203.0.113.9", 2, 3600), two.allow("job:203.0.113.9", 2, 3600)], [True, True, False, False])
        self.assertTrue(changed.allow("job:203.0.113.9", 2, 3600))    # the stated cost of changing it: one more go each
        self.assertTrue(CacheThrottle(cache).allow("job:203.0.113.9", 2, 3600))
        self.assertEqual(self.logged(), "")


@needs_cipher
class AccountsInAFileUnderASecret(AccountCase):
    KIND = "file"

    def test_the_file_is_the_one_it_was_with_a_seal_in_it(self):
        board = self.board(env=WITH)
        sign_in(board, ANU)
        with open(self.path("data", "users.json"), encoding="utf-8") as handle:
            stored = json.load(handle)
        self.assertEqual(sorted(stored), ["sessions", "users"])
        self.assertEqual(list(stored["sessions"]), [visitor_id(ANU)])
        (user,) = stored["users"].values()
        self.assertEqual(sorted(user), ["created", "last_seen", "name", "phone", "sealed", "wa"])
        self.assertEqual((user["wa"], user["phone"], user["name"]), ("", "", ""))
        # A file the site before this change wrote, and one it would read: no seal, and none added.
        plain = self.board(data_dir=self.path("other"))
        sign_in(plain, ANU)
        with open(self.path("other", "users.json"), encoding="utf-8") as handle:
            (user,) = json.load(handle)["users"].values()
        self.assertEqual(sorted(user), ["created", "last_seen", "name", "phone", "wa"])

    def test_a_backend_that_cannot_replace_leaves_users_to_be_sealed_when_they_are_saved(self):
        class Older(FileUserStorage):
            replace_users = UserStorage.replace_users       # as a backend written before this was asked of it
        plain = CachedUserStorage(Older(self.path("users.json")))
        plain.sign_in(ANU_WA, ANU_PHONE, "Anu", visitor_id(ANU), 5)
        users = CachedUserStorage(Older(self.path("users.json")), seals=Seals(KEPT_UNDER))
        self.assertEqual((users.sealing(), users.session(visitor_id(ANU))["user"]["phone"]),
                         ({"on": True, "waiting": 1, "unreadable": 0}, ANU_PHONE))
        users.rename(users.session(visitor_id(ANU))["user_id"], "Anu the plumber")
        users._load()
        self.assertEqual(users.sealing(), {"on": True, "waiting": 0, "unreadable": 0})


if __name__ == "__main__":
    unittest.main()
