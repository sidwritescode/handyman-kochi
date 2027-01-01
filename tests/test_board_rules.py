"""The rules in board.py that need no board: cleaning what visitors type,
recognising files, who a visitor is, what is sent out, and the two formulas
(Ranking for jobs, Standing for people)."""

import math
import unittest

import helpers
from helpers import SAMPLES, SCRIPT

from handyman_kochi import board
from handyman_kochi.board import (BoardError, CATEGORIES, EMAIL_PROVIDERS, JOB_ID_RE, MB, MEDIA_NAME_RE, MEDIA_TYPES, Ranking, Settings,
                   Standing, clean_budget, clean_contact, clean_text, comment_count, given_name, public, sniff,
                   visitor_id)


class Refusals(unittest.TestCase):
    def refused(self, call, *args, **kwargs):
        with self.assertRaises(BoardError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.status, 400)
        return caught.exception.message


class CleanText(Refusals):
    def test_nothing_is_an_empty_string(self):
        self.assertEqual(clean_text(None, 10, "It"), "")
        self.assertEqual(clean_text("", 10, "It"), "")
        self.assertEqual(clean_text("   \t ", 10, "It"), "")

    def test_only_text_is_accepted(self):
        for value in (5, 5.5, True, ["a"], {"a": 1}, b"bytes"):
            self.assertIn("must be text", self.refused(clean_text, value, 10, "The title"))

    def test_one_line_collapses_whitespace_and_control_characters(self):
        self.assertEqual(clean_text("  a   b \t c  ", 20, "It"), "a b c")
        self.assertEqual(clean_text("a\x00b\x07c\x1fd", 20, "It"), "a b c d")
        self.assertEqual(clean_text("line one\r\nline two\rthree\nfour", 40, "It"), "line one line two three four")

    def test_several_lines_keep_their_breaks(self):
        self.assertEqual(clean_text("a\r\nb\rc\nd", 20, "It", True), "a\nb\nc\nd")
        self.assertEqual(clean_text("a\tb", 20, "It", True), "a\tb")
        self.assertEqual(clean_text("a\x00b\x1bc", 20, "It", True), "abc")
        self.assertEqual(clean_text("\n\n  hello \n\n", 20, "It", True), "hello")

    def test_a_run_of_blank_lines_is_cut_to_two(self):
        self.assertEqual(clean_text("a\n\n\n\n\n\n\nb", 20, "It", True), "a\n\n\nb")
        self.assertEqual(clean_text("a\n\n\nb", 20, "It", True), "a\n\n\nb")

    def test_the_limit_counts_what_is_kept(self):
        self.assertEqual(clean_text("x" * 10, 10, "It"), "x" * 10)
        self.assertEqual(clean_text(" " * 200 + "x", 5, "It"), "x")
        message = self.refused(clean_text, "x" * 11, 10, "The title")
        self.assertIn("The title is too long", message)
        self.assertIn("10", message)

    def test_markup_and_other_scripts_are_left_as_they_are(self):
        for text in (SCRIPT, "<img src=x onerror=alert(1)>", "' OR 1=1 --", "\u0d15\u0d4a\u0d1a\u0d4d\u0d1a\u0d3f \U0001f527", "a & b < c"):
            self.assertEqual(clean_text(text, 200, "It"), text)
            self.assertEqual(clean_text(text, 200, "It", True), text)


class CleanBudget(Refusals):
    MOST = 10000000

    def test_no_budget(self):
        for value in (None, "", 0, "0", -5, "-5", 0.4, "0.5"):
            self.assertIsNone(clean_budget(value, self.MOST), repr(value))

    def test_whole_rupees(self):
        for value, kept in ((250, 250), ("250", 250), (250.9, 250), ("250.9", 250), (" 300 ", 300), ("1e3", 1000),
                            (self.MOST, self.MOST), (1, 1)):
            self.assertEqual(clean_budget(value, self.MOST), kept, repr(value))

    def test_not_a_number(self):
        for value in ("abc", "12 rupees", "1,500", True, False, [], [5], {}, "nan", "inf", "1e400", float("inf")):
            self.assertEqual(self.refused(clean_budget, value, self.MOST), "Budget must be a number.", repr(value))

    def test_too_large(self):
        self.assertEqual(self.refused(clean_budget, self.MOST + 1, self.MOST), "Budget is too large.")
        self.assertEqual(self.refused(clean_budget, "99999999999", self.MOST), "Budget is too large.")


