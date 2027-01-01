"""Everything a visitor can do, through board.Board, on every backend.

Each group of tests below is written once and run three times: on the file
backend, on the database backend (its SQLite dialect) and on a backend that
implements only the six core methods of JobStorage. The board must behave
the same on all of them.
"""

import json
import os
import time
import unittest
from unittest import mock

import helpers
from helpers import ANU, BEN, CAT, K, SAMPLES, SCRIPT, BoardCase, TightSettings, a_post, job_record, jpeg, \
    needs_word_filter, post, read_all, upload, wav

from handyman_kochi import cache as cache_module
from handyman_kochi import validation
from handyman_kochi.board import CATEGORIES, CONTACT_HELP, JOB_ID_RE, MB, MEDIA_NAME_RE, MEDIA_TYPES, NAME_FIRST, NAME_SECOND, Ranking, \
    Settings, given_name, visitor_id

EVERY_BACKEND = ("file", "sqlite", "minimal")
REAL_BACKENDS = ("file", "sqlite")   # those that keep things when the site stops


def on_each_backend(kinds=EVERY_BACKEND):
    """Make one test class per backend out of a group of tests."""
    def make(group):
        for kind in kinds:
            name = "%s_on_%s" % (group.__name__, kind)
            globals()[name] = type(name, (group, BoardCase), {"KIND": kind, "__doc__": group.__doc__})
        return group
    return make


def titles(board, visitor=""):
    return [job["title"] for job in board.list_jobs(visitor)]


# ---- posting -------------------------------------------------------------------

