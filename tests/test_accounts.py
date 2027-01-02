"""Signing in with WhatsApp: the rules (board.Board) on every backend, the
storage of accounts, and the routes of the real server, with one worker and
with three.

Nobody here talks to WhatsApp. A test plays Meta: it delivers a message to
the board, or to the server with the signature Meta would put on it.
"""

import hashlib
import hmac
import http.server
import json
import os
import sqlite3
import threading
import time
import unittest
from unittest import mock

import helpers
from helpers import ANU, ANU_PHONE, ANU_WA, BEN, CAT, NUMBER, AccountCase, OwnSiteCase, SiteCase, a_post, \
    message, needs_cipher, needs_word_filter, post, sign_in, until

from handyman_kochi.board import CODE_LETTERS, CONTACT_HELP, Settings, clean_contact, given_name, visitor_id
from handyman_kochi.cache import MemoryCache, SqliteCache
from handyman_kochi.storage import CachedUserStorage, StorageError, sign_in_idle_seconds

BEN_WA, BEN_PHONE = "IN.2222", "919847054321"
DEE = "dee-" + "D" * 28            # one more browser
REAL_BACKENDS = ("file", "sqlite")


def on_each_backend(kinds=("file", "sqlite", "minimal")):
    def make(group):
        for kind in kinds:
            name = "%s_on_%s" % (group.__name__, kind)
            globals()[name] = type(name, (group, AccountCase), {"KIND": kind, "__doc__": group.__doc__})
        return group
    return make


def mine(board, visitor):
    return sorted(job["title"] for job in board.list_jobs(visitor) if job["mine"])


# ---- the rules -------------------------------------------------------------------