class CleanContact(Refusals):
    def test_ten_digits_are_kept_as_they_are(self):
        for typed in ("9847012345", "6000000000", "4842345678", "0000000000", "0984701234"):
            self.assertEqual(clean_contact(typed), typed)

    def test_the_space_around_them_is_dropped(self):
        for typed in (" 9847012345", "9847012345 ", "   9847012345   ", "\t9847012345\n", "\r\n9847012345", u"\u00a09847012345\u00a0"):
            self.assertEqual(clean_contact(typed), "9847012345", repr(typed))

    def test_a_contact_is_required(self):
        for nothing in (None, "", "   ", "\n"):
            self.assertEqual(self.refused(clean_contact, nothing), "Please say how to reach you: a 10-digit phone number.")

    def test_a_number_written_any_other_way_is_refused(self):
        # All of these were accepted, and cut down to their ten digits, before
        # contacts became digits only. The page does that now; the board does not.
        for typed in ("98470 12345", "98470-12345", "98470.12345", "(98470) 12345", "984 701 2345", "+91 98470 12345",
                      "+91-98470-12345", "+919847012345", "919847012345", "91 98470 12345", "09847012345", "0 98470 12345",
                      "(0484) 234 5678", "9847012345.", "9847012345,", "98470\n12345", "9 8 4 7 0 1 2 3 4 5"):
            self.assertEqual(self.refused(clean_contact, typed), board.CONTACT_HELP, typed)

    def test_more_or_fewer_than_ten_digits_are_refused(self):
        for typed in ("1", "12345", "984701234", "98470123456", "984701234567", "9" * 20, "9" * 120):
            self.assertEqual(self.refused(clean_contact, typed), board.CONTACT_HELP, typed)

    def test_a_country_code_is_not_counted_among_the_ten_digits(self):
        # "+91 98470 123" is +91 followed by eight digits. Its digits number
        # ten, and it was once kept as "9198470123".
        for typed in ("+91 98470 123", "+9198470123", "+9847012345", "+1 9847012345", "+44 20 7946 0958", "0091 98470 12345"):
            self.assertEqual(self.refused(clean_contact, typed), board.CONTACT_HELP, typed)

    def test_anything_that_is_not_a_digit_is_refused(self):
        for typed in ("call me", "98470 12345 or 98470 12346", "9847012345x", "x9847012345", "98470x12345", "phone: 9847012345",
                      "98470+12345", "wa.me/919847012345", "@anu", "------", "9847O12345", "984701234S", "-9847012345",
                      "9847012345-", "98470123.5", "9.847012e9", "0x24ABCDEF", "1e10", SCRIPT, "9847012345" + SCRIPT):
            self.assertEqual(self.refused(clean_contact, typed), board.CONTACT_HELP, typed)

    def test_digits_of_other_scripts_are_not_the_ten_digits(self):
        for typed in (u"\u0d6f\u0d6e\u0d6a\u0d6d\u0d66\u0d67\u0d68\u0d69\u0d6a\u0d6b",        # Malayalam
                      u"\u096f\u096e\u096a\u096d\u0966\u0967\u0968\u0969\u096a\u096b",        # Devanagari
                      u"\uff19\uff18\uff14\uff17\uff10\uff11\uff12\uff13\uff14\uff15",        # full width
                      u"984701234\u0665", u"98470\u200b12345", u"\u00b2" * 10):
            self.assertEqual(self.refused(clean_contact, typed), board.CONTACT_HELP, repr(typed))

    def test_an_email_address_is_refused_whoever_provides_it(self):
        for typed in ("anu@gmail.com", "Anu.K+jobs@Gmail.COM", "a@yahoo.co.in", "anu_k-2@outlook.com", "anu@hotmail.com",
                      "anu@icloud.com", "anu@proton.me", "anu@rediffmail.com", "anu@zoho.com", "anu@nowhere.example",
                      "9847012345@gmail.com", "mailto:anu@gmail.com", "<anu@gmail.com>", "anu@gmail.com, 9847012345",
                      "9847012345 anu@gmail.com", "anu@", "@gmail.com"):
            self.assertEqual(self.refused(clean_contact, typed), board.CONTACT_HELP, typed)

    def test_the_refusal_says_what_is_wanted(self):
        for wanted in ("10-digit phone number", "digits only", "no spaces", "+91", "no email"):
            self.assertIn(wanted, board.CONTACT_HELP)
        self.assertNotRegex(board.CONTACT_HELP, r"(?i)gmail|yahoo|outlook|provider")

    def test_no_email_provider_is_listed_any_more(self):
        # The name stays for limits(), which pages already open still read.
        self.assertEqual(tuple(EMAIL_PROVIDERS), ())

    def test_too_long_or_not_text(self):
        self.assertIn("too long", self.refused(clean_contact, "9" * 121))
        for value in (9847012345, 9847012345.0, ["9847012345"], {"phone": "9847012345"}, True, b"9847012345"):
            self.assertIn("must be text", self.refused(clean_contact, value))