@on_each_backend()
class Posting(object):
    """A post: what it needs, how it is tidied, what comes back."""

    def test_a_post_comes_back_as_it_will_be_shown(self):
        board = self.board()
        before = int(time.time())
        job = post(board, "  Kitchen   tap is leaking ", description="Line one\r\nline two", category="plumbing",
                   area=" Kaloor ", budget="250", contact_name=" Anu ", contact=" 9847012345 ")
        self.assertTrue(JOB_ID_RE.match(job["id"]))
        self.assertTrue(before <= job["created"] <= int(time.time()))
        self.assertEqual(int(job["id"][:13]) // 1000, job["created"])
        self.assertEqual(dict((key, job[key]) for key in ("title", "description", "category", "area", "budget",
                                                         "contact_name", "contact", "media")),
                         {"title": "Kitchen tap is leaking", "description": "Line one\nline two", "category": "plumbing",
                          "area": "Kaloor", "budget": 250, "contact_name": "Anu", "contact": "9847012345", "media": []})
        self.assertEqual((job["views"], job["likes"], job["dislikes"], job["comment_count"], job["resolved"], job["mine"]),
                         (0, 0, 0, 0, 0, True))
        self.assertNotIn("owner", job)
        self.assertNotIn("comments", job)

    def test_it_is_on_the_board_at_once(self):
        board = self.board()
        job = post(board)
        self.assertEqual(board.list_jobs(ANU), [job])
        self.assertEqual(board.get_job(job["id"], ANU), dict(job, comments=[]))
        self.assertEqual(board.health()["jobs"], 1)

    def test_other_scripts_and_symbols_come_back_unchanged(self):
        board = self.board()
        title = "\u0d1f\u0d3e\u0d2a\u0d4d\u0d2a\u0d4d \u0d1a\u0d4b\u0d7c\u0d1a\u0d4d\u0d1a \U0001f527 \u20b9500"
        job = post(board, title, description="\u0d15\u0d4a\u0d1a\u0d4d\u0d1a\u0d3f\n\u2014 caf\u00e9", area="\u0d15\u0d32\u0d42\u0d7c")
        shown = board.get_job(job["id"])
        self.assertEqual((shown["title"], shown["description"], shown["area"]),
                         (title, "\u0d15\u0d4a\u0d1a\u0d4d\u0d1a\u0d3f\n\u2014 caf\u00e9", "\u0d15\u0d32\u0d42\u0d7c"))

    def test_markup_is_kept_as_the_text_it_is(self):
        board = self.board()
        tricky = SCRIPT + "<img src=x onerror=alert(1)>\"'&"
        job = post(board, tricky, description=tricky + "\n" + tricky, area=tricky, contact_name=tricky)
        for shown in (board.get_job(job["id"]), board.list_jobs()[0]):
            self.assertEqual((shown["title"], shown["description"], shown["area"], shown["contact_name"]),
                             (tricky, tricky + "\n" + tricky, tricky, tricky))

    def test_a_title_a_description_an_area_a_budget_and_a_contact_are_required(self):
        board = self.board()
        said = {"title": "Please say what needs doing.",
                "description": "Please describe the job: what is wrong, and anything a handyman should know.",
                "area": "Please say where the job is: the area or locality.",
                "budget": "Please give a budget in rupees, even a rough one.",
                "contact": "Please say how to reach you: a 10-digit phone number."}
        for field, message in said.items():
            for nothing in (None, "", "   ", " \n\t "):
                if field == "budget" and nothing and nothing.strip() == "":
                    continue   # a blank budget is not a number: see the next test
                self.assertEqual(self.refused(400, board.create_job, a_post(**{field: nothing}), "c", ANU), message,
                                 "%s=%r" % (field, nothing))
        self.assertEqual(board.list_jobs(), [])

    def test_a_budget_must_be_a_whole_number_of_at_least_one_rupee(self):
        board = self.board()
        for nothing in (None, "", 0, "0", -5, "-200", 0.5):
            self.assertEqual(self.refused(400, board.create_job, a_post(budget=nothing), "c", ANU),
                             "Please give a budget in rupees, even a rough one.", repr(nothing))
        for wrong in ("   ", "a lot", "1,500", True, [500], {"rupees": 500}):
            self.assertEqual(self.refused(400, board.create_job, a_post(budget=wrong), "c", ANU),
                             "Budget must be a number.", repr(wrong))
        self.assertEqual(self.refused(400, board.create_job, a_post(budget=10000001), "c", ANU), "Budget is too large.")
        self.assertEqual(post(board, budget="1500.75")["budget"], 1500)
        self.assertEqual(post(board, budget=1)["budget"], 1)
        self.assertEqual(post(board, budget=10000000)["budget"], 10000000)

    def test_what_is_missing_is_named_in_the_order_the_form_asks(self):
        board = self.board()
        data = {}
        for field, start in (("title", "Please say what needs doing"), ("description", "Please describe the job"),
                             ("area", "Please say where the job is"), ("budget", "Please give a budget"),
                             ("contact", "Please say how to reach you")):
            self.assertTrue(self.refused(400, board.create_job, dict(data), "c", ANU).startswith(start), field)
            data[field] = a_post()[field]
        self.assertEqual(board.create_job(data, "c", ANU)["title"], a_post()["title"])

    def test_length_limits(self):
        board = self.board()
        for field, limit in (("title", 120), ("description", 4000), ("area", 80), ("contact_name", 80)):
            self.assertIn("too long", self.refused(400, board.create_job, a_post(**{field: "x" * (limit + 1)}), "c", ANU))
            self.assertEqual(post(board, **{field: "x" * limit})[field], "x" * limit)

    def test_fields_must_be_text(self):
        board = self.board()
        for field in ("title", "description", "area", "contact_name", "contact"):
            for value in (5, ["x"], {"x": 1}, True):
                self.assertIn("must be text", self.refused(400, board.create_job, a_post(**{field: value}), "c", ANU))

    def test_the_contact_is_ten_digits_and_nothing_else(self):
        board = self.board()
        self.assertEqual(post(board, contact="9847012345")["contact"], "9847012345")
        self.assertEqual(post(board, contact="  4842345678\n")["contact"], "4842345678")
        for wrong in ("12345", "984701234", "98470123456", "98470 12345", "98470-12345", "+91 98470 12345", "+919847012345",
                      "919847012345", "09847012345", "(98470) 12345", "9847012345x", "call me", "98470 12345 or 98470 12346",
                      "ben@gmail.com", "Ben.K@Outlook.com", "ben@nowhere.example", "9847012345@gmail.com",
                      u"\u0d6f\u0d6e\u0d6a\u0d6d\u0d66\u0d67\u0d68\u0d69\u0d6a\u0d6b", SCRIPT):
            self.assertEqual(self.refused(400, board.create_job, a_post(contact=wrong), "c", ANU), CONTACT_HELP, wrong)
        self.assertEqual([job["contact"] for job in board.list_jobs()], ["4842345678", "9847012345"])

    def test_a_contact_from_before_that_rule_is_shown_as_it_was_stored(self):
        board = self.board()
        now = int(time.time())
        stored = ["anu@gmail.com", "Ben.K@Outlook.com", "+91 98470 12345", "98470 12345", "0484 234 5678",
                  "call after 6pm, ask for Anu", "anu@nowhere.example or 98470-12345", SCRIPT, ""]
        for number, contact in enumerate(stored):
            board.jobs.add_job(job_record(number + 1, now - 1000 + number, title="Old %d" % number, contact=contact))
        newest_first = list(reversed(stored))
        self.assertEqual([job["contact"] for job in board.list_jobs(ANU)], newest_first)
        self.assertEqual([board.get_job(job["id"], ANU)["contact"] for job in board.list_jobs()], newest_first)
        # Nothing stored is checked again: such a job is opened, liked and commented on like any other...
        old = board.list_jobs()[-1]
        self.assertEqual(old["contact"], "anu@gmail.com")
        self.assertTrue(board.react(old["id"], "like", "fan")[1])
        commented, _ = board.comment(old["id"], {"text": "Is this still needed?"}, "c", BEN)
        self.assertEqual((commented["contact"], commented["comment_count"]), ("anu@gmail.com", 1))
        # ...while the same contact on a new post is refused, and a new post beside the old ones is not.
        self.assertEqual(self.refused(400, board.create_job, a_post(contact="anu@gmail.com"), "c", ANU), CONTACT_HELP)
        self.assertEqual(post(board, "New")["contact"], "9847012345")
        self.assertEqual(sorted(job["contact"] for job in board.list_jobs()), sorted(["9847012345"] + stored))

    def test_the_type_of_work_is_one_of_the_categories_or_other(self):
        board = self.board()
        for category in CATEGORIES:
            self.assertEqual(post(board, category=category)["category"], category)
        for unknown in (None, "", "PLUMBING", "plumbing ", "hacking", SCRIPT, 7, ["plumbing"], {"a": 1}):
            self.assertEqual(post(board, category=unknown)["category"], "other", repr(unknown))

    def test_a_refused_post_leaves_nothing_behind(self):
        board = self.board()
        self.refused(400, board.create_job, a_post(contact="nope"), "c", ANU)
        self.refused(400, board.create_job, a_post(title=""), "c", ANU)
        self.assertEqual((board.list_jobs(), board.health()["jobs"], board.list_people()["total"]), ([], 0, 0))

    def test_a_typed_name_is_kept_and_otherwise_one_is_given(self):
        board = self.board()
        self.assertEqual(post(board, contact_name="Anu  Mathew")["contact_name"], "Anu Mathew")
        given = given_name(visitor_id(ANU))
        first, second = post(board, visitor=ANU, client="c1"), post(board, visitor=ANU, client="another-address")
        self.assertEqual((first["contact_name"], second["contact_name"]), (given, given))
        _, comment = board.comment(first["id"], {"text": "Still needed"}, "a-third-address", ANU)
        self.assertEqual(comment["name"], given)
        self.assertNotEqual(post(board, visitor=BEN)["contact_name"], given)

    def test_without_a_key_the_name_goes_with_the_address(self):
        board = self.board()
        one, again, other = post(board, visitor="", client="c1"), post(board, visitor="", client="c1"), \
            post(board, visitor="", client="c2")
        self.assertEqual(one["contact_name"], given_name("address:c1"))
        self.assertEqual(again["contact_name"], one["contact_name"])
        self.assertNotEqual(other["contact_name"], one["contact_name"])
        self.assertEqual(post(board, visitor="not a key", client="c1")["contact_name"], one["contact_name"])

    def test_a_job_from_before_these_rules_still_shows(self):
        board = self.board()
        old = job_record(1, int(time.time()) - 86400, title="Old tap", description="", area="", budget=None, contact="")
        board.jobs.add_job(old)
        shown = board.get_job(old["id"])
        self.assertEqual((shown["title"], shown["description"], shown["area"], shown["budget"], shown["contact"]),
                         ("Old tap", "", "", None, ""))
        self.assertEqual((shown["mine"], shown["resolved"], shown["comments"]), (False, 0, []))
        self.assertEqual(titles(board), ["Old tap"])
        self.assertTrue(board.react(old["id"], "like", "fan")[1])
        self.assertEqual(board.comment(old["id"], {"text": "Is this still needed?"}, "c")[0]["comment_count"], 1)
        self.assertEqual(board.list_people()["total"], 0)   # nobody is known to have posted it


# ---- words the board does not allow --------------------------------------------------

NOT_ALLOWED = "Sorry, %s has a word this board does not allow. Please put it another way."
RUDE = "shit"
OLD_AND_RUDE = dict(title="Fix this %s tap" % RUDE, description="The %s thing drips" % RUDE, area="%s Lane" % RUDE.title(),
                    contact_name="Mr %s" % RUDE.title(),
                    comments=[{"id": "old1", "created": 1650000100, "name": RUDE.upper(), "text": "What a %s job" % RUDE}])


@on_each_backend()
@needs_word_filter
class Words(object):
    """What visitors write is checked for words the board does not allow
    (validation.py): when it is posted, and never again."""

    def test_every_field_a_visitor_writes_is_checked_and_named(self):
        board = self.board()
        for field, named in (("title", "the title"), ("description", "the description"), ("area", "the area"),
                             ("contact_name", "your name")):
            for written in (RUDE, "What a %s job" % RUDE.upper(), "s h i t", "sh1t", "shiiiit"):
                said = self.refused(400, board.create_job, a_post(**{field: written}), "poster", ANU)
                self.assertEqual(said, NOT_ALLOWED % named)
                self.assertNotIn(RUDE, said.lower())
        self.assertEqual(titles(board), [])

    def test_a_comment_and_the_name_on_it_are_checked(self):
        board = self.board()
        job = post(board)
        self.assertEqual(self.refused(400, board.comment, job["id"], {"text": "you %s" % RUDE}, "c"), NOT_ALLOWED % "the comment")
        self.assertEqual(self.refused(400, board.comment, job["id"], {"text": "I can come", "name": RUDE}, "c"),
                         NOT_ALLOWED % "your name")
        self.assertEqual(board.get_job(job["id"])["comments"], [])

    def test_what_is_refused_leaves_nothing_behind_and_credits_nobody(self):
        board = self.board()
        photo = upload(board, jpeg())["file"]
        self.refused(400, board.create_job, a_post(title=RUDE, media=[photo]), "poster", ANU)
        self.assertEqual((titles(board), board.list_people()["total"]), ([], 0))
        self.assertEqual(post(board, media=[photo])["media"], [{"file": photo, "kind": "image"}])   # the photo can still be used

    def test_the_first_thing_wrong_is_the_one_named(self):
        board = self.board()
        self.assertEqual(self.refused(400, board.create_job, {"title": RUDE}, "poster"), NOT_ALLOWED % "the title")
        self.assertEqual(self.refused(400, board.create_job, {"title": "Tap", "description": RUDE}, "poster"),
                         NOT_ALLOWED % "the description")
        self.assertIn("too long", self.refused(400, board.create_job, a_post(title=(RUDE + " ") * 40), "poster"))

    def test_the_words_of_the_trades_are_posted_as_written(self):
        board = self.board()
        wanted = {"title": "Stopcock stuck, ball cock running", "area": "Kundannoor",
                  "description": "Needs a hex nipple, a flange and a knob.\nBring a wire stripper and a bastard file.\n"
                                 "Kitchen-cum-dining, flat No B 12. Not any Tom, Dick and Harry please.",
                  "contact_name": "Dick Akshita"}
        job = post(board, **wanted)
        self.assertEqual(dict((key, job[key]) for key in wanted), wanted)
        said = board.comment(job["id"], {"text": "I have a grease nipple and a cock valve.", "name": "Kunjumon"}, "c")[1]
        self.assertEqual((said["text"], said["name"]), ("I have a grease nipple and a cock valve.", "Kunjumon"))

    def test_what_was_posted_before_still_shows_as_it_was_written(self):
        board = self.board()
        old = job_record(1, int(time.time()) - 86400, **OLD_AND_RUDE)
        board.jobs.add_job(old)
        self.assertEqual(titles(board), [OLD_AND_RUDE["title"]])
        shown = board.get_job(old["id"])
        for field in ("title", "description", "area", "contact_name", "comments"):
            self.assertEqual(shown[field], OLD_AND_RUDE[field])
        # and it can still be liked, commented on and counted like any other
        self.assertTrue(board.react(old["id"], "like", "fan")[1])
        self.assertEqual(board.comment(old["id"], {"text": "Still needed?"}, "c")[0]["comment_count"], 2)
        self.refused(400, board.comment, old["id"], {"text": RUDE}, "c")      # only what is new is checked

    def test_the_names_the_board_gives_and_its_own_words_pass(self):
        for first in NAME_FIRST:
            for second in NAME_SECOND:
                self.assertIsNone(validation.problem("%s %s 42" % (first, second), "Your name"))
        for word in CATEGORIES:
            self.assertIsNone(validation.problem(word, "The title"))


@on_each_backend(REAL_BACKENDS)
@needs_word_filter
class WordsAfterARestart(object):
    def test_what_was_posted_before_is_still_there(self):
        board = self.board()
        old = job_record(1, int(time.time()) - 86400, **OLD_AND_RUDE)
        board.jobs.add_job(old)
        board = self.restarted(board)
        shown = board.get_job(old["id"])
        for field in ("title", "description", "area", "contact_name", "comments"):
            self.assertEqual(shown[field], OLD_AND_RUDE[field])
        self.assertEqual(titles(board), [OLD_AND_RUDE["title"]])


@on_each_backend()
class WithoutTheWordFilter(object):
    """The filter's package is optional. Where it is not installed the board
    takes every post, as it did before there was a filter."""

    def test_everything_is_posted(self):
        with mock.patch.object(validation, "_library", None):
            board = self.board()
            job = post(board, RUDE, description=RUDE, area=RUDE, contact_name=RUDE)
            self.assertEqual((job["title"], job["description"], job["area"], job["contact_name"]), (RUDE,) * 4)
            self.assertEqual(board.comment(job["id"], {"text": RUDE, "name": RUDE}, "c")[1]["text"], RUDE)


# ---- attachments ---------------------------------------------------------------

@on_each_backend()
class Attachments(object):
    """Photos and audio: recognised by their bytes, limited in size and number, attached once."""

    def test_an_upload_gets_a_random_name_and_says_what_it_is(self):
        board = self.board()
        body = jpeg(5000)
        one, two = upload(board, body), upload(board, body)
        self.assertTrue(MEDIA_NAME_RE.match(one["file"]))
        self.assertEqual(one, {"file": one["file"], "kind": "image", "url": "/media/" + one["file"], "size": 5000})
        self.assertNotEqual(one["file"], two["file"])   # the same bytes twice are two attachments
        self.assertEqual(upload(board, wav(3000))["kind"], "audio")

    def test_every_supported_type_is_stored_and_served_as_what_it_is(self):
        board = self.board()
        for extension, head in sorted(SAMPLES.items()):
            body = head + b"\x00\x01rest of the file" * 20
            saved = upload(board, body)
            self.assertTrue(saved["file"].endswith("." + extension))
            self.assertEqual(saved["kind"], MEDIA_TYPES[extension][1])
            self.assertEqual(read_all(board, saved["file"]), (body, MEDIA_TYPES[extension][0], len(body)))

    def test_the_bytes_come_back_exactly_also_in_pieces(self):
        board = self.board()
        body = jpeg(300 * K + 17, bytes(bytearray(range(256))))
        name = upload(board, body)["file"]
        self.assertEqual(read_all(board, name)[0], body)
        reader, _ = board.open_media(name)
        try:
            self.assertEqual(reader.size, len(body))
            self.assertEqual(reader.read(123456, 1000), body[123456:124456])
            self.assertEqual(reader.read(0, 1), body[:1])
            self.assertEqual(reader.read(len(body) - 5, 99), body[-5:])
            self.assertEqual(reader.read(len(body), 10), b"")
        finally:
            reader.close()

    def test_what_is_not_a_photo_or_audio_is_refused(self):
        board = self.board()
        for body in (b"<html><script>alert(1)</script></html>", b"<svg xmlns='http://www.w3.org/2000/svg'/>",
                     b"%PDF-1.7 ...", b"MZ\x90\x00 an executable", b"just some text", b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00"):
            self.assertIn("Only photos", self.refused(415, board.begin_upload, body[:64], len(body), "u"))
        self.assertEqual(self.refused(400, board.begin_upload, b"", 0, "u"), "That file is empty.")
        self.assertEqual(board.media.entries(), [])

    def test_the_claimed_name_and_type_do_not_matter_only_the_bytes(self):
        board = self.board()   # there is nowhere to pass a name or a type: only the first bytes and the length
        self.assertEqual(board.begin_upload(b"\x89PNG\r\n\x1a\n" + b"<script>", 5000, "u"), "png")
        self.assertEqual(board.begin_upload(b"GIF89a<script>alert(1)</script>", 5000, "u"), "gif")

    def test_size_limits_are_per_kind(self):
        board = self.board(max_image_bytes=1 * MB, max_audio_bytes=2 * MB)
        self.assertEqual(board.begin_upload(SAMPLES["jpg"], 1 * MB, "u"), "jpg")
        self.assertEqual(self.refused(413, board.begin_upload, SAMPLES["jpg"], 1 * MB + 1, "u"), "Photos can be up to 1 MB each.")
        self.assertEqual(board.begin_upload(SAMPLES["wav"], 2 * MB, "u"), "wav")
        self.assertEqual(self.refused(413, board.begin_upload, SAMPLES["wav"], 2 * MB + 1, "u"), "Audio can be up to 2 MB per clip.")
        self.assertEqual(board.settings.max_upload_bytes, 2 * MB)

    def test_a_job_carries_its_attachments_in_order_each_once(self):
        board = self.board()
        picture, clip = upload(board, jpeg())["file"], upload(board, wav())["file"]
        job = post(board, media=[picture, clip, picture])
        self.assertEqual(job["media"], [{"file": picture, "kind": "image"}, {"file": clip, "kind": "audio"}])
        self.assertEqual(board.get_job(job["id"])["media"], job["media"])
        self.assertEqual(board.jobs.attached_media(), {picture, clip})

    def test_an_attachment_cannot_be_used_by_a_second_job(self):
        board = self.board()
        picture = upload(board, jpeg())["file"]
        first = post(board, "The owner of the photo", media=[picture])
        self.assertEqual(self.refused(400, board.create_job, a_post("A thief", media=[picture]), "c2", BEN),
                         "An attachment has expired. Please add it again.")
        self.assertEqual(titles(board), ["The owner of the photo"])
        self.assertEqual(board.get_job(first["id"])["media"], [{"file": picture, "kind": "image"}])

    def test_attachments_that_do_not_exist_or_are_not_names(self):
        board = self.board()
        self.assertEqual(self.refused(400, board.create_job, a_post(media=["0123456789abcdef01234567.jpg"]), "c", ANU),
                         "An attachment has expired. Please add it again.")
        for wrong in (["../../etc/passwd"], ["0123456789abcdef01234567.svg"], ["photo.jpg"], [5], [None], [["x"]],
                      [{"file": "0123456789abcdef01234567.jpg"}]):
            self.assertEqual(self.refused(400, board.create_job, a_post(media=wrong), "c", ANU),
                             "An attachment was not recognised. Please add it again.", repr(wrong))
        for wrong in ("0123456789abcdef01234567.jpg", {"0": "x"}, 5):
            self.assertIn("at most 6 attachments", self.refused(400, board.create_job, a_post(media=wrong), "c", ANU))
        self.assertEqual(board.list_jobs(), [])

    def test_at_most_six_attachments(self):
        board = self.board()
        names = [upload(board, jpeg())["file"] for _ in range(7)]
        self.assertEqual(self.refused(400, board.create_job, a_post(media=names), "c", ANU),
                         "A job can carry at most 6 attachments.")
        self.assertEqual(len(post(board, media=names[:6])["media"]), 6)
        self.assertEqual(board.limits()["attachments"], 6)

    def test_what_is_not_there_is_not_served(self):
        board = self.board()
        name = upload(board, jpeg())["file"]
        for wrong in ("ffffffffffffffffffffffff.jpg", "../uploads/" + name, name + "/..", name.replace(".jpg", ".png"),
                      name.upper(), "", ".", "..", "/etc/passwd", name[:-4], ".tmp-" + name):
            self.assertIsNone(board.open_media(wrong), repr(wrong))

    def test_an_upload_never_attached_expires(self):
        board = self.board()
        stray, kept = upload(board, jpeg())["file"], upload(board, jpeg())["file"]
        job = post(board, media=[kept])
        board.sweep_orphans(force=True)
        self.assertTrue(board.media.exists(stray))      # an hour has not passed yet
        board.settings.orphan_age_seconds = -1          # now it has
        board.sweep_orphans(force=True)
        self.assertFalse(board.media.exists(stray))
        self.assertIsNone(board.open_media(stray))
        self.assertEqual(self.refused(400, board.create_job, a_post(media=[stray]), "c", ANU),
                         "An attachment has expired. Please add it again.")
        self.assertEqual(read_all(board, kept)[0], jpeg())   # one that belongs to a job stays, whatever its age
        self.assertEqual(board.get_job(job["id"])["media"][0]["file"], kept)

    def test_the_sweep_runs_now_and_then_not_on_every_upload(self):
        board = self.board()
        board.settings.orphan_age_seconds = -1
        stray = upload(board, jpeg())["file"]           # the board swept when it started, a moment ago
        board.sweep_orphans()
        self.assertTrue(board.media.exists(stray))
        board.settings.sweep_interval_seconds = 0
        board.sweep_orphans()
        self.assertFalse(board.media.exists(stray))

    def test_a_board_sweeps_when_it_starts(self):
        first = self.board()
        stray = upload(first, jpeg())["file"]
        self.board(orphan_age_seconds=-1)
        self.assertFalse(first.media.exists(stray))


# ---- removing ------------------------------------------------------------------

@on_each_backend()
class Removal(object):
    """Only the browser that posted a job can remove it."""

    def test_the_poster_removes_the_job_and_its_attachments_go_too(self):
        board = self.board()
        picture, clip = upload(board, jpeg())["file"], upload(board, wav())["file"]
        other = post(board, "Stays", visitor=BEN)
        job = post(board, "Goes", media=[picture, clip])
        board.comment(job["id"], {"text": "a comment that goes with it"}, "c")
        self.assertIsNone(board.remove_job(job["id"], ANU))
        self.refused(404, board.get_job, job["id"])
        self.assertEqual(titles(board), ["Stays"])
        self.assertEqual((board.open_media(picture), board.open_media(clip), board.media.entries()), (None, None, []))
        self.assertEqual(board.jobs.attached_media(), set())
        self.assertEqual(self.refused(404, board.remove_job, job["id"], ANU), "That job is no longer on the board.")
        self.assertEqual(board.get_job(other["id"])["title"], "Stays")

    def test_nobody_else_can(self):
        board = self.board()
        job = post(board, visitor=ANU)
        for visitor in (BEN, "", None, "short", ANU + "x", ANU.lower(), visitor_id(ANU), "x" * 500):
            message = self.refused(403, board.remove_job, job["id"], visitor)
            self.assertIn("Only the person who posted this job", message)
        self.assertEqual(titles(board), [job["title"]])

    def test_a_job_without_an_owner_stays_until_it_rolls_off(self):
        board = self.board()
        posted_without_a_key = post(board, visitor="")
        posted_with_a_bad_key = post(board, visitor="too short")
        for job in (posted_without_a_key, posted_with_a_bad_key):
            self.assertFalse(job["mine"])
            for visitor in ("", ANU, "too short"):
                self.assertIn("posted before removal was possible", self.refused(403, board.remove_job, job["id"], visitor))
        self.assertEqual(len(board.list_jobs()), 2)

    def test_what_is_not_a_job(self):
        board = self.board()
        for job_id in ("1700000000000-0a1b2c3d", "../../etc/passwd", "", None, 5, "1700000000000-0a1b2c3d/.."):
            self.refused(404, board.remove_job, job_id, ANU)
            self.refused(404, board.get_job, job_id)

    def test_mine_marks_the_asker_s_own_jobs_and_nothing_says_whose_the_others_are(self):
        board = self.board()
        post(board, "Anu's", visitor=ANU)
        post(board, "Ben's", visitor=BEN)
        post(board, "Nobody's", visitor="")
        self.assertEqual([(job["title"], job["mine"]) for job in board.list_jobs(ANU)],
                         [("Nobody's", False), ("Ben's", False), ("Anu's", True)])
        self.assertEqual([job["mine"] for job in board.list_jobs()], [False, False, False])
        self.assertEqual([job["mine"] for job in board.list_jobs("not a key")], [False, False, False])
        everything = json.dumps([board.list_jobs(ANU), [board.get_job(job["id"], BEN) for job in board.list_jobs()],
                                 board.list_people(ANU)])
        for secret in (ANU, BEN, visitor_id(ANU), visitor_id(BEN), "owner"):
            self.assertNotIn(secret, everything)


# ---- resolved ------------------------------------------------------------------

@on_each_backend()
class Resolved(object):
    """Resolved is a mark the poster sets and clears. Nothing is removed."""

    def test_the_poster_marks_it_resolved_and_opens_it_again(self):
        board = self.board()
        job = post(board)
        before = int(time.time())
        done = board.resolve_job(job["id"], ANU, "c")
        self.assertTrue(before <= done["resolved"] <= int(time.time()))
        self.assertTrue(done["mine"])
        self.assertNotIn("owner", done)
        self.assertEqual(board.get_job(job["id"])["resolved"], done["resolved"])
        self.assertEqual(board.list_jobs()[0]["resolved"], done["resolved"])
        again = board.resolve_job(job["id"], ANU, "c", resolved=False)
        self.assertEqual((again["resolved"], board.get_job(job["id"])["resolved"], board.list_jobs()[0]["resolved"]), (0, 0, 0))

    def test_it_changes_nothing_else(self):
        board = self.board()
        picture = upload(board, jpeg())["file"]
        job = post(board, media=[picture])
        board.react(job["id"], "like", "fan")
        board.comment(job["id"], {"text": "before"}, "c2")
        board.resolve_job(job["id"], ANU, "c")
        shown = board.get_job(job["id"], ANU)
        self.assertEqual(dict(shown, resolved=0, comments=[], comment_count=0, likes=0), dict(job, comments=[]))
        self.assertEqual((shown["likes"], [c["text"] for c in shown["comments"]]), (1, ["before"]))
        # still stored, still counted, still liked and commented on
        self.assertEqual(board.health()["jobs"], 1)
        self.assertTrue(board.react(job["id"], "dislike", "critic")[1])
        self.assertEqual(board.comment(job["id"], {"text": "after"}, "c3")[0]["comment_count"], 2)
        self.assertTrue(board.get_job(job["id"])["resolved"])
        self.assertEqual(read_all(board, picture)[0], jpeg())

    def test_doing_it_twice_is_the_same_as_once(self):
        board = self.board(resolves_per_hour=2)
        job = post(board)
        self.assertEqual(board.resolve_job(job["id"], ANU, "c", resolved=False)["resolved"], 0)   # already open
        first = board.resolve_job(job["id"], ANU, "c")
        for _ in range(5):
            self.assertEqual(board.resolve_job(job["id"], ANU, "c")["resolved"], first["resolved"])
        self.assertEqual(board.resolve_job(job["id"], ANU, "c", resolved=False)["resolved"], 0)
        for _ in range(5):   # none of the repeats used up the two changes allowed
            self.assertEqual(board.resolve_job(job["id"], ANU, "c", resolved=False)["resolved"], 0)

    def test_changes_are_rate_limited_per_address(self):
        board = self.board(resolves_per_hour=2)
        job = post(board)
        board.resolve_job(job["id"], ANU, "c")
        board.resolve_job(job["id"], ANU, "c", resolved=False)
        self.assertIn("Too many changes", self.refused(429, board.resolve_job, job["id"], ANU, "c"))
        self.assertEqual(board.get_job(job["id"])["resolved"], 0)
        self.assertTrue(board.resolve_job(job["id"], ANU, "another-address")["resolved"])

    def test_nobody_else_can(self):
        board = self.board()
        job = post(board, visitor=ANU)
        for visitor in (BEN, "", None, "short"):
            self.assertIn("can mark it resolved", self.refused(403, board.resolve_job, job["id"], visitor, "c"))
        board.resolve_job(job["id"], ANU, "c")
        for visitor in (BEN, "", None, "short"):
            self.assertIn("can reopen it", self.refused(403, board.resolve_job, job["id"], visitor, "c", False))
        self.assertTrue(board.get_job(job["id"])["resolved"])

    def test_a_job_without_an_owner_cannot_be_marked(self):
        board = self.board()
        job = post(board, visitor="")
        for visitor in ("", ANU):
            self.assertIn("cannot be marked resolved", self.refused(403, board.resolve_job, job["id"], visitor, "c"))
        self.refused(404, board.resolve_job, "1700000000000-0a1b2c3d", ANU, "c")
        self.refused(404, board.resolve_job, "nonsense", ANU, "c")

    def test_a_resolved_job_can_still_be_removed_by_its_poster(self):
        board = self.board()
        job = post(board)
        board.resolve_job(job["id"], ANU, "c")
        board.remove_job(job["id"], ANU)
        self.assertEqual(board.list_jobs(), [])


# ---- views, likes and dislikes -------------------------------------------------

@on_each_backend()
class Reactions(object):
    """Three separate counters; one vote per visitor per job per day, one view per hour."""

    def test_three_separate_counters(self):
        board = self.board()
        job = post(board)
        for number in range(4):
            board.react(job["id"], "like", "liker%d" % number)
        for number in range(3):
            board.react(job["id"], "dislike", "critic%d" % number)
        for number in range(5):
            board.react(job["id"], "view", "passer-by%d" % number)
        shown, counted = board.react(job["id"], "view", "one more")
        self.assertTrue(counted)
        self.assertEqual((shown["views"], shown["likes"], shown["dislikes"]), (6, 4, 3))   # nothing cancels anything
        self.assertEqual(board.get_job(job["id"]), dict(shown, comments=[]))
        self.assertEqual(board.list_jobs(), [shown])
        self.assertNotIn("owner", shown)

    def test_one_vote_per_visitor_per_job(self):
        board = self.board()
        job, other = post(board), post(board, "Another job")
        self.assertEqual(board.react(job["id"], "like", "c1")[1], True)
        shown, counted = board.react(job["id"], "like", "c1")
        self.assertEqual((counted, shown["likes"]), (False, 1))
        shown, counted = board.react(job["id"], "dislike", "c1")         # a like and a dislike are the same one vote
        self.assertEqual((counted, shown["likes"], shown["dislikes"]), (False, 1, 0))
        self.assertEqual(board.react(other["id"], "dislike", "c1")[1], True)   # another job is another vote
        self.assertEqual(board.react(job["id"], "dislike", "c2")[1], True)     # and so is another visitor
        self.assertEqual([(j["likes"], j["dislikes"]) for j in (board.get_job(job["id"]), board.get_job(other["id"]))],
                         [(1, 1), (0, 1)])

    def test_a_view_is_not_a_vote(self):
        board = self.board()
        job = post(board)
        self.assertEqual([board.react(job["id"], kind, "c1")[1] for kind in ("view", "like", "view", "like")],
                         [True, True, False, False])
        shown = board.get_job(job["id"])
        self.assertEqual((shown["views"], shown["likes"]), (1, 1))

    def test_a_view_counts_again_after_an_hour_and_a_vote_after_a_day(self):
        clock = helpers.Clock()
        with mock.patch.object(cache_module, "time", clock):
            board = self.board()
            job = post(board)
            self.assertEqual([board.react(job["id"], kind, "c1")[1] for kind in ("view", "like")], [True, True])
            clock.advance(3599)
            self.assertEqual([board.react(job["id"], kind, "c1")[1] for kind in ("view", "like")], [False, False])
            clock.advance(2)
            self.assertEqual([board.react(job["id"], kind, "c1")[1] for kind in ("view", "like")], [True, False])
            clock.advance(86400 - 3601 - 1)
            self.assertFalse(board.react(job["id"], "dislike", "c1")[1])
            clock.advance(2)
            self.assertTrue(board.react(job["id"], "dislike", "c1")[1])
            shown = board.get_job(job["id"])
            self.assertEqual((shown["likes"], shown["dislikes"]), (1, 1))

    def test_likes_and_dislikes_stop_one_past_the_cap(self):
        board = self.board(counter_cap=3)
        job = post(board)
        for number in range(9):
            shown, counted = board.react(job["id"], "like", "liker%d" % number)
            self.assertTrue(counted)
            self.assertEqual(shown["likes"], min(number + 1, 4))
        for number in range(6):
            shown, _ = board.react(job["id"], "dislike", "critic%d" % number)
        for number in range(8):
            shown, _ = board.react(job["id"], "view", "passer-by%d" % number)
        self.assertEqual((shown["likes"], shown["dislikes"], shown["views"]), (4, 4, 8))   # views have no cap
        self.assertEqual(board.limits()["counter_cap"], 3)

    def test_what_cannot_be_reacted_to(self):
        board = self.board()
        job = post(board)
        for kind in ("love", "", "likes", "resolve", "comments", None):
            self.assertEqual(self.refused(404, board.react, job["id"], kind, "c"), "Not found.")
        for job_id in ("1700000000000-0a1b2c3d", "nonsense", "../x"):
            self.assertEqual(self.refused(404, board.react, job_id, "like", "c"), "That job is no longer on the board.")
        self.assertEqual(board.get_job(job["id"])["likes"], 0)

    def test_reactions_are_rate_limited_per_address(self):
        board = self.board(reactions_per_hour=4)
        jobs = [post(board, "Job %d" % number) for number in range(3)]
        for job in jobs:
            board.react(job["id"], "view", "busy")
        board.react(jobs[0]["id"], "view", "busy")          # not counted, but still a click
        self.assertIn("a lot of clicking", self.refused(429, board.react, jobs[1]["id"], "like", "busy"))
        self.assertTrue(board.react(jobs[1]["id"], "like", "someone-else")[1])


# ---- comments ------------------------------------------------------------------

@on_each_backend()
class Comments(object):
    """Comments: required text, a length limit, a cap per job that drops the oldest."""

    def test_a_comment_is_added_and_comes_back(self):
        board = self.board()
        job = post(board)
        before = int(time.time())
        shown, comment = board.comment(job["id"], {"name": " Cat the  plumber ", "text": " I can come\r\ntomorrow. "}, "c", CAT)
        self.assertRegex(comment["id"], r"^[0-9a-f]{12}$")
        self.assertTrue(before <= comment["created"] <= int(time.time()))
        self.assertEqual((comment["name"], comment["text"]), ("Cat the plumber", "I can come\ntomorrow."))
        self.assertEqual(sorted(comment), ["created", "id", "name", "text"])
        self.assertEqual((shown["comments"], shown["comment_count"], shown["mine"]), ([comment], 1, False))
        self.assertEqual(board.get_job(job["id"])["comments"], [comment])
        self.assertNotIn("owner", shown)

    def test_the_list_of_jobs_carries_a_count_and_never_the_comments(self):
        board = self.board()
        job = post(board)
        for number in range(3):
            board.comment(job["id"], {"text": "comment %d" % number}, "c%d" % number)
        listed = board.list_jobs()[0]
        self.assertEqual(listed["comment_count"], 3)
        self.assertNotIn("comments", listed)
        self.assertEqual([c["text"] for c in board.get_job(job["id"])["comments"]], ["comment 0", "comment 1", "comment 2"])

    def test_a_comment_needs_words(self):
        board = self.board()
        job = post(board)
        for nothing in ({}, {"text": ""}, {"text": "   \n\t"}, {"text": None}, {"name": "Cat"}):
            self.assertEqual(self.refused(400, board.comment, job["id"], nothing, "c"), "Please write something first.")
        for wrong in ({"text": 5}, {"text": ["hi"]}, {"text": "hi", "name": 5}):
            self.assertIn("must be text", self.refused(400, board.comment, job["id"], wrong, "c"))
        self.assertEqual(board.get_job(job["id"])["comment_count"], 0)

    def test_length_limits(self):
        board = self.board()
        job = post(board)
        self.assertEqual(board.comment(job["id"], {"text": "x" * 500}, "c")[1]["text"], "x" * 500)
        self.assertIn("too long (limit 500", self.refused(400, board.comment, job["id"], {"text": "x" * 501}, "c"))
        self.assertIn("too long", self.refused(400, board.comment, job["id"], {"text": "hi", "name": "n" * 81}, "c"))
        self.assertEqual(board.limits()["comment_chars"], 500)

    def test_markup_is_kept_as_the_text_it_is(self):
        board = self.board()
        job = post(board)
        _, comment = board.comment(job["id"], {"name": "Anu <b>" + SCRIPT, "text": "I can do this\n" + SCRIPT}, "c")
        self.assertEqual((comment["name"], comment["text"]), ("Anu <b>" + SCRIPT, "I can do this\n" + SCRIPT))
        self.assertEqual(board.get_job(job["id"])["comments"], [comment])

    def test_past_the_cap_the_oldest_comment_drops_off(self):
        board = self.board(max_comments_per_job=3)
        job = post(board)
        for number in range(8):
            shown, _ = board.comment(job["id"], {"text": "comment %d" % number}, "c%d" % number)
            self.assertEqual(shown["comment_count"], min(number + 1, 3))
        self.assertEqual([c["text"] for c in shown["comments"]], ["comment 5", "comment 6", "comment 7"])
        fresh = board.get_job(job["id"])
        self.assertEqual(([c["text"] for c in fresh["comments"]], fresh["comment_count"], board.list_jobs()[0]["comment_count"]),
                         (["comment 5", "comment 6", "comment 7"], 3, 3))

    def test_a_name_is_given_when_none_is_typed(self):
        board = self.board()
        job = post(board)
        self.assertEqual(board.comment(job["id"], {"text": "hi"}, "c1", CAT)[1]["name"], given_name(visitor_id(CAT)))
        self.assertEqual(board.comment(job["id"], {"text": "hi", "name": "  "}, "c1", "")[1]["name"], given_name("address:c1"))

    def test_what_cannot_be_commented_on(self):
        board = self.board()
        for job_id in ("1700000000000-0a1b2c3d", "nonsense"):
            self.assertEqual(self.refused(404, board.comment, job_id, {"text": "hello?"}, "c"),
                             "That job is no longer on the board.")

    def test_comments_are_rate_limited_per_address(self):
        board = self.board(comments_per_hour=2)
        job = post(board)
        board.comment(job["id"], {"text": "one"}, "chatty")
        self.refused(400, board.comment, job["id"], {"text": ""}, "chatty")     # a refused one counts as a try
        self.assertIn("Too many comments", self.refused(429, board.comment, job["id"], {"text": "three"}, "chatty"))
        self.assertEqual(board.comment(job["id"], {"text": "from someone else"}, "quiet")[0]["comment_count"], 2)


# ---- rate limits on posting and uploading --------------------------------------

@on_each_backend()
class RateLimits(object):
    """Each visitor (by address) may only do so much in an hour."""

    def test_posts(self):
        clock = helpers.Clock()
        with mock.patch.object(cache_module, "time", clock):
            board = self.board(posts_per_hour=2)
            post(board, client="busy")
            self.refused(400, board.create_job, a_post(title=""), "busy", ANU)   # a refused post counts as a try
            self.assertIn("Too many posts", self.refused(429, board.create_job, a_post(), "busy", ANU))
            self.assertEqual(post(board, "From someone else", client="quiet")["title"], "From someone else")
            clock.advance(3601)
            self.assertEqual(post(board, "An hour later", client="busy")["title"], "An hour later")
        self.assertEqual(titles(board), ["An hour later", "From someone else", a_post()["title"]])

    def test_uploads(self):
        board = self.board(uploads_per_hour=2)
        upload(board, jpeg(), "busy")
        self.refused(415, board.begin_upload, b"not a photo", 11, "busy")      # a refused upload counts as a try
        self.assertIn("Too many uploads", self.refused(429, board.begin_upload, jpeg()[:64], 2000, "busy"))
        self.assertEqual(upload(board, jpeg(), "quiet")["kind"], "image")

    def test_the_defaults(self):
        settings = self.board().settings
        self.assertEqual((settings.posts_per_hour, settings.uploads_per_hour, settings.comments_per_hour,
                          settings.reactions_per_hour, settings.resolves_per_hour), (30, 120, 20, 600, 60))


# ---- ordering ------------------------------------------------------------------

@on_each_backend()
class Ordering(object):
    """Newest first, lifted by engagement; dislikes move nothing."""

    def test_without_engagement_the_newest_is_first(self):
        board = self.board()
        for title in ("first", "second", "third"):
            post(board, title)
        self.assertEqual(titles(board), ["third", "second", "first"])

    def test_likes_views_and_comments_lift_a_job_and_dislikes_do_not(self):
        board = self.board()
        for title in ("oldest", "older", "newer", "newest"):
            post(board, title)
        ids = dict((job["title"], job["id"]) for job in board.list_jobs())
        for number in range(40):
            board.react(ids["newest"], "dislike", "critic%d" % number)
        self.assertEqual(titles(board), ["newest", "newer", "older", "oldest"])
        board.react(ids["oldest"], "view", "passer-by")
        self.assertEqual(titles(board), ["oldest", "newest", "newer", "older"])
        board.react(ids["older"], "like", "fan")                       # a like outweighs a click
        self.assertEqual(titles(board), ["older", "oldest", "newest", "newer"])
        board.comment(ids["newer"], {"text": "I'll take it"}, "c")     # and a comment outweighs a like
        self.assertEqual(titles(board), ["newer", "older", "oldest", "newest"])

    def test_the_order_is_the_formula(self):
        board = self.board()
        now = int(time.time())
        records = helpers.varied_jobs(now)
        for record in records:
            board.jobs.add_job(record)
        ranking = Ranking()
        expected = sorted(records, key=lambda job: (ranking.score(job), job["id"]), reverse=True)
        self.assertEqual([job["id"] for job in board.list_jobs()], [job["id"] for job in expected])
        self.assertEqual(board.list_jobs()[-1]["id"], records[9]["id"])   # age wins in the end, whatever the clicks

    def test_jobs_posted_in_the_same_second_keep_a_steady_order(self):
        board = self.board()
        now = int(time.time())
        for number in (3, 1, 2):
            board.jobs.add_job(job_record(number, now))
        self.assertEqual([job["title"] for job in board.list_jobs()], ["Job 3", "Job 2", "Job 1"])


# ---- people --------------------------------------------------------------------

def a_busy_board(board):
    """Anu posts and likes; Ben posts; Cat comments twice and votes twice;
    someone without a key likes; seven passers-by open Anu's job."""
    anu = post(board, "Fix tap", client="c1", visitor=ANU, contact_name="Anu")
    ben = post(board, "Paint gate", client="c2", visitor=BEN, contact="9847054321")
    post(board, "Nobody's job", client="c3", visitor="")
    board.comment(anu["id"], {"text": "I can do it", "name": "Cat the plumber"}, "c4", CAT)
    board.comment(anu["id"], {"text": "tomorrow?"}, "c4", CAT)
    board.react(anu["id"], "like", "c4", CAT)
    board.react(ben["id"], "dislike", "c4", CAT)
    board.react(ben["id"], "like", "c1", ANU)
    board.react(anu["id"], "like", "c9", "")
    for number in range(7):
        board.react(anu["id"], "view", "passer-by%d" % number, "")
    return anu, ben


def rows(listing):
    return [(p["rank"], p["name"], p["score"], p["posts"], p["comments"], p["likes"], p["dislikes"], p["views"])
            for p in listing["people"]]


@on_each_backend()
class People(object):
    """Who is active: counted per browser key, scored, and listed by name only."""

    BEN_NAME = given_name(visitor_id(BEN))

    def test_nobody_yet(self):
        self.assertEqual(self.board().list_people(ANU), {"people": [], "you": None, "total": 0})

    def test_what_people_did_is_counted_and_scored(self):
        board = self.board()
        a_busy_board(board)
        self.assertEqual(rows(board.list_people()), [
            (1, "Anu", 10 + 2 + 15, 1, 0, 1, 0, 7),              # a post, a like given, 7 views of her post
            (2, "Cat the plumber", 8 + 2 + 2, 0, 2, 1, 1, 0),    # two comments, a like and a dislike given
            (3, self.BEN_NAME, 10, 1, 0, 0, 0, 0),               # a post nobody has opened
        ])
        self.assertEqual(board.list_people()["total"], 3)        # a job without an owner makes nobody

    def test_only_names_and_numbers_are_sent(self):
        board = self.board()
        a_busy_board(board)
        listing = board.list_people(CAT)
        for person in listing["people"] + [listing["you"]]:
            self.assertEqual(sorted(person), ["comments", "dislikes", "likes", "name", "posts", "rank", "score", "seen",
                                              "views", "you"])
        sent = json.dumps(listing)
        for secret in (ANU, BEN, CAT, visitor_id(ANU), visitor_id(BEN), visitor_id(CAT)):
            self.assertNotIn(secret, sent)

    def test_the_asker_is_marked(self):
        board = self.board()
        a_busy_board(board)
        listing = board.list_people(CAT)
        self.assertEqual([person["you"] for person in listing["people"]], [False, True, False])
        self.assertEqual((listing["you"]["name"], listing["you"]["rank"], listing["you"]["you"]), ("Cat the plumber", 2, True))
        self.assertEqual(listing["you"], listing["people"][1])
        for stranger in ("Z" * 32, "", "not a key", None):
            listing = board.list_people(stranger)
            self.assertIsNone(listing["you"])
            self.assertEqual([person["you"] for person in listing["people"]], [False, False, False])

    def test_a_typed_name_is_kept_and_a_given_one_made_up_again(self):
        board = self.board()
        anu, _ = a_busy_board(board)
        board.comment(anu["id"], {"text": "thanks"}, "c1", ANU)                        # no name typed this time
        board.comment(anu["id"], {"text": "see you", "name": "Catherine"}, "c4", CAT)  # a new one typed
        names = [person["name"] for person in board.list_people()["people"]]
        self.assertEqual(sorted(names), sorted(["Anu", "Catherine", self.BEN_NAME]))

    def test_a_vote_counts_for_the_voter_once_per_job(self):
        board = self.board(counter_cap=1)
        anu, ben = a_busy_board(board)
        self.assertFalse(board.react(anu["id"], "like", "c4", CAT)[1])
        self.assertFalse(board.react(anu["id"], "dislike", "c4", CAT)[1])
        cat = board.list_people(CAT)["you"]
        self.assertEqual((cat["likes"], cat["dislikes"]), (1, 1))
        # Anu's job is already at "1+" likes; a later like still counts for whoever gave it
        self.assertEqual(board.get_job(anu["id"])["likes"], 2)
        shown, counted = board.react(anu["id"], "like", "c2", BEN)
        self.assertEqual((counted, shown["likes"], board.list_people(BEN)["you"]["likes"]), (True, 2, 1))

    def test_refused_actions_credit_nobody(self):
        board = self.board()
        anu, _ = a_busy_board(board)
        before = rows(board.list_people())
        self.refused(400, board.create_job, a_post(contact="nope"), "c1", ANU)
        self.refused(400, board.comment, anu["id"], {"text": ""}, "c4", CAT)
        self.refused(404, board.react, anu["id"], "love", "c2", BEN)
        self.refused(403, board.remove_job, anu["id"], BEN)
        self.assertEqual(rows(board.list_people()), before)

    def test_a_removed_post_still_counts_as_made_but_its_views_are_gone(self):
        board = self.board()
        anu, _ = a_busy_board(board)
        board.remove_job(anu["id"], ANU)
        you = board.list_people(ANU)["you"]
        self.assertEqual((you["posts"], you["views"], you["score"]), (1, 0, 12))

    def test_only_so_many_are_shown_but_the_asker_always_learns_their_place(self):
        board = self.board(people_shown=2)
        a_busy_board(board)
        listing = board.list_people(BEN)
        self.assertEqual(([person["name"] for person in listing["people"]], listing["total"]), (["Anu", "Cat the plumber"], 3))
        self.assertEqual((listing["you"]["rank"], listing["you"]["name"]), (3, self.BEN_NAME))

    def test_equal_scores_put_the_most_recently_seen_first(self):
        board = self.board()
        now = int(time.time())
        for number, key in ((1, ANU), (2, BEN), (3, CAT)):
            board.jobs.add_job(job_record(number, now - 1000 + number, owner=visitor_id(key), contact_name="Poster %d" % number))
        self.assertEqual([(p["rank"], p["name"], p["score"]) for p in board.list_people()["people"]],
                         [(1, "Poster 3", 10), (2, "Poster 2", 10), (3, "Poster 1", 10)])

    def test_without_a_record_of_people_they_are_known_by_their_jobs(self):
        board = self.board(people=False)
        self.assertIsNone(board.profiles)
        a_busy_board(board)
        self.assertEqual(rows(board.list_people()), [
            (1, "Anu", 10 + 15, 1, 0, 0, 0, 7),
            (2, self.BEN_NAME, 10, 1, 0, 0, 0, 0),
        ])
        self.assertEqual(board.list_people(BEN)["you"]["rank"], 2)
        self.assertIsNone(board.list_people(CAT)["you"])
        board.close()   # and closing a board without one works

    def test_a_record_that_cannot_be_written_never_fails_the_action(self):
        board = self.board()

        def broken(changes):
            raise RuntimeError("the record of people is broken")
        board.profiles.add_activity = broken
        job = post(board)
        self.assertTrue(board.react(job["id"], "like", "c", BEN)[1])
        self.assertEqual(board.comment(job["id"], {"text": "hi"}, "c", CAT)[0]["comment_count"], 1)
        self.assertIn("could not note activity", self.logged())

    def test_only_so_many_people_are_remembered_and_the_most_active_stay(self):
        board = self.board(max_profiles=5, people_shown=3)
        anu, _ = a_busy_board(board)
        for number in range(40):
            board.comment(anu["id"], {"text": "hello %d" % number}, "x%d" % number, "one-time-visitor-%02d" % number + "x" * 10)
        board.profiles.refresh()
        remembered = board.profiles.all_profiles()
        self.assertEqual(len(remembered), 5)
        self.assertEqual(sorted(p["name"] for p in remembered if p["name"]), ["Anu", "Cat the plumber"])
        listing = board.list_people()
        self.assertEqual([p["name"] for p in listing["people"]], ["Anu", "Cat the plumber", self.BEN_NAME])
        # Ben only posted, which counts for as much as one comment, and among
        # equals the longest idle is forgotten first. So if the clock's second
        # turned between his post and the passers-by, his record is not one of
        # the five kept. He is listed all the same, by his job: everyone
        # listed is someone remembered or someone with a job on the board.
        posters = set(job["owner"] for job in board.jobs.list_jobs() if job.get("owner"))
        self.assertEqual(listing["total"], len(set(p["id"] for p in remembered) | posters))
        self.assertIn(listing["total"], (5, 6))


# ---- rollover and the storage budget -------------------------------------------

@on_each_backend()
class Rollover(object):
    """The board is a fixed budget: the oldest jobs roll off to make room."""

    def with_photo(self, board, title, nbytes=300 * K, count=1, **fields):
        names = [upload(board, jpeg(nbytes), "uploader-" + title)["file"] for _ in range(count)]
        return post(board, title, media=names, **fields)

    def stored(self, board):
        return dict((name, size) for name, size, _ in board.media.entries())

    def test_past_the_job_limit_the_oldest_job_goes(self):
        board = self.board(max_jobs=3)
        first = post(board, "job 1")
        for number in (2, 3, 4, 5):
            post(board, "job %d" % number)
            self.assertLessEqual(board.health()["jobs"], 3)
        self.assertEqual(titles(board), ["job 5", "job 4", "job 3"])
        self.refused(404, board.get_job, first["id"])
        self.assertIn("job limit of 3 reached", self.logged())

    def test_age_decides_not_how_well_liked_a_job_is(self):
        board = self.board(max_jobs=2)
        loved = post(board, "old and loved")
        for number in range(20):
            board.react(loved["id"], "like", "fan%d" % number)
        post(board, "newer")
        self.assertEqual(titles(board), ["old and loved", "newer"])   # first on the board...
        post(board, "newest")
        self.assertEqual(titles(board), ["newest", "newer"])          # ...and first off it

    def test_a_job_that_rolls_off_takes_its_attachments_and_comments_along(self):
        board = self.board(max_jobs=2)
        first = self.with_photo(board, "job 1", count=2)
        board.comment(first["id"], {"text": "gone with the job"}, "c")
        second = self.with_photo(board, "job 2")
        third = self.with_photo(board, "job 3")
        self.assertEqual(titles(board), ["job 3", "job 2"])
        kept = set(item["file"] for job in (second, third) for item in job["media"])
        self.assertEqual(set(self.stored(board)), kept)
        self.assertEqual(board.jobs.attached_media(), kept)
        for item in first["media"]:
            self.assertIsNone(board.open_media(item["file"]))

    def test_past_the_storage_budget_the_oldest_jobs_with_attachments_go(self):
        board = self.board(max_data_bytes=1000 * K)
        post(board, "words only, oldest of all")
        for number in (1, 2, 3):
            self.with_photo(board, "photo %d" % number)
        self.assertEqual(sum(self.stored(board).values()), 900 * K)
        self.with_photo(board, "photo 4")
        self.assertEqual(titles(board), ["photo 4", "photo 3", "photo 2", "words only, oldest of all"])
        self.assertEqual(sum(self.stored(board).values()), 900 * K)
        self.assertIn("attachment storage of 0 MB is full", self.logged())
        self.with_photo(board, "two photos", count=2)       # needs 600 K: two more must go
        self.assertEqual(titles(board), ["two photos", "photo 4", "words only, oldest of all"])
        self.assertEqual(sum(self.stored(board).values()), 900 * K)
        self.assertEqual(set(self.stored(board)), board.jobs.attached_media())

    def test_a_post_without_attachments_pushes_nothing_off_a_full_budget(self):
        board = self.board(max_data_bytes=600 * K)
        self.with_photo(board, "photo 1")
        self.with_photo(board, "photo 2")
        post(board, "words only")
        self.assertEqual(titles(board), ["words only", "photo 2", "photo 1"])

    def test_stray_uploads_have_a_budget_of_their_own_and_never_push_jobs_off(self):
        board = self.board(settings=TightSettings(max_data_bytes=1000 * K, uploads_per_hour=10000))
        jobs = [self.with_photo(board, "photo %d" % number) for number in (1, 2, 3)]
        attached = board.jobs.attached_media()
        last = None
        for number in range(12):
            last = upload(board, jpeg(150 * K), "flood")["file"]
            strays = dict((name, size) for name, size in self.stored(board).items() if name not in attached)
            self.assertLessEqual(sum(strays.values()), 700 * K)
            self.assertIn(last, strays)
        self.assertEqual(len(strays), 4)                               # 4 x 150 K fit in 700 K, a fifth does not
        self.assertEqual(titles(board), ["photo 3", "photo 2", "photo 1"])
        self.assertEqual(board.jobs.attached_media(), attached)
        for job in jobs:
            self.assertEqual(read_all(board, job["media"][0]["file"])[0], jpeg(300 * K))
        # a stray can still become a job's attachment, and is then no longer a stray
        self.assertEqual(post(board, "late", media=[last])["media"][0]["file"], last)

    def test_an_upload_larger_than_the_whole_stray_budget_is_refused(self):
        board = self.board(settings=TightSettings())
        self.assertEqual(self.refused(507, board.begin_upload, SAMPLES["jpg"], 700 * K + 1, "u"),
                         "The board has no space for that attachment.")
        self.assertEqual(board.begin_upload(SAMPLES["jpg"], 700 * K, "u"), "jpg")

    def test_the_budgets_in_settings(self):
        settings = Settings()
        self.assertEqual((settings.max_jobs, settings.max_data_bytes // MB, settings.max_pending_bytes // MB), (500, 1024, 100))


# ---- about the board -----------------------------------------------------------

@on_each_backend()
class AboutTheBoard(object):
    """limits(), health() and about(), on every backend."""

    def test_limits(self):
        board = self.board(max_image_bytes=2 * MB, max_audio_bytes=3 * MB)
        self.assertEqual(board.limits(), {"image_mb": 2, "audio_mb": 3, "attachments": 6, "comment_chars": 500,
                                          "counter_cap": 100, "email_providers": []})
        json.dumps(board.limits())

    def test_the_list_of_email_providers_is_still_sent_and_is_empty(self):
        # Pages opened before contacts became phone numbers only read
        # limits.email_providers, so the field stays; no provider is accepted.
        self.assertEqual(self.board().limits()["email_providers"], [])

    def test_health(self):
        board = self.board(max_jobs=7, max_data_bytes=64 * MB)
        self.assertEqual(board.health(), {"ok": True, "jobs": 0, "storage": self.KIND, "max_jobs": 7, "max_data_mb": 64})
        post(board)
        self.assertEqual(board.health()["jobs"], 1)

    def test_about_without_a_file(self):
        for board in (self.board(), self.board(about_file=self.path("no-such-file.json"))):
            self.assertEqual(board.about(), {"commit": "", "updated": 0, "repo": "", "contributors": [], "limits": board.limits()})


@on_each_backend(("file",))
class TheAboutFile(object):
    """about.json, written by the updater on a machine set up with deploy/
    (and, with no contributors, by wsgi.py on Vercel): the running version
    and the contributors' names. It has nothing to do with the backend."""

    def about_board(self, content):
        path = self.path("about.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content if isinstance(content, str) else json.dumps(content))
        return self.board(about_file=path)

    def test_about_as_the_updater_writes_it(self):
        board = self.about_board({"commit": "0123456789abcdef0123456789abcdef01234567", "updated": 1700000000,
                                  "repo": "https://github.com/someone/handyman-kochi",
                                  "contributors": [{"name": "Anu", "commits": 12}, {"name": "Ben", "commits": 1}]})
        self.assertEqual(board.about(), {"commit": "0123456789abcdef0123456789abcdef01234567", "updated": 1700000000,
                                         "repo": "https://github.com/someone/handyman-kochi",
                                         "contributors": [{"name": "Anu", "commits": 12}, {"name": "Ben", "commits": 1}],
                                         "limits": board.limits()})

    def test_contributor_names_are_untrusted_text(self):
        board = self.about_board({
            "commit": "0123abc<script>alert(1)</script>", "updated": "1700000000",
            "repo": "javascript:alert(1)",
            "contributors": [{"name": SCRIPT, "commits": "3"}, {"name": "  Two\r\nlines\x00 "}, {"name": ""},
                             {"name": None, "commits": 9}, {"commits": 4}] + [{"name": "n%d" % n} for n in range(300)]})
        about = board.about()
        self.assertEqual(about["commit"], "0123abccae1c")       # only what a commit id is made of
        self.assertEqual(about["updated"], 1700000000)
        self.assertEqual(about["repo"], "")
        self.assertEqual(about["contributors"][:3], [{"name": SCRIPT, "commits": 3}, {"name": "Two lines", "commits": 0},
                                                     {"name": "n0", "commits": 0}])
        self.assertEqual(len(about["contributors"]), 200 - 3)    # the first 200 entries, less the three without a name
        for repo in ("http://github.com/a/b", "https://github.com/a/b/c", "https://github.com.evil.example/a/b",
                     "https://evil.example/github.com/a/b", "https://github.com/a/b?x=<script>", "https://github.com/a/b\n\n"):
            self.assertEqual(self.about_board({"repo": repo}).about()["repo"], "", repr(repo))

    def test_a_damaged_about_file_is_the_same_as_none(self):
        for content in ("", "not json", "[1, 2]", "null", '"text"', '{"contributors": "nobody"}', '{"contributors": [1]}',
                        '{"contributors": [{"name": 5}]}', '{"contributors": [{"name": "x", "commits": "many"}]}',
                        '{"updated": "yesterday"}', '{"contributors": [{"name": "%s"}]}' % ("x" * 61), '{"updated": NaN}'):
            board = self.about_board(content)
            self.assertEqual(board.about(), {"commit": "", "updated": 0, "repo": "", "contributors": [],
                                             "limits": board.limits()}, content)

    def test_the_repository_address_ends_where_it_should(self):
        # BUG, harmless (board.Board.about): the pattern for the repository
        # address ends in "$", which also matches before one trailing newline,
        # so "https://github.com/a/b\n" is sent out with the newline in it.
        # Expected: "" (not a repository address). See also the same slip in
        # MEDIA_NAME_RE, JOB_ID_RE and VISITOR_KEY_RE (test_board_rules.py).
        self.assertEqual(self.about_board({"repo": "https://github.com/a/b\n"}).about()["repo"], "")

    def test_a_number_too_large_in_the_about_file_is_the_same_as_none(self):
        # BUG, minor (board.Board.about): Python's json module reads 1e999 (and
        # Infinity) as float infinity, and int(inf) raises OverflowError, which
        # about() does not catch (it catches OSError, ValueError, TypeError,
        # AttributeError and BoardError). GET /api/about would then fail with
        # an unhandled exception instead of answering with empty details.
        # Input: about.json = {"updated": 1e999}. Expected: the defaults, as
        # for any other damaged file. Actual: OverflowError.
        # The file is written by deploy/update.sh, not by visitors.
        board = self.about_board('{"updated": 1e999, "contributors": [{"name": "x", "commits": 1e999}]}')
        self.assertEqual(board.about()["updated"], 0)


# ---- what is kept when the site stops and starts again --------------------------

@on_each_backend(REAL_BACKENDS)
class Restart(object):
    """Stopping the site and starting it again loses nothing."""

    def test_everything_is_still_there(self):
        board = self.board(counter_cap=3)
        picture, clip = jpeg(40 * K, b"photo"), wav(30 * K)
        names = [upload(board, picture)["file"], upload(board, clip)["file"]]
        anu, ben = a_busy_board(board)
        full = post(board, "With attachments \u0d15\u0d4a\u0d1a\u0d4d\u0d1a\u0d3f", media=names, description="Two\nlines",
                    budget=1234, category="painting", area="Fort Kochi", contact_name="Anu", visitor=ANU)
        for number in range(6):
            board.react(full["id"], "like", "fan%d" % number)
        board.resolve_job(ben["id"], BEN, "c2")
        before = [board.get_job(job["id"], ANU) for job in board.list_jobs()]
        people = board.list_people(CAT)

        board = self.restarted(board, counter_cap=3)
        self.assertEqual([board.get_job(job["id"], ANU) for job in board.list_jobs()], before)
        self.assertEqual(board.list_people(CAT), people)
        shown = board.get_job(full["id"])
        self.assertEqual((shown["likes"], shown["media"]), (4, [{"file": names[0], "kind": "image"}, {"file": names[1], "kind": "audio"}]))
        self.assertEqual(read_all(board, names[0]), (picture, "image/jpeg", len(picture)))
        self.assertEqual(read_all(board, names[1]), (clip, "audio/wav", len(clip)))
        self.assertTrue(board.get_job(ben["id"])["resolved"])
        self.assertEqual([c["text"] for c in board.get_job(anu["id"])["comments"]], ["I can do it", "tomorrow?"])

    def test_the_poster_is_still_the_poster(self):
        board = self.board()
        job = post(board, visitor=ANU)
        board.resolve_job(job["id"], ANU, "c")
        board = self.restarted(board)
        self.assertEqual([j["mine"] for j in board.list_jobs(ANU)], [True])
        self.refused(403, board.remove_job, job["id"], BEN)
        self.assertEqual(board.resolve_job(job["id"], ANU, "c", resolved=False)["resolved"], 0)
        board = self.restarted(board)
        self.assertEqual(board.get_job(job["id"])["resolved"], 0)
        board.remove_job(job["id"], ANU)
        board = self.restarted(board)
        self.assertEqual(board.list_jobs(), [])

    def test_a_capped_counter_stays_capped(self):
        board = self.board(counter_cap=2)
        job = post(board)
        for number in range(5):
            board.react(job["id"], "like", "fan%d" % number)
        board = self.restarted(board, counter_cap=2)
        self.assertEqual(board.get_job(job["id"])["likes"], 3)
        board.react(job["id"], "like", "a new fan")
        board = self.restarted(board, counter_cap=2)
        self.assertEqual(board.get_job(job["id"])["likes"], 3)

    def test_a_restart_forgets_who_voted_but_not_the_votes(self):
        # Votes are remembered in the cache (the in-memory one here), which a
        # restart empties: the count is kept, "this visitor voted" is not.
        board = self.board()
        job = post(board)
        board.react(job["id"], "like", "c1")
        board = self.restarted(board)
        shown, counted = board.react(job["id"], "like", "c1")
        self.assertEqual((counted, shown["likes"]), (True, 2))

    def test_rollover_still_works_on_what_was_there_before(self):
        board = self.board(max_jobs=3)
        for number in (1, 2, 3):
            post(board, "job %d" % number, media=[upload(board, jpeg())["file"]])
        board = self.restarted(board, max_jobs=3)
        post(board, "job 4")
        self.assertEqual(titles(board), ["job 4", "job 3", "job 2"])
        self.assertEqual(len(board.media.entries()), 2)

    def test_nothing_is_written_outside_the_data_folder(self):
        board = self.board()
        post(board, media=[upload(board, jpeg())["file"]])
        board.close()
        self.assertEqual(os.listdir(self.tmp), ["data"])


if __name__ == "__main__":
    unittest.main()