@on_each_backend()
class SigningIn(object):
    """A code shown on the page, sent from WhatsApp, signs that browser in."""

    def test_nobody_is_signed_in_to_begin_with_and_nothing_else_changes(self):
        board = self.board()
        self.assertEqual(board.me(ANU), {"sign_in": True, "signed_in": False})
        self.assertEqual(board.me(""), {"sign_in": True, "signed_in": False})
        post(board, "Tap", visitor=ANU)
        self.assertEqual((mine(board, ANU), mine(board, BEN)), (["Tap"], []))

    def test_without_a_number_or_accounts_nobody_can_sign_in_and_the_board_works(self):
        for board in (self.board(number=""), self.board(accounts=False, data_dir=self.path("other"))):
            self.assertEqual(board.me(ANU), {"sign_in": False, "signed_in": False})
            self.assertEqual(self.refused(404, board.start_sign_in, ANU, "c"), "Signing in is not set up on this board.")
            self.assertIsNone(board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", message("ABC-DEF")))
            job = post(board, "Tap", visitor=ANU)
            self.assertTrue(board.resolve_job(job["id"], ANU, "c")["resolved"])
            self.assertEqual(board.sign_out(ANU), {"sign_in": False, "signed_in": False})

    def test_the_code_and_what_to_send(self):
        board = self.board()
        start = board.start_sign_in(ANU, "c")
        code = start["code"]
        self.assertRegex(code, r"^[%s]{3}-[%s]{3}\Z" % (CODE_LETTERS, CODE_LETTERS))
        self.assertEqual(start, {"code": code, "number": NUMBER, "expires": 600,
                                 "text": "Sign me in to Handyman Kochi. My code is %s" % code})
        self.assertNotEqual(board.start_sign_in(ANU, "c")["code"], code)
        self.assertEqual(board.me(ANU)["signed_in"], False)          # asking for a code signs nobody in

    def test_a_browser_without_a_key_cannot_sign_in(self):
        board = self.board()
        for visitor in ("", "short", "bad key " * 4):
            self.refused(400, board.start_sign_in, visitor, "c")

    def test_sending_the_code_signs_that_browser_in_and_no_other(self):
        board = self.board()
        answer = sign_in(board, ANU)
        self.assertIn("You are signed in to Handyman Kochi", answer)
        self.assertIn("SIGN OUT", answer)
        self.assertEqual(board.me(ANU), {"sign_in": True, "signed_in": True, "name": "Anu Varghese",
                                         "contact": "9847012345", "phone": u"\u2022\u2022\u2022\u2022\u2022\u2022 2345"})
        self.assertEqual(board.me(BEN), {"sign_in": True, "signed_in": False})

    def test_what_a_page_is_told_never_holds_the_account_or_the_whatsapp_id(self):
        board = self.board()
        sign_in(board, ANU)
        job = post(board, "Tap", visitor=ANU)
        account = board.users.session(visitor_id(ANU))["user_id"]
        told = json.dumps([board.me(ANU), board.list_jobs(ANU), board.get_job(job["id"], ANU), board.list_people(ANU)])
        for secret in (account, ANU_WA, ANU_PHONE, visitor_id(ANU)):
            self.assertNotIn(secret, told)

    def test_the_code_may_be_typed_in_small_letters_or_without_the_dash(self):
        board = self.board()
        for visitor, change in ((ANU, lambda code: code.lower()), (BEN, lambda code: code.replace("-", "")),
                                (CAT, lambda code: "hi! %s please" % code)):
            code = board.start_sign_in(visitor, "c")["code"]
            self.assertIn("signed in", board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", change(code)))
            self.assertTrue(board.me(visitor)["signed_in"])

    def test_a_code_works_once(self):
        board = self.board()
        code = board.start_sign_in(ANU, "c")["code"]
        self.assertIn("signed in", board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", message(code)))
        again = board.whatsapp_message(BEN_WA, BEN_PHONE, "Ben", message(code))
        self.assertIn("not recognised", again)
        self.assertEqual(board.me(ANU)["name"], "Anu")
        self.assertEqual(board.users.count(), 1)

    def test_a_code_runs_out(self):
        board = self.board(sign_in_seconds=0.05)
        code = board.start_sign_in(ANU, "c")["code"]
        time.sleep(0.12)
        self.assertIn("run out", board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", message(code)))
        self.assertFalse(board.me(ANU)["signed_in"])

    def test_a_wrong_code_gets_help_and_a_message_about_something_else_gets_no_answer(self):
        board = self.board()
        board.start_sign_in(ANU, "c")
        self.assertIn("tap Sign in", board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", message("ZZZ-ZZZ")))
        for other in ("Hello, do you fix taps?", "ABC-DEF", "PLEASE call me", "", "sign out", u"\u0d39\u0d32\u0d4b"):
            self.assertIsNone(board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", other), other)
        for nobody in (("", ""), (None, None)):
            self.assertIsNone(board.whatsapp_message(nobody[0], nobody[1], "Anu", message("ABC-DEF")))
        self.assertIsNone(board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", None))
        self.assertFalse(board.me(ANU)["signed_in"])

    def test_a_name_from_whatsapp_is_tidied_and_never_trusted(self):
        board = self.board()
        sign_in(board, ANU, name="  Anu \n <b>V</b>  ")
        self.assertEqual(board.me(ANU)["name"], "Anu <b>V</b>")
        sign_in(board, BEN, BEN_WA, BEN_PHONE, name="x" * 500)      # too long to keep: signed in all the same
        ben = board.users.session(visitor_id(BEN))["user_id"]
        self.assertEqual((board.me(BEN)["signed_in"], board.me(BEN)["name"]), (True, given_name(ben)))
        sign_in(board, CAT, "IN.3333", "919847000000", name=None)
        self.assertEqual(board.me(CAT)["name"], given_name(board.users.session(visitor_id(CAT))["user_id"]))

    def test_someone_who_keeps_their_number_to_themselves_can_still_sign_in(self):
        board = self.board()
        sign_in(board, ANU, phone="")
        self.assertEqual(board.me(ANU), {"sign_in": True, "signed_in": True, "name": "Anu Varghese", "contact": "", "phone": ""})
        sign_in(board, BEN, phone=ANU_PHONE)                         # the same person, now with a number
        self.assertEqual(board.users.count(), 1)
        self.assertEqual(board.me(ANU)["contact"], "9847012345")

    def test_a_number_alone_is_the_same_person_as_that_number_with_an_id_later(self):
        board = self.board()
        sign_in(board, ANU, wa="")
        sign_in(board, BEN)
        self.assertEqual(board.users.count(), 1)
        post(board, "Tap", visitor=ANU)
        self.assertEqual(mine(board, BEN), ["Tap"])

    def test_a_number_from_another_country_is_not_offered_as_a_contact(self):
        board = self.board()
        sign_in(board, ANU, phone="447700900123")
        self.assertEqual((board.me(ANU)["contact"], board.me(ANU)["phone"]), ("", u"\u2022\u2022\u2022\u2022\u2022\u2022 0123"))

    def test_someone_signed_in_posts_under_their_own_number(self):
        board = self.board()
        sign_in(board, ANU)
        own = board.me(ANU)["contact"]
        self.assertEqual((own, clean_contact(own)), ("9847012345", "9847012345"))
        self.assertEqual(post(board, "Tap", visitor=ANU, contact=own)["contact"], own)
        # Whatever is typed: another number, none at all, or something no post would accept.
        for typed in ("9895011111", "", None, "+" + ANU_PHONE, "call me"):
            self.assertEqual(post(board, "Fan", visitor=ANU, contact=typed)["contact"], own, typed)
        # Signed out again, the number is theirs to type, and is checked as anyone's.
        board.sign_out(ANU)
        self.assertEqual(post(board, "Pipe", visitor=ANU, contact="9895011111")["contact"], "9895011111")
        self.assertEqual(self.refused(400, board.create_job, a_post(contact="+" + ANU_PHONE), "c", ANU), CONTACT_HELP)

    def test_an_account_with_no_number_a_post_can_carry_types_one(self):
        board = self.board()
        # WhatsApp gave no number (they hide it from businesses), or one from another country.
        sign_in(board, BEN, wa="BEN.NO.NUMBER", phone="", name="Ben")
        sign_in(board, CAT, wa="CAT.ABROAD", phone="971501234567", name="Cat")
        for visitor in (BEN, CAT):
            self.assertEqual(board.me(visitor)["contact"], "")
            self.assertEqual(post(board, "Fan", visitor=visitor, contact="9895011111")["contact"], "9895011111")
            self.assertEqual(self.refused(400, board.create_job, a_post(contact="12345"), "c", visitor), CONTACT_HELP)
            self.assertEqual(self.refused(400, board.create_job, a_post(contact=None), "c", visitor),
                             "Please say how to reach you: a 10-digit phone number.")

    def test_only_so_many_codes_an_hour(self):
        board = self.board(sign_ins_per_hour=2)
        board.start_sign_in(ANU, "c")
        board.start_sign_in(ANU, "c")
        self.refused(429, board.start_sign_in, ANU, "c")
        board.start_sign_in(ANU, "someone-else")

    def test_one_address_has_room_for_the_several_people_behind_it(self):
        # A phone network puts many people behind one address, and on a board
        # that asks for a sign-in each of them needs a code to do anything.
        self.assertGreaterEqual(Settings().sign_ins_per_hour, 30)

    def test_the_page_shows_a_code_it_still_has_instead_of_asking_for_another(self):
        with open(os.path.join(helpers.ROOT, helpers.PACKAGE, "static", "app.js"), encoding="utf-8") as page:
            script = page.read()
        start = script.index("async function startSignIn()")
        asked = script.index("api('/api/login'", start)
        kept = script.index("Date.now() < signIn.until", start)
        self.assertLess(kept, asked)   # it looks at the code it has before it asks the board
        self.assertIn("addEventListener('close', () => { pauseWaiting();", script)   # closing the sheet keeps the code

    def test_the_page_forgets_the_account_on_a_device_that_is_signed_out(self):
        with open(os.path.join(helpers.ROOT, helpers.PACKAGE, "static", "app.js"), encoding="utf-8") as page:
            script = page.read()
        asked = script.index("async function loadAccount()")
        forgets = script.index("if (!account.signedIn && me.account) forgetAccountHere();", asked)   # signed out here, or from WhatsApp
        self.assertLess(forgets, script.index("function forgetAccountHere()"))
        forgetting = script[script.index("function forgetAccountHere()"):script.index("function stopWaiting()")]
        for gone in ("me.name = ''", "me.contact = ''", "delete me.account", "saveStored(ME_KEY, me)",
                     "contact_name.value = ''", "contact.value = ''"):
            self.assertIn(gone, forgetting)
        self.assertNotIn("me.key", forgetting)   # the browser's own key stays: it still manages what it posted

    def test_only_so_many_messages_from_one_person_are_looked_at(self):
        board = self.board(messages_per_hour=2)
        for _ in range(2):
            self.assertIn("not recognised", board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", message("ZZZ-ZZZ")))
        code = board.start_sign_in(ANU, "c")["code"]
        self.assertIsNone(board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", message(code)))
        self.assertIn("signed in", board.whatsapp_message(BEN_WA, BEN_PHONE, "Ben", message(code)))


@on_each_backend()
class OneAccountManyBrowsers(object):
    """Someone signed in is the same person on every device."""

    def test_posts_follow_the_account_to_another_browser(self):
        board = self.board()
        before = post(board, "Before signing in", visitor=ANU)
        sign_in(board, ANU)
        after = post(board, "After signing in", visitor=ANU)
        self.assertTrue(after["mine"])
        self.assertEqual(mine(board, BEN), [])
        sign_in(board, BEN)                                           # the same person, on their phone
        self.assertEqual(mine(board, BEN), ["After signing in", "Before signing in"])
        self.assertTrue(board.get_job(before["id"], BEN)["mine"])
        self.assertTrue(board.resolve_job(before["id"], BEN, "c")["resolved"])
        board.remove_job(after["id"], BEN)
        self.assertEqual(mine(board, ANU), ["Before signing in"])

    def test_what_the_other_browser_posted_before_it_signed_in_is_theirs_too(self):
        board = self.board()
        post(board, "From the phone", visitor=BEN)
        sign_in(board, ANU)
        self.assertEqual(mine(board, ANU), [])
        sign_in(board, BEN)
        self.assertEqual(mine(board, ANU), ["From the phone"])

    def test_someone_else_signed_in_is_someone_else(self):
        board = self.board()
        sign_in(board, ANU)
        job = post(board, "Anu's tap", visitor=ANU)
        sign_in(board, BEN, BEN_WA, BEN_PHONE, "Ben")
        self.assertEqual(mine(board, BEN), [])
        for visitor in (BEN, CAT, ""):
            self.assertEqual(self.refused(403, board.remove_job, job["id"], visitor),
                             "Only the person who posted this job can remove it: signed in, or from the browser "
                             "they posted it with.")
            self.refused(403, board.resolve_job, job["id"], visitor, "c")
        self.assertEqual(len(board.list_jobs()), 1)

    def test_signing_out_keeps_the_account_s_posts_with_the_account(self):
        board = self.board()
        own = post(board, "Posted before signing in", visitor=BEN)
        sign_in(board, ANU)
        sign_in(board, BEN)
        shared = post(board, "Posted signed in", visitor=BEN)
        self.assertEqual(board.sign_out(BEN), {"sign_in": True, "signed_in": False})
        # The browser is a stranger again, but for what it posted on its own.
        self.assertEqual(mine(board, BEN), ["Posted before signing in"])
        self.refused(403, board.remove_job, shared["id"], BEN)
        self.assertTrue(board.resolve_job(own["id"], BEN, "c")["resolved"])
        # The account has lost nothing.
        self.assertEqual(mine(board, ANU), ["Posted before signing in", "Posted signed in"])
        board.remove_job(shared["id"], ANU)
        # And signing in again is all it takes.
        sign_in(board, BEN)
        self.assertEqual(mine(board, BEN), ["Posted before signing in"])
        self.assertEqual(board.sign_out(BEN), board.sign_out(BEN))    # twice does no harm
        self.assertEqual(board.sign_out(CAT), {"sign_in": True, "signed_in": False})

    def test_sign_out_sent_on_whatsapp_signs_out_everywhere(self):
        board = self.board()
        sign_in(board, ANU)
        sign_in(board, BEN)
        sign_in(board, CAT, BEN_WA, BEN_PHONE, "Ben")
        for text in ("SIGN OUT", " sign out. ", "Signout", "log out", "LOGOUT!"):
            sign_in(board, ANU)
            self.assertEqual(board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", text),
                             "You are signed out of Handyman Kochi on every browser.")
            self.assertEqual([board.me(v)["signed_in"] for v in (ANU, BEN, CAT)], [False, False, True], text)
            sign_in(board, BEN)
        # Someone the board does not know gets no answer: they were writing about something else.
        self.assertIsNone(board.whatsapp_message("IN.9999", "919999999999", "Stranger", "sign out"))

    def test_signing_in_as_someone_else_on_the_same_browser(self):
        board = self.board()
        sign_in(board, ANU)
        post(board, "Anu's", visitor=ANU)
        sign_in(board, ANU, BEN_WA, BEN_PHONE, "Ben")                 # a shared computer: Ben signs in next
        self.assertEqual(board.me(ANU)["name"], "Ben")
        self.assertEqual(mine(board, ANU), [])
        sign_in(board, BEN)
        self.assertEqual(mine(board, BEN), ["Anu's"])

    def test_one_name_on_every_device_without_typing_one(self):
        board = self.board()
        sign_in(board, ANU)
        sign_in(board, BEN)
        job = post(board, "Tap", visitor=ANU)
        _, comment = board.comment(job["id"], {"text": "Still there?"}, "c", BEN)
        self.assertEqual((job["contact_name"], comment["name"]), ("Anu Varghese", "Anu Varghese"))

    def test_someone_signed_in_writes_under_the_name_on_their_account(self):
        board = self.board()
        sign_in(board, ANU)
        # A name typed on a post or a comment is not used: the account has one.
        job = post(board, "Fan", visitor=ANU, contact_name="A. V.")
        _, comment = board.comment(job["id"], {"text": "Still there?", "name": "Someone else"}, "c", ANU)
        self.assertEqual((job["contact_name"], comment["name"]), ("Anu Varghese", "Anu Varghese"))
        # It is changed on the account, and what is written after that carries the new one.
        board.rename(ANU, {"name": "Anu the plumber"}, "c")
        later = post(board, "Tap", visitor=ANU, contact_name="A. V.")
        _, again = board.comment(job["id"], {"text": "Done.", "name": "A. V."}, "c", ANU)
        self.assertEqual((later["contact_name"], again["name"]), ("Anu the plumber", "Anu the plumber"))
        self.assertEqual(board.get_job(job["id"], ANU)["contact_name"], "Anu Varghese")   # posts are never edited
        people = board.list_people(ANU)
        self.assertEqual([person["name"] for person in people["people"]], ["Anu the plumber"])   # and never the typed one
        # Signed out, a typed name is theirs to use again.
        board.sign_out(ANU)
        _, typed = board.comment(job["id"], {"text": "Thanks.", "name": "A. V."}, "c", ANU)
        self.assertEqual(typed["name"], "A. V.")

    def test_the_list_of_people_counts_them_once(self):
        board = self.board()
        post(board, "One", visitor=ANU)
        sign_in(board, ANU)
        post(board, "Two", visitor=ANU)
        sign_in(board, BEN)
        job = post(board, "Three", visitor=BEN)
        board.comment(job["id"], {"text": "hello", "name": "Anu"}, "c", BEN)
        board.react(job["id"], "like", "c", ANU)
        for visitor in (ANU, BEN):
            people = board.list_people(visitor)
            self.assertEqual(people["total"], 1)
            you = people["you"]
            self.assertEqual((you["posts"], you["comments"], you["likes"], you["you"], you["name"]),
                             (3, 1, 1, True, "Anu Varghese"))             # the account's name, not one typed on a comment
        self.assertIsNone(board.list_people(CAT)["you"])

    def test_only_so_many_browsers_and_so_many_accounts_are_remembered(self):
        board = self.board(browsers_per_user=2, max_users=2)
        for visitor in (ANU, BEN, CAT):
            sign_in(board, visitor)
            time.sleep(0.01)
        # Three browsers, room for two: the first to sign in is forgotten.
        self.assertEqual([board.me(v)["signed_in"] for v in (ANU, BEN, CAT)], [False, True, True])
        time.sleep(1.1)   # sign-ins are told apart by the second
        sign_in(board, ANU, BEN_WA, BEN_PHONE, "Ben")
        self.assertEqual(board.users.count(), 2)
        sign_in(board, DEE, "IN.3333", "919847000000", "Dee")
        self.assertEqual(board.users.count(), 2)
        # Three accounts, room for two: whoever signed in longest ago goes, with their browsers.
        self.assertEqual([board.me(v)["signed_in"] for v in (ANU, BEN, CAT, DEE)], [True, False, False, True])

    def test_trouble_reading_accounts_leaves_everyone_the_visitor_they_are(self):
        board = self.board()
        sign_in(board, ANU)
        post(board, "Tap", visitor=ANU)
        board.users.session = lambda browser: (_ for _ in ()).throw(StorageError("down"))
        self.assertEqual(board.me(ANU)["signed_in"], False)
        self.assertEqual(len(board.list_jobs(ANU)), 1)
        post(board, "Fan", visitor=BEN)
        self.assertEqual(mine(board, BEN), ["Fan"])


@on_each_backend()
class TheNameOnAnAccount(object):
    """WhatsApp's name to begin with, or one the board makes up; theirs to change."""

    def test_without_a_whatsapp_name_the_board_gives_one_and_it_is_the_same_everywhere(self):
        board = self.board()
        sign_in(board, ANU, name="")
        sign_in(board, BEN, name=None)
        given = given_name(board.users.session(visitor_id(ANU))["user_id"])
        self.assertRegex(given, r"^\w+ \w+ \d\d\Z")
        self.assertEqual((board.me(ANU)["name"], board.me(BEN)["name"]), (given, given))
        job = post(board, "Tap", visitor=ANU)
        _, comment = board.comment(job["id"], {"text": "hello"}, "c", BEN)
        self.assertEqual((job["contact_name"], comment["name"], board.list_people(BEN)["you"]["name"]), (given, given, given))

    def test_it_can_be_changed_and_changed_again(self):
        board = self.board()
        sign_in(board, ANU)
        sign_in(board, BEN)
        before = post(board, "Before", visitor=ANU)
        self.assertEqual(board.rename(ANU, {"name": "  Anu the   plumber "}, "c"),
                         dict(board.me(ANU), name="Anu the plumber"))
        self.assertEqual(board.me(BEN)["name"], "Anu the plumber")   # on their other browser too
        after = post(board, "After", visitor=BEN)
        self.assertEqual(after["contact_name"], "Anu the plumber")
        self.assertEqual(board.get_job(before["id"])["contact_name"], "Anu Varghese")   # a post is never edited
        self.assertEqual(board.list_people(ANU)["you"]["name"], "Anu the plumber")
        self.assertEqual(board.rename(BEN, {"name": helpers.SCRIPT}, "c")["name"], helpers.SCRIPT)   # kept as text
        self.assertEqual(board.rename(ANU, {"name": u"\u0d05\u0d28\u0d41"}, "c")["name"], u"\u0d05\u0d28\u0d41")

    def test_signing_in_again_does_not_put_the_whatsapp_name_back(self):
        board = self.board()
        sign_in(board, ANU, name="Anu on WhatsApp")
        board.rename(ANU, {"name": "Anu"}, "c")
        sign_in(board, BEN, name="Another WhatsApp name")
        self.assertEqual((board.me(ANU)["name"], board.me(BEN)["name"]), ("Anu", "Anu"))

    def test_an_empty_name_goes_back_to_the_one_the_board_gives(self):
        board = self.board()
        sign_in(board, ANU)
        given = given_name(board.users.session(visitor_id(ANU))["user_id"])
        for empty in ({"name": ""}, {"name": "   "}, {"name": None}, {}):
            board.rename(ANU, {"name": "Someone"}, "c")
            self.assertEqual(board.rename(ANU, empty, "c")["name"], given)
        sign_in(board, BEN, name="Anu V")                             # and WhatsApp's fills it at the next sign-in
        self.assertEqual(board.me(ANU)["name"], "Anu V")

    @needs_word_filter
    def test_a_name_with_a_word_the_board_does_not_allow_is_not_taken(self):
        board = self.board()
        sign_in(board, ANU)
        said = self.refused(400, board.rename, ANU, {"name": "Mr Shit"}, "c")
        self.assertEqual(said, "Sorry, your name has a word this board does not allow. Please put it another way.")
        self.assertEqual(board.me(ANU)["name"], "Anu Varghese")
        self.assertEqual(board.rename(ANU, {"name": "Dick Flange, plumber"}, "c")["name"], "Dick Flange, plumber")
        # Nor is such a name taken over from WhatsApp. They are signed in all the same, under a name the board gives.
        self.assertIn("You are signed in", sign_in(board, BEN, BEN_WA, BEN_PHONE, name="S.H.I.T head"))
        ben = board.users.session(visitor_id(BEN))["user_id"]
        self.assertEqual((board.me(BEN)["signed_in"], board.me(BEN)["name"]), (True, given_name(ben)))
        self.assertEqual(post(board, "Tap", visitor=BEN)["contact_name"], given_name(ben))

    def test_what_is_refused(self):
        board = self.board(renames_per_hour=2)
        self.assertIn("Sign in to keep a name", self.refused(403, board.rename, ANU, {"name": "Anu"}, "c"))
        self.refused(403, board.rename, "", {"name": "Anu"}, "c")
        sign_in(board, ANU)
        self.assertEqual(self.refused(400, board.rename, ANU, {"name": "x" * 81}, "c"), "Your name is too long (limit 80 characters).")
        self.refused(400, board.rename, ANU, {"name": 5}, "c")
        board.sign_out(ANU)
        self.refused(403, board.rename, ANU, {"name": "Anu"}, "c")   # signed out: no longer theirs to change
        sign_in(board, ANU)
        board.rename(ANU, {"name": "One"}, "c")
        board.rename(ANU, {"name": "Two"}, "c")
        self.refused(429, board.rename, ANU, {"name": "Three"}, "c")
        self.assertEqual(board.me(ANU)["name"], "Two")


@on_each_backend()
class ErasingEverything(object):
    """Someone can have the board forget them: from the site or from WhatsApp."""

    def busy(self, board):
        """Anu, signed in on two browsers, with jobs from before and after;
        Ben, signed in as himself; Cat, never signed in."""
        before = post(board, "Anu before signing in", visitor=ANU)
        sign_in(board, ANU)
        with_photo = post(board, "Anu with a photo", visitor=ANU,
                          media=[helpers.upload(board, helpers.jpeg(3000))["file"]])
        sign_in(board, DEE)
        post(board, "Anu from her phone", visitor=DEE)
        sign_in(board, BEN, BEN_WA, BEN_PHONE, "Ben")
        bens = post(board, "Ben's gate", visitor=BEN)
        cats = post(board, "Cat's fan", visitor=CAT)
        board.comment(bens["id"], {"text": "I can do it", "name": "Anu"}, "c", ANU)
        board.react(cats["id"], "like", "c", ANU)
        return before, with_photo, bens, cats

    def titles(self, board):
        return sorted(job["title"] for job in board.list_jobs())

    def test_from_the_site_the_account_and_all_that_is_theirs_goes(self):
        board = self.board()
        before, with_photo, bens, cats = self.busy(board)
        photo = with_photo["media"][0]["file"]
        self.assertEqual(board.erase_me(DEE, "c"), {"erased": True, "account": True, "jobs": 3})     # asked from her phone
        self.assertEqual(self.titles(board), ["Ben's gate", "Cat's fan"])
        self.assertIsNone(board.open_media(photo))                                   # the photo went with its job
        self.assertEqual([board.me(v)["signed_in"] for v in (ANU, DEE, BEN)], [False, False, True])
        self.assertEqual(board.users.count(), 1)
        self.assertNotIn("Anu Varghese", [p["name"] for p in board.list_people()["people"]])   # nor the count of what she did
        self.assertEqual(board.list_people()["total"], 2)                                      # Ben and Cat
        # A comment carries a name and nothing that says whose it is: it stays.
        self.assertEqual([c["text"] for c in board.get_job(bens["id"])["comments"]], ["I can do it"])
        # She is a stranger now, and can come back as one.
        self.assertEqual(board.erase_me(ANU, "c2"), {"erased": True, "account": False, "jobs": 0})
        sign_in(board, ANU)
        self.assertEqual((board.users.count(), mine(board, ANU)), (2, []))

    def test_from_whatsapp_with_the_words_delete_my_account(self):
        board = self.board()
        self.busy(board)
        for words in ("DELETE MY ACCOUNT", " delete my account. ", "Erase my account", "remove  my  account!"):
            sign_in(board, ANU)
            post(board, "One more", visitor=ANU)
            answer = board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", words)
            self.assertIn("Your Handyman Kochi account is erased", answer, words)
            self.assertIn("job", answer)
            self.assertEqual((self.titles(board), board.me(ANU)["signed_in"]), (["Ben's gate", "Cat's fan"], False), words)
        # Said again, or said by someone with no account, it is a message about something else: no answer.
        self.assertIsNone(board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", "DELETE MY ACCOUNT"))
        self.assertIsNone(board.whatsapp_message("IN.9999", "919999999999", "Stranger", "delete my account"))
        for not_a_request in ("please delete my account if you can", "delete", "delete my post"):
            self.assertIsNone(board.whatsapp_message(BEN_WA, BEN_PHONE, "Ben", not_a_request), not_a_request)
        self.assertTrue(board.me(BEN)["signed_in"])

    def test_without_an_account_it_is_what_this_browser_posted(self):
        board = self.board()
        _, _, bens, cats = self.busy(board)
        self.assertEqual(board.erase_me(CAT, "c"), {"erased": True, "account": False, "jobs": 1})
        self.assertEqual(self.titles(board), ["Anu before signing in", "Anu from her phone", "Anu with a photo", "Ben's gate"])
        self.assertEqual([board.me(v)["signed_in"] for v in (ANU, BEN)], [True, True])

    def test_a_signed_out_browser_erases_only_what_it_posted_itself(self):
        board = self.board()
        self.busy(board)
        board.sign_out(DEE)
        post(board, "From the phone, signed out", visitor=DEE)
        self.assertEqual(board.erase_me(DEE, "c"), {"erased": True, "account": False, "jobs": 1})
        self.assertEqual(mine(board, ANU), ["Anu before signing in", "Anu from her phone", "Anu with a photo"])
        self.assertTrue(board.me(ANU)["signed_in"])

    def test_what_is_refused(self):
        board = self.board(erases_per_hour=2)
        self.busy(board)
        for nobody in ("", "short"):
            self.refused(400, board.erase_me, nobody, "c")
        board.erase_me(CAT, "c")
        board.erase_me(CAT, "c")
        self.refused(429, board.erase_me, BEN, "c")
        self.assertTrue(board.me(BEN)["signed_in"])
        self.assertIn("Ben's gate", self.titles(board))

    def test_it_works_where_nobody_can_sign_in(self):
        board = self.board(number="")
        post(board, "Tap", visitor=ANU)
        post(board, "Fan", visitor=BEN)
        self.assertEqual(board.erase_me(ANU, "c"), {"erased": True, "account": False, "jobs": 1})
        self.assertEqual(self.titles(board), ["Fan"])


def left_alone(board, visitor, seconds, in_memory_only=False):
    """As if this signed-in browser last used the board `seconds` ago."""
    users, browser = board.users, visitor_id(visitor)
    with users.lock:
        session = dict(users.sessions[browser], used=int(time.time() - seconds))
        users.sessions[browser] = session
    if not in_memory_only:
        users.backend.save([], [session])


def last_use_kept(board, visitor):
    return dict((session["browser"], session) for session in board.users.backend.load()[1])[visitor_id(visitor)].get("used")


@on_each_backend()
class ASignInLeftUnusedLapses(object):
    """A browser that has not used the board for an hour is signed out, as
    if it had signed out itself: a phone or a computer someone else picks
    up is not signed in for ever. The owner asked for the hour (January 2027)."""

    def test_an_hour_is_the_limit_and_the_host_can_say_otherwise(self):
        self.assertEqual(CachedUserStorage.IDLE_SECONDS, 3600)
        for said, seconds in ((None, 3600), ("", 3600), ("60", 3600), ("5", 300), (" 0.5 ", 30), ("0", 0), ("never", 3600), ("-3", 0)):
            env = {} if said is None else {"HANDYMAN_SIGN_IN_IDLE_MINUTES": said}
            self.assertEqual(sign_in_idle_seconds(env), seconds, said)
        self.assertEqual(self.board().users.idle_seconds, 3600)
        self.assertEqual(self.board(data_dir=self.path("other"), env={"HANDYMAN_SIGN_IN_IDLE_MINUTES": "5"}).users.idle_seconds, 300)

    def test_used_within_the_hour_it_stands_and_left_longer_it_is_signed_out(self):
        board = self.board(require_sign_in=True)
        sign_in(board, ANU)
        job = post(board, "Tap", visitor=ANU)
        left_alone(board, ANU, 59 * 60)
        self.assertTrue(board.me(ANU)["signed_in"])
        left_alone(board, ANU, 61 * 60)
        self.assertEqual(board.me(ANU), {"sign_in": True, "signed_in": False, "sign_in_required": True})
        self.assertEqual(self.refused(401, board.create_job, a_post("Fan"), "c", ANU), "Please sign in to post a job.")
        self.assertTrue(board.list_jobs(ANU)[0].get("contact_hidden"))          # numbers are for the signed in
        # Signed out, not forgotten: the session is kept, so what they posted is theirs once they are back.
        kept = dict((s["browser"], s) for s in board.users.backend.load()[1])[visitor_id(ANU)]
        self.assertEqual((kept["active"], kept["user_id"]), (0, board.users.person(visitor_id(ANU))))
        self.assertEqual(self.refused(403, board.remove_job, job["id"], ANU)[:4], "Only")
        sign_in(board, ANU)
        self.assertEqual((board.me(ANU)["signed_in"], mine(board, ANU)), (True, ["Tap"]))
        board.remove_job(job["id"], ANU)

    def test_using_the_board_keeps_it_and_is_written_down_only_now_and_then(self):
        board = self.board()
        sign_in(board, ANU)
        saves = []
        save = board.users.backend.save
        with mock.patch.object(board.users.backend, "save", lambda users=(), sessions=(): saves.append(1) or save(users, sessions)):
            for _ in range(5):
                board.me(ANU)
                board.list_jobs(ANU)
            self.assertEqual(saves, [])                       # just signed in: nothing to write for a while
            left_alone(board, ANU, 50 * 60)
            saves[:] = []
            for _ in range(5):
                self.assertTrue(board.me(ANU)["signed_in"])
                board.list_jobs(ANU)
            self.assertEqual(saves, [1])                      # noted once, and that is enough for minutes
        self.assertLess(time.time() - last_use_kept(board, ANU), 5)
        self.assertLessEqual(board.users.noted_every, 300)

    def test_a_copy_of_the_site_does_not_sign_out_someone_another_copy_has_just_served(self):
        shared = MemoryCache()
        one = self.board(cache=shared)
        sign_in(one, ANU)
        other = self.board(cache=shared)
        self.assertTrue(other.me(ANU)["signed_in"])
        # The other copy last read the sessions long ago; meanwhile this one has kept serving and noting.
        left_alone(other, ANU, 2 * 3600, in_memory_only=True)
        self.assertTrue(other.me(ANU)["signed_in"])
        self.assertTrue(one.me(ANU)["signed_in"])
        # Left alone by every copy, it lapses on whichever is asked first, and for all of them.
        left_alone(one, ANU, 2 * 3600)
        left_alone(other, ANU, 2 * 3600, in_memory_only=True)
        self.assertFalse(other.me(ANU)["signed_in"])
        self.assertFalse(one.me(ANU)["signed_in"])

    def test_a_sign_in_from_before_its_use_was_kept_counts_from_when_it_was_made(self):
        board = self.board()
        sign_in(board, ANU)
        browser = visitor_id(ANU)
        with board.users.lock:
            old = dict(board.users.sessions[browser], created=int(time.time()) - 7200)
            old.pop("used")
            board.users.sessions[browser] = old
        board.users.backend.save([], [dict(old, used=0)])
        self.assertFalse(board.me(ANU)["signed_in"])

    def test_where_nothing_says_when_it_was_used_or_the_host_says_never_it_stays(self):
        never = self.board(env={"HANDYMAN_SIGN_IN_IDLE_MINUTES": "0"})
        sign_in(never, ANU)
        left_alone(never, ANU, 30 * 86400)
        self.assertTrue(never.me(ANU)["signed_in"])
        board = self.board(data_dir=self.path("other"))
        sign_in(board, BEN, wa=BEN_WA, phone=BEN_PHONE, name="Ben")
        left_alone(board, BEN, 30 * 86400)
        with mock.patch.object(board.users.backend, "uses_kept", lambda: False):   # a database create-tables has yet to bring up to date
            self.assertTrue(board.me(BEN)["signed_in"])
        self.assertFalse(board.me(BEN)["signed_in"])

    def test_the_page_notices_and_asks_again(self):
        with open(os.path.join(helpers.ROOT, helpers.PACKAGE, "static", "app.js"), encoding="utf-8") as page:
            script = page.read()
        calls = script[script.index("async function api(path, options)"):script.index("// ---------- signing in ----------")]
        self.assertIn("response.status === 401 && account.signedIn", calls)   # told "please sign in" while it thought it was
        self.assertIn("loadAccount()", calls)


@on_each_backend()
class WhereSigningInIsRequired(object):
    """A board people can sign in to asks for a sign-in before posting,
    commenting, liking and seeing a poster's number, unless its host turned
    that off. Reading is free everywhere, always."""

    def both(self):
        """The same board twice: as it was (nobody has to sign in), with a job
        on it from Cat, who never signed in; and as it is now."""
        shared = MemoryCache()
        before = self.board(cache=shared)
        cats = post(before, "Cat's fan", visitor=CAT, contact="9847033333")
        return self.board(cache=shared, require_sign_in=True), cats

    def test_by_default_a_board_people_can_sign_in_to_asks_for_it(self):
        board = self.board(require_sign_in=Settings().require_sign_in)   # what a host that says nothing gets
        self.assertTrue(board.sign_in_required())
        self.assertEqual(board.me(ANU), {"sign_in": True, "signed_in": False, "sign_in_required": True})
        self.assertEqual(self.refused(401, board.create_job, a_post("Tap"), "c", ANU), "Please sign in to post a job.")

    def test_by_default_a_board_with_no_number_asks_for_nothing(self):
        board = self.board(number="", require_sign_in=Settings().require_sign_in)
        self.assertFalse(board.sign_in_required())
        self.assertEqual(board.me(ANU), {"sign_in": False, "signed_in": False})
        job = post(board, "Tap", visitor=ANU)
        self.assertEqual(board.list_jobs(BEN)[0]["contact"], "9847012345")
        self.assertTrue(board.react(job["id"], "like", "c", BEN)[1])

    def test_a_host_can_turn_it_off(self):
        board = self.board(require_sign_in=False)
        self.assertFalse(board.sign_in_required())
        self.assertEqual(board.me(ANU), {"sign_in": True, "signed_in": False})
        job = post(board, "Tap", visitor=ANU)
        self.assertEqual((board.list_jobs(BEN)[0]["contact"], "contact_hidden" in board.list_jobs(BEN)[0]), ("9847012345", False))
        self.assertTrue(board.react(job["id"], "like", "c", BEN)[1])
        board.comment(job["id"], {"text": "hello"}, "c", "")

    def test_a_board_nobody_can_sign_in_to_cannot_ask_for_it(self):
        board = self.board(number="", require_sign_in=True)
        self.assertFalse(board.sign_in_required())
        self.assertEqual(board.me(ANU), {"sign_in": False, "signed_in": False})
        job = post(board, "Tap", visitor=ANU)
        self.assertEqual(board.list_jobs("")[0]["contact"], "9847012345")
        self.assertTrue(board.react(job["id"], "like", "c", "")[1])

    def test_the_setting_comes_from_the_environment(self):
        for value, wanted in (("1", True), ("true", True), ("YES", True), (" on ", True), ("", True),
                              ("0", False), ("no", False), ("FALSE", False), (" off ", False)):
            self.assertEqual(Settings.from_env({"HANDYMAN_REQUIRE_SIGN_IN": value}).require_sign_in, wanted, value)
        self.assertTrue(Settings.from_env({}).require_sign_in)
        self.assertTrue(Settings().require_sign_in)

    def test_reading_stays_free(self):
        board, cats = self.both()
        board.comment(cats["id"], {"text": "I can do it", "name": "Dev"}, "c", self.signed_in(board, DEE))
        for visitor in ("", BEN, "not a key"):
            self.assertEqual([job["title"] for job in board.list_jobs(visitor)], ["Cat's fan"])
            opened = board.get_job(cats["id"], visitor)
            self.assertEqual((opened["description"], opened["area"], opened["budget"], opened["contact_name"]),
                             ("It drips all night.", "Kaloor", 500, cats["contact_name"]))
            self.assertEqual([c["text"] for c in opened["comments"]], ["I can do it"])
            self.assertEqual(board.list_people(visitor)["total"], 2)
        counted = board.react(cats["id"], "view", "someone", "")       # opening a job is reading
        self.assertEqual((counted[1], counted[0]["views"]), (True, 1))
        self.assertEqual(board.me(BEN), {"sign_in": True, "signed_in": False, "sign_in_required": True})

    def signed_in(self, board, visitor, wa=ANU_WA, phone=ANU_PHONE, name="Anu"):
        sign_in(board, visitor, wa, phone, name)
        return visitor

    def test_posting_commenting_and_voting_need_it(self):
        board, cats = self.both()
        for visitor in ("", BEN):
            self.assertEqual(self.refused(401, board.create_job, a_post("Tap"), "c", visitor), "Please sign in to post a job.")
            self.assertEqual(self.refused(401, board.comment, cats["id"], {"text": "hi"}, "c", visitor), "Please sign in to comment.")
            for kind in ("like", "dislike"):
                self.assertEqual(self.refused(401, board.react, cats["id"], kind, "c", visitor),
                                 "Please sign in to like or dislike a job.")
        self.assertEqual((len(board.list_jobs()), board.get_job(cats["id"])["likes"], board.get_job(cats["id"])["comment_count"]),
                         (1, 0, 0))
        self.signed_in(board, BEN)
        job = post(board, "Tap", visitor=BEN)
        self.assertTrue(job["mine"])
        self.assertTrue(board.react(cats["id"], "like", "c", BEN)[1])
        self.assertEqual(board.comment(cats["id"], {"text": "I can do it"}, "c", BEN)[1]["text"], "I can do it")
        board.sign_out(BEN)
        self.refused(401, board.create_job, a_post("Fan"), "c", BEN)  # signed out again: asked again

    def test_attaching_a_file_needs_it_as_posting_does(self):
        board, cats = self.both()
        for visitor in ("", BEN):
            self.assertEqual(self.refused(401, helpers.upload, board, helpers.jpeg(3000), "c", visitor),
                             "Please sign in to post a job.")
        self.signed_in(board, BEN)
        photo = helpers.upload(board, helpers.jpeg(3000), "c", BEN)
        self.assertEqual(photo["kind"], "image")
        self.assertEqual(post(board, "Tap", visitor=BEN, media=[photo["file"]])["media"][0]["file"], photo["file"])

    def test_attaching_a_file_asks_nothing_where_posting_asks_nothing(self):
        for board in (self.board(number="", require_sign_in=True), self.board(require_sign_in=False)):
            self.assertEqual(helpers.upload(board, helpers.jpeg(3000), "c", "")["kind"], "image")
            self.assertEqual(helpers.upload(board, helpers.jpeg(3000), "c", BEN)["kind"], "image")

    def test_a_poster_s_number_is_shown_only_to_someone_signed_in(self):
        board, cats = self.both()
        for see in (lambda v: board.list_jobs(v)[0], lambda v: board.get_job(cats["id"], v),
                    lambda v: board.react(cats["id"], "view", "client-" + str(len(v)), v)[0]):
            for visitor in ("", BEN):
                hidden = see(visitor)
                self.assertEqual((hidden["contact"], hidden["contact_hidden"], hidden["contact_name"]), ("", True, cats["contact_name"]))
                self.assertNotIn("9847033333", json.dumps(hidden))
        self.signed_in(board, BEN)
        for shown in (board.list_jobs(BEN)[0], board.get_job(cats["id"], BEN)):
            self.assertEqual((shown["contact"], "contact_hidden" in shown), ("9847033333", False))
        self.assertEqual(board.me(BEN)["sign_in_required"], True)

    def test_what_is_one_s_own_needs_no_sign_in(self):
        board, cats = self.both()
        own = board.list_jobs(CAT)[0]
        self.assertEqual((own["mine"], own["contact"], "contact_hidden" in own), (True, "9847033333", False))
        self.assertTrue(board.resolve_job(cats["id"], CAT, "c")["resolved"])
        self.assertEqual(board.erase_me(CAT, "c"), {"erased": True, "account": False, "jobs": 1})
        self.assertEqual(board.list_jobs(), [])


@on_each_backend(REAL_BACKENDS)
class AccountsAreKept(object):
    """What is stored, and that it is there after the site starts again."""

    def test_signed_in_stays_signed_in_when_the_site_starts_again(self):
        board = self.board()
        sign_in(board, ANU)
        post(board, "Tap", visitor=ANU)
        sign_in(board, BEN)
        board.sign_out(BEN)
        board.rename(ANU, {"name": "Anu the plumber"}, "c")
        again = self.restarted(board)
        self.assertEqual(again.me(ANU)["name"], "Anu the plumber")
        self.assertEqual(again.me(BEN)["signed_in"], False)
        self.assertEqual(mine(again, ANU), ["Tap"])
        sign_in(again, BEN)
        self.assertEqual((again.users.count(), mine(again, BEN)), (1, ["Tap"]))

    def test_two_boards_sharing_a_cache_agree(self):
        # Each looks for the other's changes at most once a second; here, every time.
        looking = mock.patch.object(CachedUserStorage, "CHECK_SECONDS", 0)
        looking.start()
        self.addCleanup(looking.stop)
        shared = SqliteCache(self.path("cache.sqlite3"))
        self.addCleanup(shared.close)
        one, two = self.board(cache=shared), self.board(cache=shared)
        code = one.start_sign_in(ANU, "c")["code"]                   # asked of one worker,
        self.assertIn("signed in", two.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", message(code)))   # delivered to another
        self.assertEqual((one.me(ANU)["signed_in"], two.me(ANU)["signed_in"]), (True, True))
        self.assertEqual(one.sign_out(ANU)["signed_in"], False)
        self.assertEqual(two.me(ANU)["signed_in"], False)
        sign_in(one, BEN)
        sign_in(two, CAT)                                             # the same person through the other worker
        self.assertEqual((one.users.count(), two.users.count()), (1, 1))

    def test_the_storage_keeps_what_it_is_given(self):
        board = self.board()
        backend = board.users.backend
        user = {"id": "u" * 64, "wa": "IN.1", "phone": "919847012345", "name": u"\u0d05\u0d28\u0d41 <b>", "created": 5, "last_seen": 9}
        session = {"browser": "b" * 64, "user_id": "u" * 64, "active": 1, "created": 7}
        backend.save([user], [session])
        backend.save([user], [session])                               # the same again: still one of each
        backend.save([dict(user, name="Anu")], [dict(session, active=0)])
        backend.save([{"id": "v" * 64, "wa": "", "phone": "", "name": "", "created": 1, "last_seen": 1}],
                     [{"browser": "c" * 64, "user_id": "v" * 64, "active": 1, "created": 1}])
        users, sessions = backend.load()
        self.assertEqual(sorted(users, key=lambda u: u["id"])[0], dict(user, name="Anu"))
        self.assertEqual(sorted(sessions, key=lambda s: s["browser"])[0], dict(session, active=0))
        backend.remove(["v" * 64], ["nobody"])
        backend.remove([], [])
        users, sessions = backend.load()
        self.assertEqual(([u["id"] for u in users], [s["browser"] for s in sessions]), (["u" * 64], ["b" * 64]))
        backend.remove([], ["b" * 64])
        self.assertEqual(backend.load(), ([dict(user, name="Anu")], []))


class AccountsInFiles(AccountCase):
    KIND = "file"

    def test_one_small_file_written_whole(self):
        board = self.board()
        self.assertFalse(os.path.exists(self.path("data", "users.json")))   # nothing until someone signs in
        sign_in(board, ANU)
        with open(self.path("data", "users.json"), encoding="utf-8") as handle:
            stored = json.load(handle)
        self.assertEqual(sorted(stored), ["sessions", "users"])
        self.assertEqual(list(stored["sessions"]), [visitor_id(ANU)])
        self.assertNotIn(ANU, json.dumps(stored))                    # the key itself is never stored
        self.assertEqual([name for name in os.listdir(self.path("data")) if ".tmp-" in name], [])

    def test_a_file_that_cannot_be_understood_is_started_again(self):
        os.makedirs(self.path("data"))
        with open(self.path("data", "users.json"), "w") as handle:
            handle.write('{"users": [1, 2')
        board = self.board()
        self.assertEqual(board.me(ANU)["signed_in"], False)
        sign_in(board, ANU)
        self.assertEqual(self.restarted(board).me(ANU)["signed_in"], True)
        self.assertIn("could not be understood", self.logged())

    def test_a_disk_that_refuses_means_not_signed_in_and_says_so(self):
        board = self.board()
        code = board.start_sign_in(ANU, "c")["code"]
        with mock.patch("handyman_kochi.storage.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(StorageError):
                board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", message(code))
        self.assertEqual(board.me(ANU)["signed_in"], False)
        self.assertIn("signed in", board.whatsapp_message(ANU_WA, ANU_PHONE, "Anu", message(code)))   # the code is still good


# ---- over HTTP -------------------------------------------------------------------

SIGNED_WITH = "made-up-for-these-tests"
VERIFY = "made-up-to-verify"
REQUIRED = {"HANDYMAN_WHATSAPP_NUMBER": NUMBER, "HANDYMAN_WHATSAPP_APP_SECRET": SIGNED_WITH,
            "HANDYMAN_WHATSAPP_VERIFY_TOKEN": VERIFY}
# Most of these sites are here to test signing in itself, on a board that
# lets anyone post; the ones about having to sign in use REQUIRED as it is.
SIGNING = dict(REQUIRED, HANDYMAN_REQUIRE_SIGN_IN="0")


def delivery(text, wa=ANU_WA, phone=ANU_PHONE, name="Anu Varghese", phone_id="42", kind="text"):
    """One incoming message, as Meta sends it."""
    contact, sent = {"profile": {"name": name}, "user_id": wa}, {"from_user_id": wa, "id": "wamid.X", "timestamp": "1", "type": kind}
    if phone:
        contact["wa_id"], sent["from"] = phone, phone
    if kind == "text":
        sent["text"] = {"body": text}
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"display_phone_number": NUMBER, "phone_number_id": phone_id},
        "contacts": [contact], "messages": [sent]}}]}]}


def deliver(site, body, signed_with=SIGNED_WITH, signature=None, headers=None):
    """POST to the webhook, signed as Meta signs. `body` may be a dict or bytes."""
    raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    if signature is None:
        signature = "sha256=" + hmac.new(signed_with.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    sending = dict({"Content-Type": "application/json"}, **(headers or {}))
    if signature:
        sending["X-Hub-Signature-256"] = signature
    return site.request("POST", "/api/whatsapp", raw, headers=sending)


class WhatHealthSaysOfWhatsApp(OwnSiteCase):
    def test_health_says_nothing_of_whatsapp_and_the_request_log_tells_what_meta_did(self):
        site = self.site(**SIGNING)
        self.assertEqual(site.get("/api/health").json(), {"ok": True, "jobs": 0})
        site.get("/api/whatsapp?hub.mode=subscribe&hub.verify_token=wrong&hub.challenge=1")
        self.assertEqual(site.get("/api/whatsapp?hub.mode=subscribe&hub.verify_token=%s&hub.challenge=1" % VERIFY).status, 200)
        deliver(site, delivery("hello"), signed_with="someone-else")
        deliver(site, delivery("hello, is the plumber free?"))
        deliver(site, delivery(message(site.post("/api/login", visitor=ANU).json()["code"])))
        self.assertEqual(site.get("/api/health").json(), {"ok": True, "jobs": 0})
        # What README tells whoever runs the site to look for in the log.
        log = site.log()
        for line in ('"GET /api/whatsapp?... HTTP/1.1" 403', '"GET /api/whatsapp?... HTTP/1.1" 200',
                     '"POST /api/whatsapp HTTP/1.1" 403', '"POST /api/whatsapp HTTP/1.1" 200'):
            self.assertIn(line, log)
        self.assertNotIn(VERIFY, log)

    def test_a_space_or_line_end_pasted_after_a_setting_does_not_lock_meta_out(self):
        site = self.site(**dict(SIGNING, HANDYMAN_WHATSAPP_VERIFY_TOKEN=" %s\n" % VERIFY,
                                HANDYMAN_WHATSAPP_APP_SECRET="%s \r\n" % SIGNED_WITH))
        asked = site.get("/api/whatsapp?hub.mode=subscribe&hub.verify_token=%s&hub.challenge=4242" % VERIFY)
        self.assertEqual((asked.status, asked.body), (200, b"4242"))
        self.assertEqual(deliver(site, delivery("hello")).status, 200)
        self.assertEqual(deliver(site, delivery("hello"), signed_with=SIGNED_WITH + " ").status, 403)

    def test_health_of_a_board_with_no_number_says_nothing_of_whatsapp(self):
        site = self.site(HANDYMAN_WHATSAPP_NUMBER="")
        self.assertNotIn("whatsapp", site.get("/api/health").json())


class SigningInOverHttp(SiteCase):
    ENV = SIGNING

    def code(self, visitor):
        reply = self.post("/api/login", visitor=visitor)
        self.assertEqual(reply.status, 200, reply.body)
        return reply.json()["code"]

    def test_from_code_to_signed_in_to_signed_out(self):
        self.assertEqual(self.get("/api/me", visitor=ANU).json(), {"sign_in": True, "signed_in": False})
        start = self.post("/api/login", visitor=ANU).json()
        self.assertEqual(sorted(start), ["code", "expires", "number", "text"])
        self.assertEqual((start["number"], start["expires"]), (NUMBER, 600))
        job = self.new_job("Posted first", visitor=ANU)
        reply = deliver(self.site, delivery(start["text"]))
        self.assertEqual((reply.status, reply.json()), (200, {"ok": True}))
        me = self.get("/api/me", visitor=ANU)
        self.assertEqual(me.json(), {"sign_in": True, "signed_in": True, "name": "Anu Varghese", "contact": "9847012345",
                                     "phone": u"\u2022\u2022\u2022\u2022\u2022\u2022 2345"})
        self.assertEqual(me.header("Cache-Control"), "no-store")
        # On another browser, the same person.
        deliver(self.site, delivery(message(self.code(BEN))))
        self.assertTrue(self.listed(job["id"], visitor=BEN)[0]["mine"])
        self.assertEqual(self.post("/api/jobs/%s/resolve" % job["id"], visitor=BEN).status, 200)
        renamed = self.post("/api/me", {"name": "Anu the plumber"}, visitor=BEN)
        self.assertEqual((renamed.status, renamed.json()["name"]), (200, "Anu the plumber"))
        self.assertEqual(self.get("/api/me", visitor=ANU).json()["name"], "Anu the plumber")
        self.assert_error(self.post("/api/me", {"name": "Zed"}, visitor="zed-" + "Z" * 28), 403)   # not signed in
        self.assert_error(self.post("/api/me", {"name": "x" * 81}, visitor=BEN), 400)
        out = self.post("/api/logout", visitor=BEN)
        self.assertEqual((out.status, out.json()), (200, {"sign_in": True, "signed_in": False}))
        self.assertFalse(self.listed(job["id"], visitor=BEN)[0]["mine"])
        self.assert_error(self.delete("/api/jobs/%s" % job["id"], visitor=BEN), 403)
        self.assertEqual(self.delete("/api/jobs/%s" % job["id"], visitor=ANU).status, 200)

    def test_only_a_delivery_signed_with_the_app_secret_is_believed(self):
        code = self.code(CAT)
        body = delivery(message(code), "IN.3333", "919847000000", "Cat")
        for reply in (deliver(self.site, body, signed_with="someone-else's"), deliver(self.site, body, signature=""),
                      deliver(self.site, body, signature="sha256=" + "0" * 64),
                      deliver(self.site, body, signature=u"sha256=\u2603".encode("utf-8").decode("latin-1"))):
            self.assert_error(reply, 403, "That delivery is not signed by WhatsApp.")
        self.assertFalse(self.get("/api/me", visitor=CAT).json()["signed_in"])
        self.assertEqual(deliver(self.site, body).status, 200)
        self.assertTrue(self.get("/api/me", visitor=CAT).json()["signed_in"])

    def test_a_delivery_needs_no_origin_and_is_not_helped_by_one(self):
        code = self.code(DEE)
        body = delivery(message(code), "IN.4444", "919847011111", "Dee")
        self.assertEqual(deliver(self.site, body, headers={"Origin": "https://graph.facebook.com"}).status, 200)
        self.assertTrue(self.get("/api/me", visitor=DEE).json()["signed_in"])

    def test_deliveries_that_are_not_a_message_to_us_are_acknowledged_and_ignored(self):
        code = self.code("eve-" + "E" * 28)
        text = message(code)
        for body in (b"not json", b"[]", b"{}", {"entry": "x"}, {"entry": [{"changes": [{"value": 5}]}]},
                     delivery(text, kind="image"), dict(delivery(text), entry=[{"changes": [{"value": {
                         "messaging_product": "other", "messages": [{"from": "1", "type": "text", "text": {"body": text}}]}}]}]),
                     {"entry": [{"changes": [{"value": {"messaging_product": "whatsapp", "statuses": [{"status": "read"}]}}]}]},
                     {"entry": [{"changes": [{"value": {"messaging_product": "whatsapp", "contacts": [1, {"profile": 3}],
                                                        "messages": [1, {"type": "text"}, {"type": "text", "from": 5, "text": "x"}]}}]}]}):
            reply = deliver(self.site, body)
            self.assertEqual((reply.status, reply.json()), (200, {"ok": True}), body)
        self.assertFalse(self.get("/api/me", visitor="eve-" + "E" * 28).json()["signed_in"])

    def test_a_delivery_that_is_too_big_or_has_no_length_is_refused(self):
        # Refused on its announced size, before any of it is read. The test sends
        # no body either: a server that hangs up while a quarter of a megabyte is
        # still being written to it breaks the pipe, and the answer is lost.
        reply = self.site.raw(b"POST /api/whatsapp HTTP/1.1\r\nHost: x\r\nContent-Length: 262145\r\n"
                              b"Connection: close\r\n\r\n")
        self.assertEqual(reply.status, 413)
        reply = self.site.raw(b"POST /api/whatsapp HTTP/1.1\r\nHost: x\r\nContent-Length: 262144\r\n"
                              b"Connection: close\r\n\r\n" + b"x" * 262144)
        self.assertEqual(reply.status, 403)     # at the limit it is read, and then not believed
        reply = self.site.raw(b"POST /api/whatsapp HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        self.assertEqual(reply.status, 411)

    def test_meta_checks_the_address_with_the_verify_token(self):
        ok = self.get("/api/whatsapp?hub.mode=subscribe&hub.verify_token=%s&hub.challenge=1158201444" % VERIFY)
        self.assertEqual((ok.status, ok.body, ok.header("Content-Type")), (200, b"1158201444", "text/plain; charset=utf-8"))
        self.assertEqual(ok.header("X-Content-Type-Options"), "nosniff")
        for query in ("hub.mode=subscribe&hub.verify_token=wrong&hub.challenge=1", "hub.verify_token=%s&hub.challenge=1" % VERIFY,
                      "hub.mode=unsubscribe&hub.verify_token=%s" % VERIFY, ""):
            self.assert_error(self.get("/api/whatsapp?" + query), 403)

    def test_the_verify_token_is_not_written_to_the_log(self):
        # Meta sends it under two names in the address it asks for. The log
        # keeps that the check happened and how it was answered, not the token.
        asked = "hub.mode=subscribe&hub.challenge=77&hub.verify_token=%s&hub_mode=subscribe&hub_challenge=77&hub_verify_token=%s"
        self.assertEqual(self.get("/api/whatsapp?" + asked % (VERIFY, VERIFY)).body, b"77")
        self.assert_error(self.get("/api/whatsapp?" + asked % ("a-wrong-guess-at-it", "a-wrong-guess-at-it")), 403)
        log = until(lambda: self.site.log() if self.site.log().count('"GET /api/whatsapp?... HTTP/1.1"') >= 2 else "",
                    what="both checks in the log")
        self.assertIn('"GET /api/whatsapp?... HTTP/1.1" 200', log)
        self.assertIn('"GET /api/whatsapp?... HTTP/1.1" 403', log)
        for secret in (VERIFY, "a-wrong-guess-at-it", "hub_verify_token", "hub.challenge"):
            self.assertNotIn(secret, log)

    def test_erasing_everything_over_http(self):
        fay, gus = "fay-" + "F" * 28, "gus-" + "G" * 28
        deliver(self.site, delivery(message(self.code(fay)), "IN.5555", "919847022222", "Fay"))
        job = self.new_job("Fay's shelf", visitor=fay)
        self.new_job("Gus's tap", visitor=gus)
        self.assert_error(self.delete("/api/me", visitor=fay, headers={"Origin": "https://evil.example"}), 403,
                          "Cross-site requests are not allowed.")
        self.assert_error(self.delete("/api/me"), 400)                               # no key: nothing that is theirs
        self.assertTrue(self.get("/api/me", visitor=fay).json()["signed_in"])
        reply = self.delete("/api/me", visitor=fay)
        self.assertEqual((reply.status, reply.json()), (200, {"erased": True, "account": True, "jobs": 1}))
        self.assertEqual(self.get("/api/me", visitor=fay).json(), {"sign_in": True, "signed_in": False})
        self.assertEqual(self.get("/api/jobs/" + job["id"]).status, 404)
        self.assertIn("Gus's tap", [j["title"] for j in self.get("/api/jobs").json()["jobs"]])
        # And from WhatsApp, for someone signed in again.
        deliver(self.site, delivery(message(self.code(fay)), "IN.5555", "919847022222", "Fay"))
        self.assertEqual(deliver(self.site, delivery("DELETE MY ACCOUNT", "IN.5555", "919847022222", "Fay")).status, 200)
        self.assertFalse(self.get("/api/me", visitor=fay).json()["signed_in"])

    def test_signing_in_and_out_are_refused_from_another_website(self):
        for path in ("/api/login", "/api/logout"):
            reply = self.post(path, visitor=ANU, headers={"Origin": "https://evil.example"})
            self.assert_error(reply, 403, "Cross-site requests are not allowed.")
        self.assert_error(self.post("/api/login"), 400)             # no key
        self.assertEqual(self.get("/api/login").status, 404)
        self.assert_error(self.post("/api/me", {"name": "X"}, visitor=ANU, headers={"Origin": "https://evil.example"}), 403)

    def test_the_page_offers_signing_in(self):
        page = self.get("/").body.decode("utf-8")
        script = self.get("/app.js").body.decode("utf-8")
        self.assertIn('id="account"', page)
        self.assertIn('id="account-dialog"', page)
        for needed in ("/api/me", "/api/login", "/api/logout", "https://wa.me/"):
            self.assertIn(needed, script)


class ASiteThatDoesNotOfferIt(SiteCase):
    """The default: no number, no secret. Exactly the board as it was."""

    def test_nobody_can_sign_in_and_the_webhook_is_not_there(self):
        self.assertEqual(self.get("/api/me", visitor=ANU).json(), {"sign_in": False, "signed_in": False})
        self.assert_error(self.post("/api/login", visitor=ANU), 404, "Signing in is not set up on this board.")
        self.assertEqual(self.post("/api/logout", visitor=ANU).json(), {"sign_in": False, "signed_in": False})
        self.assert_error(deliver(self.site, delivery(message("ABC-DEF"))), 404)
        self.assert_error(deliver(self.site, delivery(message("ABC-DEF")), signed_with=""), 404)
        self.assert_error(self.get("/api/whatsapp?hub.mode=subscribe&hub.verify_token=&hub.challenge=1"), 404)
        job = self.new_job(visitor=ANU)
        self.assertTrue(self.listed(job["id"], visitor=ANU)[0]["mine"])


class ASiteThatRequiresSigningIn(SiteCase):
    ENV = REQUIRED   # nothing said about it: asking is the default

    def test_reading_is_free_and_the_rest_asks_for_a_sign_in(self):
        hal, ida = "hal-" + "H" * 28, "ida-" + "I" * 28
        for reply, to_do in ((self.post("/api/jobs", a_post("Tap"), visitor=hal), "post a job"),
                             (self.post("/api/jobs", a_post("Tap")), "post a job")):
            self.assert_error(reply, 401, "Please sign in to %s." % to_do)
        self.assertEqual(self.get("/api/me", visitor=hal).json(), {"sign_in": True, "signed_in": False, "sign_in_required": True})
        code = self.post("/api/login", visitor=hal).json()["code"]
        deliver(self.site, delivery(message(code), "IN.6666", "919847044444", "Hal"))
        job = self.new_job("Hal's tap", visitor=hal, contact="9847044444")
        # Anyone can read it, with its comments; the number is held back.
        listed = self.listed(job["id"], visitor=ida)[0]
        self.assertEqual((listed["title"], listed["contact"], listed["contact_hidden"]), ("Hal's tap", "", True))
        opened = self.get("/api/jobs/" + job["id"])
        self.assertEqual((opened.status, opened.json()["job"]["contact"], opened.json()["job"]["comments"]), (200, "", []))
        self.assertNotIn(b"9847044444", self.get("/api/jobs", visitor=ida).body + opened.body)
        self.assertEqual(self.get("/api/people").status, 200)
        self.assertEqual(self.post("/api/jobs/%s/view" % job["id"], visitor=ida).status, 200)
        for path, to_do in (("like", "like or dislike a job"), ("dislike", "like or dislike a job"), ("comments", "comment")):
            self.assert_error(self.post("/api/jobs/%s/%s" % (job["id"], path), {"text": "hi"}, visitor=ida), 401,
                              "Please sign in to %s." % to_do)
        # Signed in, all of it.
        code = self.post("/api/login", visitor=ida).json()["code"]
        deliver(self.site, delivery(message(code), "IN.7777", "919847055555", "Ida"))
        self.assertEqual(self.listed(job["id"], visitor=ida)[0]["contact"], "9847044444")
        self.assertEqual(self.post("/api/jobs/%s/like" % job["id"], visitor=ida).json()["counted"], True)
        self.assertEqual(self.post("/api/jobs/%s/comments" % job["id"], {"text": "I can do it"}, visitor=ida).status, 201)

    def test_attaching_a_file_asks_for_a_sign_in_too(self):
        kit = "kit-" + "K" * 28   # a visitor of its own: the site is shared by this class's tests
        for visitor in (kit, None):
            self.assert_error(self.call("POST", "/api/uploads", helpers.jpeg(3000), visitor=visitor), 401,
                              "Please sign in to post a job.")
        code = self.post("/api/login", visitor=kit).json()["code"]
        deliver(self.site, delivery(message(code), "IN.8888", "919847066666", "Kit"))
        reply = self.call("POST", "/api/uploads", helpers.jpeg(3000), visitor=kit)
        self.assertEqual(reply.status, 201, reply.body)
        self.assertEqual(self.get(reply.json()["url"]).status, 200)

    def test_the_page_knows_how_to_ask(self):
        script = self.get("/app.js").body.decode("utf-8")
        for needed in ("sign_in_required", "signedInFor('post a job')", "signedInFor('comment')",
                       "signedInFor('like or dislike a job')", "signedInFor('see the number')", "contact_hidden"):
            self.assertIn(needed, script)


class _Meta(http.server.BaseHTTPRequestHandler):
    """Stands in for Meta's API: remembers what the site sends it."""
    received = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.received.append((self.path, self.headers.get("Authorization"), json.loads(body.decode("utf-8"))))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


class AnsweringOnWhatsApp(OwnSiteCase):
    def setUp(self):
        OwnSiteCase.setUp(self)
        _Meta.received = []
        self.meta = http.server.HTTPServer(("127.0.0.1", 0), _Meta)
        thread = threading.Thread(target=self.meta.serve_forever)
        thread.daemon = True
        thread.start()
        self.addCleanup(self.meta.server_close)
        self.addCleanup(self.meta.shutdown)
        self.api = "http://127.0.0.1:%d" % self.meta.server_address[1]

    def code(self, site, visitor):
        return site.post("/api/login", visitor=visitor, client="a.test").json()["code"]

    def test_the_sender_is_told_and_only_when_the_message_was_about_the_board(self):
        site = self.site(HANDYMAN_WHATSAPP_API=self.api, HANDYMAN_WHATSAPP_TOKEN="token-for-tests",
                         HANDYMAN_WHATSAPP_PHONE_ID="42", **SIGNING)
        deliver(site, delivery("Do you fix taps?"))
        deliver(site, delivery(message(self.code(site, BEN)), phone_id="77"))     # written to another number of the account
        deliver(site, delivery(message(self.code(site, ANU))))
        until(lambda: _Meta.received, what="the answer on WhatsApp")
        time.sleep(0.3)
        self.assertEqual(len(_Meta.received), 1)
        path, authorization, sent = _Meta.received[0]
        self.assertEqual((path, authorization), ("/42/messages", "Bearer token-for-tests"))
        self.assertEqual((sent["messaging_product"], sent["to"], sent["type"]), ("whatsapp", ANU_PHONE, "text"))
        self.assertIn("You are signed in to Handyman Kochi", sent["text"]["body"])
        self.assertEqual([site.get("/api/me", visitor=v).json()["signed_in"] for v in (ANU, BEN)], [True, False])
        self.assertNotIn("token-for-tests", site.log())
        self.assertEqual(site.stop(), 0)

    def test_without_the_means_to_answer_signing_in_still_works(self):
        site = self.site(HANDYMAN_WHATSAPP_API=self.api, **SIGNING)
        deliver(site, delivery(message(self.code(site, ANU))))
        self.assertTrue(site.get("/api/me", visitor=ANU).json()["signed_in"])
        time.sleep(0.3)
        self.assertEqual(_Meta.received, [])

    def test_an_answer_that_cannot_be_sent_is_only_a_line_in_the_log(self):
        self.meta.shutdown()
        self.meta.server_close()
        site = self.site(HANDYMAN_WHATSAPP_API=self.api, HANDYMAN_WHATSAPP_TOKEN="token-for-tests",
                         HANDYMAN_WHATSAPP_PHONE_ID="42", **SIGNING)
        self.assertEqual(deliver(site, delivery(message(self.code(site, ANU)))).status, 200)
        self.assertTrue(site.get("/api/me", visitor=ANU).json()["signed_in"])
        until(lambda: "could not answer on WhatsApp" in site.log(), what="the line in the log")
        self.assertNotIn("Traceback", site.log())
        self.assertNotIn("token-for-tests", site.log())

    def test_the_secrets_never_reach_a_page(self):
        site = self.site(HANDYMAN_WHATSAPP_TOKEN="token-for-tests", HANDYMAN_WHATSAPP_PHONE_ID="42", **SIGNING)
        told = b"".join(site.get(path, visitor=ANU).body for path in
                        ("/", "/app.js", "/api/me", "/api/health", "/api/about", "/api/jobs", "/api/people"))
        for secret in (SIGNED_WITH, VERIFY, "token-for-tests"):
            self.assertNotIn(secret.encode("utf-8"), told)


KEPT_UNDER = "made-up-for-these-tests-" + "k" * 24


@needs_cipher
class ASiteGivenASecret(OwnSiteCase):
    """HANDYMAN_SECRET, over HTTP: the site is the site it was, what it
    keeps of an account is sealed, and the secret goes nowhere."""

    WORKERS = dict(SIGNING, HANDYMAN_WORKERS="2", HANDYMAN_CACHE="sqlite")

    def on_disk(self, data="data"):
        found = b""
        for folder, _, names in os.walk(self.path(data)):
            for name in names:
                with open(os.path.join(folder, name), "rb") as handle:
                    found += handle.read()
        return found

    def users(self):
        connection = sqlite3.connect(self.path("data", "board.sqlite3"))
        try:
            return connection.execute("SELECT wa, phone, name, sealed FROM handyman_users").fetchall()
        finally:
            connection.close()

    def sign_in(self, site, visitor=ANU):
        code = site.post("/api/login", visitor=visitor, client="a.test").json()["code"]
        self.assertEqual(deliver(site, delivery(message(code))).status, 200)

    def told(self, site):
        """What each worker says of Anu, of her job and of itself: one answer, when they agree."""
        def once():
            me = site.get("/api/me", visitor=ANU).json()
            jobs = site.get("/api/jobs", visitor=ANU).json()["jobs"]
            return (me["signed_in"], me.get("name"), me.get("contact"), me["sign_in"], tuple(job["mine"] for job in jobs),
                    json.dumps(site.get("/api/health").json().get("sealing"), sort_keys=True))
        return set(once() for _ in range(20))

    def test_nothing_of_who_signed_in_is_left_readable_and_the_secret_reaches_no_page_and_no_log(self):
        for storage in ("file", "sqlite"):
            data = "data-" + storage
            site = self.site(storage, data=data, HANDYMAN_SECRET=" %s\n" % KEPT_UNDER, **SIGNING)
            self.sign_in(site)
            me = site.get("/api/me", visitor=ANU).json()
            self.assertEqual((me["signed_in"], me["name"], me["contact"]), (True, "Anu Varghese", "9847012345"))
            self.assertEqual(site.get("/api/health").json()["sealing"], {"on": True, "waiting": 0, "unreadable": 0})
            told = b"".join(site.get(path, visitor=ANU).body for path in
                            ("/", "/app.js", "/api/me", "/api/health", "/api/about", "/api/jobs", "/api/people", "/privacy"))
            self.assertNotIn(KEPT_UNDER.encode("utf-8"), told)
            self.assertEqual(site.stop(), 0)
            self.assertNotIn(KEPT_UNDER, site.log())
            self.assertNotIn("Traceback", site.log())
            kept = self.on_disk(data)
            self.assertIn(b"g1.", kept)
            for private in (ANU_PHONE, ANU_WA, "Varghese", KEPT_UNDER):
                self.assertNotIn(private.encode("utf-8"), kept, (storage, private))

    def test_a_site_with_accounts_is_given_a_secret_then_loses_it_then_has_it_back(self):
        site = self.site("sqlite", **self.WORKERS)
        self.sign_in(site)
        plain = (True, "Anu Varghese", "9847012345", True, (), "null")
        until(lambda: self.told(site) == {plain}, what="every worker knowing her")
        job = site.post("/api/jobs", a_post("Posted signed in", contact="9895011111"), visitor=ANU, client="a.test").json()["job"]
        self.assertEqual(job["contact"], "9847012345")
        self.assertEqual(site.stop(), 0)
        self.assertEqual(self.users(), [(ANU_WA, ANU_PHONE, "Anu Varghese", "")])    # as the site kept it until now

        # Given the secret, and started again: nobody ran anything else.
        site = self.site("sqlite", HANDYMAN_SECRET=KEPT_UNDER, **self.WORKERS)
        sealed = (True, "Anu Varghese", "9847012345", True, (True,), '{"on": true, "unreadable": 0, "waiting": 0}')
        until(lambda: self.told(site) == {sealed}, what="every worker knowing her as before, with her account sealed")
        self.assertEqual(site.stop(), 0)
        kept = self.users()
        self.assertEqual([(wa, phone, name, seal[:3]) for wa, phone, name, seal in kept], [("", "", "", "g1.")])

        # The setting goes missing.
        site = self.site("sqlite", **self.WORKERS)
        shut = until(lambda: len(self.told(site)) == 1 and self.told(site), what="the workers agreeing")
        signed_in, name, contact, offered, owned, sealing = shut.pop()
        self.assertEqual((signed_in, contact, offered, owned, sealing),
                         (True, "", False, (True,), '{"on": false, "unreadable": 1, "waiting": 0}'))
        self.assertRegex(name, r"^\w+ \w+ \d\d\Z")                    # the name the board gives her
        self.assertEqual(site.post("/api/login", visitor=BEN, client="b.test").status, 404)
        self.assertEqual(site.post("/api/me", {"name": "Someone"}, visitor=ANU).status, 503)
        self.assertEqual(site.post("/api/jobs/%s/resolve" % job["id"], visitor=ANU).status, 200)   # her post is still hers
        self.assertEqual(site.post("/api/jobs/%s/reopen" % job["id"], visitor=ANU).status, 200)
        self.assertEqual(site.stop(), 0)
        self.assertIn("1 account(s) are sealed and cannot be opened here: HANDYMAN_SECRET or HANDYMAN_SECRET_OLD has to be "
                      "the secret they were sealed with", site.log())
        self.assertEqual(self.users(), kept)                                                      # not a byte of it changed

        # And comes back.
        site = self.site("sqlite", HANDYMAN_SECRET=KEPT_UNDER, **self.WORKERS)
        until(lambda: self.told(site) == {sealed}, what="everything as it was")
        self.sign_in(site, BEN)                                                                   # and she is found again
        until(lambda: all(site.get("/api/me", visitor=BEN).json().get("name") == "Anu Varghese" for _ in range(20)),
              what="her other browser being her")
        self.assertEqual(len(self.users()), 1)
        self.assertEqual(site.stop(), 0)
        self.assertNotIn("Traceback", site.log())
        self.assertNotIn(KEPT_UNDER, site.log())


class ASiteGivenASecretAndNotThePackage(OwnSiteCase):
    """A machine of one's own has only what someone installed on it. With
    HANDYMAN_SECRET set and the `cryptography` package missing, the site
    starts, keeps accounts as it always did, and says why."""

    NOT_INSTALLED = "the cryptography package is not installed"

    def without_the_package(self):
        """A folder to put first on Python's path, in which importing the
        package fails as it does where it is not installed: whether it is
        installed on the machine running the tests or not."""
        os.makedirs(self.path("absent", "cryptography"))
        with open(self.path("absent", "cryptography", "__init__.py"), "w") as handle:
            handle.write("raise ImportError('No module named cryptography')\n")
        return os.pathsep.join([self.path("absent")] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p])

    def sign_in(self, site, visitor=ANU):
        code = site.post("/api/login", visitor=visitor, client="a.test").json()["code"]
        self.assertEqual(deliver(site, delivery(message(code))).status, 200)
        return site.get("/api/me", visitor=visitor).json()

    def users(self):
        with open(self.path("data", "users.json"), encoding="utf-8") as handle:
            return list(json.load(handle)["users"].values())

    def test_it_runs_as_it_always_did_and_says_what_is_missing(self):
        site = self.site(HANDYMAN_SECRET=KEPT_UNDER, PYTHONPATH=self.without_the_package(), **SIGNING)
        me = self.sign_in(site)
        self.assertEqual((me["signed_in"], me["name"], me["contact"]), (True, "Anu Varghese", "9847012345"))
        job = site.post("/api/jobs", a_post("Tap"), visitor=ANU, client="a.test").json()["job"]
        self.assertEqual((job["contact"], job["mine"]), ("9847012345", True))
        self.assertEqual(site.post("/api/me", {"name": "Anu the plumber"}, visitor=ANU).json()["name"], "Anu the plumber")
        self.assertEqual(site.get("/api/health").json()["sealing"],
                         {"on": False, "waiting": 1, "unreadable": 0, "off_because": self.NOT_INSTALLED})
        (user,) = self.users()
        self.assertEqual((user["wa"], user["phone"], user["name"], "sealed" in user), (ANU_WA, ANU_PHONE, "Anu the plumber", False))
        self.assertEqual(site.stop(), 0)
        log = site.log()
        self.assertEqual(log.count("the site was given a secret, but %s: accounts are NOT sealed" % self.NOT_INSTALLED), 1)
        self.assertNotIn("Traceback", log)
        self.assertNotIn(KEPT_UNDER, log)

    @needs_cipher
    def test_installed_later_it_seals_and_taken_away_again_it_leaves_what_is_sealed_alone(self):
        absent = self.without_the_package()
        site = self.site(HANDYMAN_SECRET=KEPT_UNDER, PYTHONPATH=absent, **SIGNING)
        self.sign_in(site)
        job = site.post("/api/jobs", a_post("Tap"), visitor=ANU, client="a.test").json()["job"]
        self.assertEqual(site.stop(), 0)
        # The package is installed, and the site started again.
        site = self.site(HANDYMAN_SECRET=KEPT_UNDER, **SIGNING)
        self.assertEqual(site.get("/api/health").json()["sealing"], {"on": True, "waiting": 0, "unreadable": 0})
        self.assertEqual(site.get("/api/me", visitor=ANU).json()["name"], "Anu Varghese")
        self.assertEqual(site.stop(), 0)
        sealed = self.users()
        self.assertEqual([(user["wa"], user["phone"], user["name"], user["sealed"][:3]) for user in sealed], [("", "", "", "g1.")])
        # And gone again: as with a wrong secret.
        site = self.site(HANDYMAN_SECRET=KEPT_UNDER, PYTHONPATH=absent, **SIGNING)
        me = site.get("/api/me", visitor=ANU).json()
        self.assertEqual((me["signed_in"], me["sign_in"], me["contact"]), (True, False, ""))
        self.assertEqual(site.get("/api/health").json()["sealing"],
                         {"on": False, "waiting": 0, "unreadable": 1, "off_because": self.NOT_INSTALLED})
        self.assertEqual(site.post("/api/login", visitor=BEN, client="b.test").status, 404)
        self.assertEqual(site.post("/api/me", {"name": "Someone"}, visitor=ANU).status, 503)
        self.assertEqual(site.post("/api/jobs/%s/resolve" % job["id"], visitor=ANU).status, 200)      # her post is still hers
        self.assertEqual(site.stop(), 0)
        self.assertEqual(self.users(), sealed)
        self.assertIn("1 account(s) are sealed and cannot be opened here: %s" % self.NOT_INSTALLED, site.log())
        site = self.site(HANDYMAN_SECRET=KEPT_UNDER, **SIGNING)
        self.assertEqual(site.get("/api/me", visitor=ANU).json()["name"], "Anu Varghese")
        self.assertEqual(site.stop(), 0)
        self.assertNotIn("Traceback", site.log())


class SigningInWithSeveralWorkers(OwnSiteCase):
    def test_a_sign_in_through_one_worker_holds_on_all_of_them(self):
        os.makedirs(self.path("data"))
        SqliteCache(self.path("data", "cache.sqlite3")).close()
        site = self.site("sqlite", HANDYMAN_WORKERS="3", HANDYMAN_CACHE="sqlite", **SIGNING)
        until(lambda: len(set(site.get("/api/health").json()["worker"] for _ in range(40))) == 3, 30, "three workers")
        job = site.post("/api/jobs", a_post("From the laptop"), visitor=ANU, client="a.test").json()["job"]
        for visitor in (ANU, BEN):
            code = site.post("/api/login", visitor=visitor, client="a.test").json()["code"]
            self.assertEqual(deliver(site, delivery(message(code))).status, 200)

        def everywhere(visitor, wanted):
            return all(site.get("/api/me", visitor=visitor).json()["signed_in"] == wanted for _ in range(30))
        until(lambda: everywhere(ANU, True) and everywhere(BEN, True), what="every worker knowing both browsers")
        def owned_everywhere():   # a worker that has not heard of the job yet lists none: not yet, then
            return all([job["mine"] for job in site.get("/api/jobs", visitor=BEN).json()["jobs"]] == [True] for _ in range(30))
        until(owned_everywhere, what="the phone owning what the laptop posted")
        self.assertEqual(site.post("/api/logout", visitor=BEN).json()["signed_in"], False)
        until(lambda: everywhere(BEN, False), what="every worker knowing the sign-out")
        self.assertTrue(everywhere(ANU, True))
        self.assertEqual(site.delete("/api/jobs/%s" % job["id"], visitor=BEN).status, 403)
        self.assertEqual(site.stop(), 0)
        self.assertNotIn("Traceback", site.log())


if __name__ == "__main__":
    unittest.main()