class Sniff(unittest.TestCase):
    def test_every_supported_type_is_recognised_by_its_bytes(self):
        self.assertEqual(sorted(SAMPLES), sorted(MEDIA_TYPES))   # a sample for each type the board serves
        for extension, head in SAMPLES.items():
            self.assertEqual(sniff(head), extension)

    def test_variants(self):
        self.assertEqual(sniff(b"GIF87a..."), "gif")
        self.assertEqual(sniff(b"\xff\xfb\x90\x00"), "mp3")       # MPEG audio frame without an ID3 tag
        self.assertEqual(sniff(b"\xff\xf3\x90\x00"), "mp3")
        self.assertEqual(sniff(b"\xff\xf9\x50\x80"), "aac")       # ADTS, MPEG-2
        self.assertEqual(sniff(b"\x00\x00\x00\x18ftypmp42\x00\x00"), "m4a")
        self.assertEqual(sniff(b"\x00\x00\x00\x18ftypisom\x00\x00"), "m4a")

    def test_what_a_browser_could_run_or_cannot_show_is_not_recognised(self):
        for head in (b"", b"\xff", b"\xff\x00", b"<html><script>", b"<?xml version", b"<svg xmlns=", b"%PDF-1.7",
                     b"MZ\x90\x00", b"PK\x03\x04", b"#!/bin/sh\n", b"plain text", b"RIFF\x00\x00\x00\x00AVI LIST",
                     b"\x00\x00\x00\x18ftypheic\x00\x00", b"\x00\x00\x00\x18ftypavif\x00\x00",
                     b"\x00\x00\x00\x18ftypmif1\x00\x00", b"GIF90a", b" \xff\xd8\xff"):
            self.assertIsNone(sniff(head), repr(head))

    def test_no_type_a_browser_could_run_is_served(self):
        for extension, (content_type, kind) in MEDIA_TYPES.items():
            self.assertIn(kind, ("image", "audio"))
            self.assertTrue(content_type.startswith(kind + "/"), content_type)
            self.assertNotIn(extension, ("svg", "html", "htm", "pdf", "js", "xml"))
            self.assertNotIn("svg", content_type)


class NamesAndIds(unittest.TestCase):
    """The patterns that stand between what a visitor sends and a file name or a row."""

    def test_names(self):
        for name in ("0123456789abcdef01234567.jpg", "ffffffffffffffffffffffff.webm", "000000000000000000000000.m4a"):
            self.assertTrue(MEDIA_NAME_RE.match(name), name)
        for name in ("", "x.jpg", "0123456789abcdef01234567.svg", "0123456789abcdef01234567.html",
                     "0123456789ABCDEF01234567.jpg", "0123456789abcdef0123456.jpg", "0123456789abcdef012345678.jpg",
                     "../0123456789abcdef01234567.jpg", "0123456789abcdef01234567.jpg/..", "0123456789abcdef01234567",
                     "0123456789abcdef01234567.jpg\n\n", "0123456789abcdef01234567.jpg.exe", ".tmp-0123456789abcdef01234567.jpg"):
            self.assertFalse(MEDIA_NAME_RE.match(name), repr(name))

    def test_job_ids(self):
        self.assertTrue(JOB_ID_RE.match("1700000000000-0a1b2c3d"))
        for job_id in ("", "1700000000000-0A1B2C3D", "170000000000-0a1b2c3d", "1700000000000-0a1b2c3", "../../etc/passwd",
                       "1700000000000-0a1b2c3d/..", "1700000000000-0a1b2c3d\n\n", "1700000000000_0a1b2c3d", "%2e%2e"):
            self.assertFalse(JOB_ID_RE.match(job_id), repr(job_id))

    # BUG, harmless today (board.MEDIA_NAME_RE, JOB_ID_RE, VISITOR_KEY_RE; the
    # same holds for JOB_PATH_RE in server.py): the patterns end in "$", which
    # in Python also matches just before one trailing newline. So
    # "<24 hex>.jpg\n", "<id>\n" and "<key>\n" pass the validation that is
    # meant to be the only gate between visitor input and a file name.
    # Nothing can be reached with it (no such file or row exists, and a
    # newline cannot arrive in a URL path or a header), but the patterns
    # should end in "\Z" (or be used with fullmatch). Expected: no match.

    def test_an_attachment_name_ends_where_it_should(self):
        self.assertFalse(MEDIA_NAME_RE.match("0123456789abcdef01234567.jpg\n"))

    def test_a_job_id_ends_where_it_should(self):
        self.assertFalse(JOB_ID_RE.match("1700000000000-0a1b2c3d\n"))

    def test_a_visitor_key_ends_where_it_should(self):
        self.assertEqual(visitor_id("a" * 20 + "\n"), "")


class Visitors(unittest.TestCase):
    def test_the_key_is_stored_only_as_a_hash(self):
        who = visitor_id(helpers.ANU)
        self.assertRegex(who, r"^[0-9a-f]{64}$")
        self.assertNotIn(helpers.ANU, who)
        self.assertEqual(who, visitor_id(helpers.ANU))
        self.assertNotEqual(who, visitor_id(helpers.BEN))

    def test_what_is_not_a_key_is_nobody(self):
        self.assertEqual(len(visitor_id("a" * 20)), 64)
        self.assertEqual(len(visitor_id("aZ0_-" * 25 + "abc")), 64)   # 128 characters
        for key in ("", None, "a" * 19, "a" * 129, "has a space in the key here", "semi;colon;semi;colon;semi",
                    "\u0d15" * 30, b"a" * 30, 12345678901234567890, ["a" * 30], "a" * 20 + "\n\n", "<script>" * 4):
            self.assertEqual(visitor_id(key), "", repr(key))

    def test_a_given_name_is_always_the_same_for_the_same_visitor(self):
        who = visitor_id(helpers.ANU)
        name = given_name(who)
        self.assertEqual(name, given_name(who))
        first, second, number = name.split(" ")
        self.assertIn(first, board.NAME_FIRST)
        self.assertIn(second, board.NAME_SECOND)
        self.assertTrue(10 <= int(number) <= 99)

    def test_given_names_differ_between_visitors(self):
        names = set(given_name(visitor_id("visitor-key-number-%04d" % number)) for number in range(200))
        self.assertGreater(len(names), 150)   # 23040 possible names: a few may coincide, most do not


class Public(unittest.TestCase):
    OLD = {"id": "1700000000000-0a1b2c3d", "created": 1700000000, "title": "Old tap", "media": []}

    def test_a_job_from_before_engagement_gets_defaults(self):
        out = public(self.OLD)
        self.assertEqual((out["views"], out["likes"], out["dislikes"], out["comment_count"], out["resolved"], out["mine"]),
                         (0, 0, 0, 0, 0, False))
        self.assertNotIn("comments", out)
        self.assertEqual(public(self.OLD, with_comments=True)["comments"], [])

    def test_owner_and_delete_hash_are_never_sent(self):
        job = dict(self.OLD, owner=visitor_id(helpers.ANU), delete_hash="abc123", comments=[{"id": "1", "text": "hi"}])
        for out in (public(job), public(job, with_comments=True), public(job, viewer=job["owner"]),
                    public(job, viewer="someone else")):
            self.assertNotIn("owner", out)
            self.assertNotIn("delete_hash", out)
            self.assertNotIn(job["owner"], repr(out))
        self.assertEqual(public(job, with_comments=True)["comments"], job["comments"])

    def test_mine_only_for_the_poster(self):
        owner = visitor_id(helpers.ANU)
        self.assertTrue(public(dict(self.OLD, owner=owner), viewer=owner)["mine"])
        self.assertFalse(public(dict(self.OLD, owner=owner), viewer=visitor_id(helpers.BEN))["mine"])
        self.assertFalse(public(dict(self.OLD, owner=owner))["mine"])
        self.assertFalse(public(dict(self.OLD, owner=""), viewer="")["mine"])    # nobody's job, asked by nobody
        self.assertFalse(public(self.OLD, viewer=owner)["mine"])

    def test_counts(self):
        self.assertEqual(comment_count({"comments": [1, 2, 3]}), 3)
        self.assertEqual(comment_count({"comment_count": 7}), 7)
        self.assertEqual(comment_count({"comment_count": 7, "comments": [1]}), 7)   # a count wins: the list may be partial
        self.assertEqual(comment_count({"comments": None}), 0)
        self.assertEqual(public(dict(self.OLD, resolved=None))["resolved"], 0)
        self.assertEqual(public(dict(self.OLD, resolved=1700000500))["resolved"], 1700000500)


class RankingFormula(unittest.TestCase):
    NOW = 1700000000

    def job(self, **fields):
        return dict({"id": "x", "created": self.NOW}, **fields)

    def test_without_engagement_only_age_counts(self):
        ranking = Ranking()
        self.assertEqual(ranking.score(self.job()), self.NOW)
        self.assertEqual(ranking.score({"id": "old"}), 0)   # a record without a time sorts last, and does not fail

    def test_engagement_is_clicks_plus_3_likes_plus_5_comments(self):
        ranking = Ranking()
        self.assertEqual(ranking.engagement(self.job(views=4, likes=2, comment_count=1)), 4 + 6 + 5)
        self.assertEqual(ranking.engagement(self.job(comments=[{}, {}])), 10)
        self.assertEqual(ranking.engagement(self.job()), 0)

    def test_each_doubling_is_worth_six_hours(self):
        ranking = Ranking()
        self.assertAlmostEqual(ranking.score(self.job(views=1)) - self.NOW, 6 * 3600)
        self.assertAlmostEqual(ranking.score(self.job(views=3)) - self.NOW, 12 * 3600)
        self.assertAlmostEqual(ranking.score(self.job(likes=1)) - self.NOW, 12 * 3600)          # 3 = two doublings
        self.assertAlmostEqual(ranking.score(self.job(views=7)) - self.NOW, 18 * 3600)
        self.assertAlmostEqual(Ranking(hours_per_doubling=1).score(self.job(views=1)) - self.NOW, 3600)

    def test_dislikes_never_move_a_job(self):
        ranking = Ranking()
        self.assertEqual(ranking.score(self.job(dislikes=500)), ranking.score(self.job()))
        self.assertEqual(ranking.score(self.job(likes=3, dislikes=101)), ranking.score(self.job(likes=3)))

    def test_recency_wins_in_the_end(self):
        ranking = Ranking()
        loved = self.job(views=100000, likes=101, comment_count=100)   # about as engaged as a job can get
        lift_hours = (ranking.score(loved) - self.NOW) / 3600.0
        self.assertLess(lift_hours, 24 * 5)
        newer = self.job(created=self.NOW + 5 * 86400)
        self.assertGreater(ranking.score(newer), ranking.score(loved))
        # and clicks alone buy very little: a thousand times the clicks, ten doublings
        self.assertAlmostEqual(ranking.score(self.job(views=1023)) - self.NOW, 60 * 3600)


class StandingFormula(unittest.TestCase):
    def person(self, **fields):
        return dict({"posts": 0, "comments": 0, "likes": 0, "dislikes": 0, "views": 0}, **fields)

    def test_weights(self):
        standing = Standing()
        self.assertEqual(standing.score(self.person()), 0)
        self.assertEqual(standing.score(self.person(posts=1)), 10)
        self.assertEqual(standing.score(self.person(comments=1)), 4)
        self.assertEqual(standing.score(self.person(likes=1)), 2)
        self.assertEqual(standing.score(self.person(dislikes=1)), 2)    # taking part, either way
        self.assertEqual(standing.score(self.person(posts=2, comments=3, likes=4, dislikes=1)), 20 + 12 + 10)

    def test_views_count_by_their_size_only(self):
        standing = Standing()
        self.assertEqual(standing.score(self.person(views=1)), 5)
        self.assertEqual(standing.score(self.person(views=7)), 15)
        self.assertEqual(standing.score(self.person(views=1023)), 50)
        self.assertEqual(standing.score(self.person(views=1000000)), int(round(5 * math.log(1000001, 2))))
        self.assertLess(standing.score(self.person(views=1000000)), standing.score(self.person(posts=11)))

    def test_it_is_a_whole_number(self):
        self.assertIsInstance(Standing().score(self.person(views=2)), int)


class TheSettings(unittest.TestCase):
    def test_defaults(self):
        settings = Settings()
        self.assertEqual((settings.max_image_bytes, settings.max_audio_bytes, settings.max_data_bytes, settings.max_jobs),
                         (5 * MB, 5 * MB, 1024 * MB, 500))
        self.assertEqual((settings.max_media_per_job, settings.max_comments_per_job, settings.max_comment_chars,
                          settings.counter_cap), (6, 100, 500, 100))
        self.assertEqual((settings.posts_per_hour, settings.uploads_per_hour, settings.comments_per_hour), (30, 120, 20))
        self.assertEqual((settings.max_profiles, settings.people_shown), (2000, 50))

    def test_an_unknown_setting_is_a_mistake(self):
        with self.assertRaises(TypeError):
            Settings(max_job=5)

    def test_derived_limits(self):
        self.assertEqual(Settings(max_image_bytes=2 * MB, max_audio_bytes=7 * MB).max_upload_bytes, 7 * MB)
        self.assertEqual(Settings().max_pending_bytes, 100 * MB)
        self.assertEqual(Settings(max_image_bytes=50 * MB).max_pending_bytes, 300 * MB)

    def test_from_the_environment(self):
        settings = Settings.from_env({"HANDYMAN_MAX_IMAGE_MB": "2", "HANDYMAN_MAX_AUDIO_MB": "3",
                                      "HANDYMAN_MAX_DATA_MB": "64", "HANDYMAN_MAX_JOBS": "7"})
        self.assertEqual((settings.max_image_bytes, settings.max_audio_bytes, settings.max_data_bytes, settings.max_jobs),
                         (2 * MB, 3 * MB, 64 * MB, 7))
        self.assertEqual(Settings.from_env({}).max_jobs, 500)
        self.assertEqual(Settings.from_env({"HANDYMAN_MAX_JOBS": "0"}).max_jobs, 1)   # never a board that keeps nothing

    def test_categories(self):
        self.assertIn("other", CATEGORIES)
        self.assertEqual(len(set(CATEGORIES)), len(CATEGORIES))


if __name__ == "__main__":
    unittest.main()
