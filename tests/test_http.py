"""End to end: the real server.py in a process of its own, on a free local
port with a throwaway data folder, spoken to over HTTP.

Most groups of tests share one running server (started once per class), and
each test is a visitor of its own (see `self.client`), so their rate limits
and votes do not meet. Groups that depend on the backend run on both.
"""

import json
import os
import re
import signal
import socket
import sqlite3
import subprocess
import unittest

import helpers
from helpers import ANU, BEN, CAT, HEALTH, K, ROOT, SCRIPT, OwnSiteCase, SiteCase, a_post, jpeg, needs_word_filter, photo, until, wav

from handyman_kochi.board import CONTACT_HELP, MEDIA_TYPES, given_name, visitor_id

NO_SUCH_JOB = "1700000000000-0a1b2c3d"


def on_backends(kinds=("file", "sqlite")):
    def make(group):
        for kind in kinds:
            name = "%s_on_%s" % (group.__name__, kind)
            globals()[name] = type(name, (group, SiteCase), {"STORAGE": kind, "__doc__": group.__doc__})
        return group
    return make


# ---- a whole visit -------------------------------------------------------------

@on_backends()
class Journey(object):
    """Upload a photo and a voice note, post, list, open, view, like, comment, resolve, reopen, remove."""

    def test_a_whole_visit(self):
        picture, clip = photo(40 * K), wav(60 * K)

        # attach a photo and a voice note
        first = self.upload(picture)
        second = self.upload(clip)
        self.assertEqual((first["kind"], first["size"], first["url"]), ("image", len(picture), "/media/" + first["file"]))
        self.assertEqual((second["kind"], second["size"]), ("audio", len(clip)))
        self.assertTrue(first["file"].endswith(".jpg") and second["file"].endswith(".wav"))
        self.assertEqual(self.get(first["url"]).body, picture)          # a preview before posting

        # post
        reply = self.post("/api/jobs", {"title": "Kitchen tap is leaking", "description": "Drips all night.\nSince Monday.",
                                        "category": "plumbing", "area": "Kaloor", "budget": "750", "contact_name": "Anu",
                                        "contact": "9847012345", "media": [first["file"], second["file"]]}, visitor=ANU)
        self.assertEqual(reply.status, 201)
        self.assertEqual(sorted(reply.json()), ["delete_token", "job", "name"])
        self.assertEqual((reply.json()["delete_token"], reply.json()["name"]), ("", "Anu"))
        job = reply.json()["job"]
        self.assertEqual(sorted(job), ["area", "budget", "category", "comment_count", "contact", "contact_name", "created",
                                       "description", "dislikes", "id", "likes", "media", "mine", "resolved", "title", "views"])
        self.assertEqual((job["title"], job["description"], job["category"], job["area"], job["budget"], job["contact"], job["mine"]),
                         ("Kitchen tap is leaking", "Drips all night.\nSince Monday.", "plumbing", "Kaloor", 750, "9847012345", True))
        self.assertEqual(job["media"], [{"file": first["file"], "kind": "image"}, {"file": second["file"], "kind": "audio"}])
        path = "/api/jobs/" + job["id"]

        # it is on the board, for its poster and for everyone else
        self.assertEqual(self.listed(job["id"], visitor=ANU), [job])
        self.assertEqual(self.listed(job["id"], visitor=BEN), [dict(job, mine=False)])
        self.assertEqual(self.listed(job["id"]), [dict(job, mine=False)])

        # someone opens it: the job with its comments, and a view is counted
        opened = self.get(path, visitor=BEN, client="ben.test")
        self.assertEqual((opened.status, opened.json()), (200, {"job": dict(job, mine=False, comments=[])}))
        viewed = self.post(path + "/view", visitor=BEN, client="ben.test")
        self.assertEqual((viewed.status, sorted(viewed.json()), viewed.json()["counted"], viewed.json()["job"]["views"]),
                         (200, ["counted", "job"], True, 1))
        self.assertEqual(self.post(path + "/view", visitor=BEN, client="ben.test").json()["counted"], False)
        self.assertEqual(self.get(first["url"]).body, picture)
        self.assertEqual(self.get(second["url"]).body, clip)

        # likes and a dislike
        liked = self.post(path + "/like", visitor=BEN, client="ben.test").json()
        self.assertEqual((liked["counted"], liked["job"]["likes"], liked["job"]["dislikes"]), (True, 1, 0))
        again = self.post(path + "/dislike", visitor=BEN, client="ben.test").json()
        self.assertEqual((again["counted"], again["job"]["likes"], again["job"]["dislikes"]), (False, 1, 0))
        disliked = self.post(path + "/dislike", visitor=CAT, client="cat.test").json()
        self.assertEqual((disliked["counted"], disliked["job"]["likes"], disliked["job"]["dislikes"]), (True, 1, 1))

        # a comment
        said = self.post(path + "/comments", {"name": "Cat the plumber", "text": "I can come tomorrow."}, visitor=CAT, client="cat.test")
        self.assertEqual((said.status, sorted(said.json())), (201, ["comment", "job"]))
        comment = said.json()["comment"]
        self.assertEqual((sorted(comment), comment["name"], comment["text"]),
                         (["created", "id", "name", "text"], "Cat the plumber", "I can come tomorrow."))
        self.assertEqual((said.json()["job"]["comments"], said.json()["job"]["comment_count"]), ([comment], 1))
        now = self.listed(job["id"])[0]
        self.assertEqual((now["views"], now["likes"], now["dislikes"], now["comment_count"]), (1, 1, 1, 1))
        self.assertNotIn("comments", now)                    # the list carries only the count
        self.assertEqual(self.get(path).json()["job"]["comments"], [comment])

        # only its poster marks it resolved, and opens it again
        self.assert_error(self.post(path + "/resolve", visitor=BEN, client="ben.test"), 403)
        self.assert_error(self.post(path + "/resolve"), 403)
        done = self.post(path + "/resolve", visitor=ANU)
        self.assertEqual((done.status, list(done.json())), (200, ["job"]))
        self.assertGreater(done.json()["job"]["resolved"], 0)
        self.assertEqual(self.post(path + "/resolve", visitor=ANU).json()["job"]["resolved"], done.json()["job"]["resolved"])
        self.assertEqual(self.listed(job["id"])[0]["resolved"], done.json()["job"]["resolved"])    # still listed
        self.assert_error(self.post(path + "/reopen", visitor=BEN, client="ben.test"), 403)
        self.assertEqual(self.post(path + "/reopen", visitor=ANU).json()["job"]["resolved"], 0)
        self.assertEqual(self.get(path).json()["job"]["resolved"], 0)

        # the people who took part
        people = self.get("/api/people", visitor=CAT).json()
        self.assertEqual(sorted(people), ["people", "total", "you"])
        self.assertEqual((people["you"]["name"], people["you"]["comments"], people["you"]["dislikes"], people["you"]["you"]),
                         ("Cat the plumber", 1, 1, True))
        anu = [person for person in people["people"] if person["name"] == "Anu"][0]
        self.assertEqual((anu["posts"], anu["views"], anu["you"]), (1, 1, False))

        # only its poster removes it; its attachments go with it
        self.assert_error(self.delete(path, visitor=BEN, client="ben.test"), 403)
        self.assert_error(self.delete(path), 403)
        self.assertEqual(len(self.listed(job["id"])), 1)
        removed = self.delete(path, visitor=ANU)
        self.assertEqual((removed.status, removed.json()), (200, {"ok": True}))
        self.assertEqual(self.listed(job["id"]), [])
        self.assert_error(self.get(path), 404, "That job is no longer on the board.")
        self.assert_error(self.delete(path, visitor=ANU), 404, "That job is no longer on the board.")
        self.assert_error(self.get(first["url"]), 404)
        self.assert_error(self.get(second["url"]), 404)
        self.assert_error(self.post(path + "/like"), 404)
        self.assert_error(self.post(path + "/comments", {"text": "too late"}), 404)


# ---- every route ---------------------------------------------------------------

@on_backends()
class Api(object):
    """Every route and method: status codes and the shape of what comes back."""

    def test_json_replies_are_utf8_never_cached_and_never_sniffed(self):
        job = self.new_job("\u0d1f\u0d3e\u0d2a\u0d4d\u0d2a\u0d4d \u0d1a\u0d4b\u0d7c\u0d1a\u0d4d\u0d1a \U0001f527")
        for reply in (self.get("/api/jobs"), self.get("/api/jobs/" + job["id"]), self.get("/api/people"),
                      self.get("/api/health"), self.get("/api/about"), self.get("/api/nothing")):
            self.assertEqual(reply.header("Content-Type"), "application/json; charset=utf-8")
            self.assertEqual(reply.header("Cache-Control"), "no-store")
            self.assertEqual(reply.header("X-Content-Type-Options"), "nosniff")
            self.assertEqual(int(reply.header("Content-Length")), len(reply.body))
            reply.json()
        self.assertIn("\u0d1f\u0d3e\u0d2a\u0d4d\u0d2a\u0d4d".encode("utf-8"), self.get("/api/jobs/" + job["id"]).body)

    def test_the_list(self):
        mine, theirs = self.new_job("Mine"), self.new_job("Theirs", visitor=BEN)
        reply = self.get("/api/jobs", visitor=ANU)
        self.assertEqual((reply.status, list(reply.json())), (200, ["jobs"]))
        by_id = dict((job["id"], job) for job in reply.json()["jobs"])
        self.assertEqual((by_id[mine["id"]], by_id[theirs["id"]]["mine"]), (mine, False))
        for job in reply.json()["jobs"]:
            self.assertNotIn("owner", job)
            self.assertNotIn("comments", job)
        self.assertEqual(self.get("/api/jobs?sort=new&x=<script>").status, 200)      # a query changes nothing

    def test_one_job(self):
        job = self.new_job()
        reply = self.get("/api/jobs/" + job["id"], visitor=ANU)
        self.assertEqual((reply.status, reply.json()), (200, {"job": dict(job, comments=[])}))
        self.assert_error(self.get("/api/jobs/" + NO_SUCH_JOB), 404, "That job is no longer on the board.")
        for wrong in ("/api/jobs/nonsense", "/api/jobs/" + job["id"] + "x", "/api/jobs/" + job["id"] + "/", "/api/jobs/",
                      "/api/jobs/" + job["id"] + "/like", "/api/jobs/" + job["id"] + "/comments",
                      "/api/jobs/" + job["id"] + "/resolve", "/api/jobs/" + job["id"][:-1] + "G", "/api/jobs/..%2f..%2fetc%2fpasswd"):
            self.assert_error(self.get(wrong), 404, "Not found.")

    def test_posting_needs_all_five(self):
        said = {"title": "Please say what needs doing.",
                "description": "Please describe the job: what is wrong, and anything a handyman should know.",
                "area": "Please say where the job is: the area or locality.",
                "budget": "Please give a budget in rupees, even a rough one.",
                "contact": "Please say how to reach you: a 10-digit phone number."}
        for field, message in said.items():
            for nothing in (None, "", "  "):
                if field == "budget" and nothing:
                    continue
                self.assert_error(self.post("/api/jobs", a_post(**{field: nothing}), visitor=ANU), 400, message)
        self.assert_error(self.post("/api/jobs", {}, visitor=ANU), 400, said["title"])
        self.assert_error(self.post("/api/jobs", a_post(budget=0), visitor=ANU), 400, said["budget"])
        self.assert_error(self.post("/api/jobs", a_post(budget="lots"), visitor=ANU), 400, "Budget must be a number.")
        self.assert_error(self.post("/api/jobs", a_post(contact="ring me"), visitor=ANU), 400, CONTACT_HELP)
        self.assertIn("too long", self.assert_error(self.post("/api/jobs", a_post(title="x" * 121), visitor=ANU), 400))
        self.assertIn("must be text", self.assert_error(self.post("/api/jobs", a_post(title=["x"]), visitor=ANU), 400))
        self.assert_error(self.post("/api/jobs", a_post(media=["0123456789abcdef01234567.jpg"]), visitor=ANU), 400,
                          "An attachment has expired. Please add it again.")
        self.assert_error(self.post("/api/jobs", a_post(media=["../../etc/passwd"]), visitor=ANU), 400,
                          "An attachment was not recognised. Please add it again.")

    def test_a_contact_must_be_ten_digits_and_nothing_else(self):
        before = len(self.get("/api/jobs").json()["jobs"])
        for wrong in ("98470 12345", "98470-12345", "+91 98470 12345", "+919847012345", "919847012345", "09847012345",
                      "(98470) 12345", "984701234", "98470123456", "9847012345x", "nine eight four seven", "anu@gmail.com",
                      "Anu.K@Outlook.com", "anu@nowhere.example", "9847012345@gmail.com",
                      u"\u0d6f\u0d6e\u0d6a\u0d6d\u0d66\u0d67\u0d68\u0d69\u0d6a\u0d6b"):
            said = self.assert_error(self.post("/api/jobs", a_post(contact=wrong), visitor=ANU), 400, CONTACT_HELP)
            self.assertIn("10-digit phone number, digits only", said)
        for not_text in (9847012345, ["9847012345"], {"phone": "9847012345"}):
            self.assertIn("must be text", self.assert_error(self.post("/api/jobs", a_post(contact=not_text), visitor=ANU), 400))
        self.assertEqual(len(self.get("/api/jobs").json()["jobs"]), before)       # a refused post leaves nothing behind
        for right, kept in (("9847012345", "9847012345"), (" 4842345678 ", "4842345678")):
            reply = self.post("/api/jobs", a_post(contact=right), visitor=ANU)
            self.assertEqual((reply.status, reply.json()["job"]["contact"]), (201, kept), reply.body)
            self.assertEqual(self.get("/api/jobs/" + reply.json()["job"]["id"]).json()["job"]["contact"], kept)

    @needs_word_filter
    def test_words_the_board_does_not_allow(self):
        said = "Sorry, %s has a word this board does not allow. Please put it another way."
        for field, named in (("title", "the title"), ("description", "the description"), ("area", "the area"),
                             ("contact_name", "your name")):
            for written in ("shit", "What a SHIT job", "s.h.i.t", "sh1t", "shiiiit"):
                self.assert_error(self.post("/api/jobs", a_post(**{field: written}), visitor=ANU), 400, said % named)
        job = self.new_job("Stopcock stuck, ball cock running", description="Needs a hex nipple and a flange.\nFlat No B 12.",
                           area="Kundannoor", contact_name="Akshita")
        self.assertEqual((job["title"], job["area"], job["contact_name"]), ("Stopcock stuck, ball cock running", "Kundannoor", "Akshita"))
        path = "/api/jobs/%s/comments" % job["id"]
        self.assert_error(self.post(path, {"text": "you shit"}), 400, said % "the comment")
        self.assert_error(self.post(path, {"text": "I can come", "name": "shit"}), 400, said % "your name")
        self.assertEqual(self.post(path, {"text": "I have a grease nipple."}).status, 201)
        shown = self.get("/api/jobs/" + job["id"]).json()["job"]
        self.assertEqual([comment["text"] for comment in shown["comments"]], ["I have a grease nipple."])
        written = ("shit", "What a SHIT job", "s.h.i.t", "sh1t", "shiiiit")      # nothing that was refused is on the board
        for one in self.get("/api/jobs").json()["jobs"]:
            for field in ("title", "description", "area", "contact_name"):
                self.assertNotIn(one[field], written)

    def test_a_name_is_given_when_none_is_typed(self):
        reply = self.post("/api/jobs", a_post(), visitor=CAT)
        self.assertEqual((reply.json()["name"], reply.json()["job"]["contact_name"]), (given_name(visitor_id(CAT)),) * 2)
        reply = self.post("/api/jobs", a_post())
        self.assertEqual(reply.json()["name"], given_name("address:" + self.client))

    def test_reactions(self):
        job = self.new_job()
        path = "/api/jobs/" + job["id"]
        for kind, field in (("view", "views"), ("like", "likes")):
            reply = self.post(path + "/" + kind)
            self.assertEqual((reply.status, sorted(reply.json()), reply.json()["counted"], reply.json()["job"][field]),
                             (200, ["counted", "job"], True, 1))
            self.assertEqual(reply.json()["job"]["id"], job["id"])
            self.assertNotIn("comments", reply.json()["job"])
        self.assertEqual(self.post(path + "/dislike").json()["counted"], False)     # the vote was the like
        self.assertEqual(self.post(path + "/dislike", client="someone-else.test").json()["job"]["dislikes"], 1)
        for wrong in ("/love", "/views", "/LIKE", "/like/", "/like/again"):
            self.assert_error(self.post(path + wrong), 404, "Not found.")
        self.assert_error(self.post("/api/jobs/" + NO_SUCH_JOB + "/like"), 404, "That job is no longer on the board.")
        self.assert_error(self.post("/api/jobs/nonsense/like"), 404, "Not found.")
        after = self.get(path).json()["job"]
        self.assertEqual((after["views"], after["likes"], after["dislikes"]), (1, 1, 1))

    def test_comments(self):
        job = self.new_job()
        path = "/api/jobs/" + job["id"] + "/comments"
        reply = self.post(path, {"text": "Is it still needed?"}, visitor=BEN)
        self.assertEqual((reply.status, reply.json()["comment"]["name"], reply.json()["job"]["comment_count"]),
                         (201, given_name(visitor_id(BEN)), 1))
        self.assert_error(self.post(path, {"text": "  "}), 400, "Please write something first.")
        self.assert_error(self.post(path, {}), 400, "Please write something first.")
        self.assertIn("too long (limit 500", self.assert_error(self.post(path, {"text": "x" * 501}), 400))
        self.assertIn("must be text", self.assert_error(self.post(path, {"text": {"a": 1}}), 400))
        self.assert_error(self.post("/api/jobs/" + NO_SUCH_JOB + "/comments", {"text": "hello?"}), 404,
                          "That job is no longer on the board.")
        self.assertEqual(self.get("/api/jobs/" + job["id"]).json()["job"]["comment_count"], 1)

    def test_resolve_and_reopen(self):
        job = self.new_job()
        path = "/api/jobs/" + job["id"]
        for action in ("/resolve", "/reopen"):
            for visitor in (BEN, None, "short"):
                self.assertIn("Only the person who posted this job", self.assert_error(self.post(path + action, visitor=visitor), 403))
            self.assert_error(self.post("/api/jobs/" + NO_SUCH_JOB + action, visitor=ANU), 404, "That job is no longer on the board.")
        done = self.post(path + "/resolve", visitor=ANU).json()["job"]
        self.assertEqual((done["id"], done["mine"], done["resolved"] > 0), (job["id"], True, True))
        self.assertEqual(self.post(path + "/reopen", visitor=ANU).json()["job"]["resolved"], 0)
        nobody = self.new_job("Posted without a key", visitor=None)
        self.assertIn("cannot be marked resolved", self.assert_error(self.post("/api/jobs/" + nobody["id"] + "/resolve", visitor=ANU), 403))

    def test_removing(self):
        job = self.new_job()
        path = "/api/jobs/" + job["id"]
        for visitor in (BEN, None, "short", visitor_id(ANU)):
            self.assertIn("Only the person who posted this job", self.assert_error(self.delete(path, visitor=visitor), 403))
        for wrong in ("/api/jobs", "/api/jobs/", "/api/jobs/nonsense", path + "/comments", path + "/like", "/", "/api/people",
                      "/media/0123456789abcdef01234567.jpg"):
            self.assert_error(self.delete(wrong, visitor=ANU), 404, "Not found.")
        self.assertEqual(len(self.listed(job["id"])), 1)
        self.assertEqual(self.delete(path, visitor=ANU).json(), {"ok": True})
        nobody = self.new_job("Posted without a key", visitor=None)
        self.assertIn("posted before removal was possible", self.assert_error(self.delete("/api/jobs/" + nobody["id"], visitor=ANU), 403))

    def test_the_visitor_s_key_is_never_sent_back_nor_what_is_stored_of_it(self):
        job = self.new_job(visitor=ANU)
        path = "/api/jobs/" + job["id"]
        replies = [self.post("/api/jobs", a_post(), visitor=ANU), self.get("/api/jobs", visitor=ANU), self.get(path, visitor=ANU),
                   self.post(path + "/like", visitor=ANU), self.post(path + "/comments", {"text": "mine"}, visitor=ANU),
                   self.post(path + "/resolve", visitor=ANU), self.post(path + "/reopen", visitor=ANU),
                   self.get("/api/people", visitor=ANU), self.get("/api/health", visitor=ANU), self.get("/api/about", visitor=ANU)]
        for reply in replies:
            self.assertLess(reply.status, 300)
            text = reply.body.decode("utf-8") + repr(reply.headers)
            for secret in (ANU, visitor_id(ANU), '"owner"', "delete_hash"):
                self.assertNotIn(secret, text)

    def test_what_is_not_a_key_is_nobody(self):
        for not_a_key in ("short", "has spaces in it, and is long enough", SCRIPT * 3, "x" * 200):
            job = self.post("/api/jobs", a_post(), visitor=not_a_key).json()["job"]
            self.assertFalse(job["mine"])
            self.assertFalse(self.listed(job["id"], visitor=not_a_key)[0]["mine"])
            self.assert_error(self.delete("/api/jobs/" + job["id"], visitor=not_a_key), 403)

    def test_markup_in_every_field_comes_back_as_the_text_it_is(self):
        tricky = SCRIPT + "<img src=x onerror=alert(1)>\"'&<!--"
        job = self.new_job(tricky, description=tricky + "\n" + tricky, area=tricky, contact_name=tricky, category=tricky)
        path = "/api/jobs/" + job["id"]
        said = self.post(path + "/comments", {"name": tricky, "text": tricky + "\n" + tricky}).json()["comment"]
        for shown in (self.get(path).json()["job"], self.listed(job["id"])[0]):
            self.assertEqual((shown["title"], shown["description"], shown["area"], shown["contact_name"], shown["category"]),
                             (tricky, tricky + "\n" + tricky, tricky, tricky, "other"))
        self.assertEqual(self.get(path).json()["job"]["comments"], [said])
        self.assertEqual((said["name"], said["text"]), (tricky, tricky + "\n" + tricky))
        names = [person["name"] for person in self.get("/api/people").json()["people"]]
        self.assertIn(tricky, names)
        # and whatever carries it is JSON, which no browser will run
        for reply in (self.get(path), self.get("/api/jobs"), self.get("/api/people")):
            self.assertEqual((reply.header("Content-Type"), reply.header("X-Content-Type-Options")),
                             ("application/json; charset=utf-8", "nosniff"))
        self.assert_error(self.post("/api/jobs", a_post(contact=SCRIPT)), 400)

    def test_people(self):
        self.new_job(visitor=BEN, contact_name="Ben")
        reply = self.get("/api/people", visitor=BEN)
        self.assertEqual((reply.status, sorted(reply.json())), (200, ["people", "total", "you"]))
        people = reply.json()
        self.assertEqual(people["you"]["name"], "Ben")
        self.assertGreaterEqual(people["total"], len(people["people"]))
        for person in people["people"]:
            self.assertEqual(sorted(person), ["comments", "dislikes", "likes", "name", "posts", "rank", "score", "seen", "views", "you"])
        self.assertEqual([person["rank"] for person in people["people"]], list(range(1, len(people["people"]) + 1)))
        self.assertEqual(sorted((person["score"] for person in people["people"]), reverse=True), [person["score"] for person in people["people"]])
        self.assertIsNone(self.get("/api/people").json()["you"])
        self.assertNotIn(visitor_id(BEN), reply.body.decode("utf-8"))

    def test_health(self):
        reply = self.get("/api/health", headers=HEALTH)
        health = reply.json()
        self.assertEqual(sorted(health), ["cache", "jobs", "max_connections", "max_data_mb", "max_jobs", "ok", "storage", "worker", "workers"])
        self.assertEqual((reply.status, health["ok"], health["storage"], health["max_jobs"], health["max_data_mb"],
                          health["max_connections"], health["workers"], health["cache"], health["worker"]),
                         (200, True, self.STORAGE, 500, 1024, 100, 1, "memory", self.site.process.pid))
        before = health["jobs"]
        self.new_job()
        self.assertEqual(self.get("/api/health").json()["jobs"], before + 1)

    def test_health_without_the_token_says_only_that_the_site_is_up(self):
        full = self.get("/api/health", headers=HEALTH)
        for headers in (None, {"X-Health-Token": "wrong"}, {"X-Health-Token": ""},
                        {"X-Health-Token": helpers.HEALTH_TOKEN + "x"}, {"X-Health-Token": helpers.HEALTH_TOKEN[:-1]}):
            reply = self.get("/api/health", headers=headers)
            self.assertEqual((reply.status, reply.header("Cache-Control")), (200, "no-store"), headers)
            self.assertEqual(reply.json(), {"ok": True, "jobs": full.json()["jobs"]}, headers)
        # Not in the address either: only the header counts.
        self.assertEqual(sorted(self.get("/api/health?token=" + helpers.HEALTH_TOKEN).json()), ["jobs", "ok"])
        self.assertEqual(full.header("Cache-Control"), "no-store")

    def test_about(self):
        about = self.get("/api/about").json()
        self.assertEqual(sorted(about), ["commit", "contributors", "limits", "repo", "updated"])
        self.assertEqual(about["limits"], {"image_mb": 5, "audio_mb": 5, "attachments": 6, "comment_chars": 500, "counter_cap": 100,
                                           "email_providers": []})     # still sent, for pages opened before email went
        self.assertIsInstance(about["contributors"], list)

    def test_uploads(self):
        saved = self.upload(jpeg(3000))
        self.assertEqual(sorted(saved), ["file", "kind", "size", "url"])
        self.assertRegex(saved["file"], r"^[0-9a-f]{24}\.jpg$")
        self.assertEqual((saved["kind"], saved["size"], saved["url"]), ("image", 3000, "/media/" + saved["file"]))
        self.assertIn("Only photos", self.assert_error(self.call("POST", "/api/uploads", b"<html><script>alert(1)</script></html>"), 415))
        drawing = b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>"
        self.assertIn("Only photos", self.assert_error(self.call("POST", "/api/uploads", drawing), 415))
        self.assert_error(self.call("POST", "/api/uploads", b""), 400, "That file is empty.")
        # the name and type a browser claims count for nothing
        lying = self.call("POST", "/api/uploads", b"<html>not a photo</html>", headers={"Content-Type": "image/jpeg", "X-File-Name": "photo.jpg"})
        self.assert_error(lying, 415)
        honest = self.call("POST", "/api/uploads", jpeg(500), headers={"Content-Type": "text/html", "X-File-Name": "page.html"})
        self.assertTrue(honest.json()["file"].endswith(".jpg"))
        self.assertEqual(self.get(honest.json()["url"]).header("Content-Type"), "image/jpeg")

    def test_unknown_routes_and_methods(self):
        for path in ("/nothing", "/api", "/api/", "/api/job", "/api/jobs.json", "/api/uploads", "/api/healthz", "/index.html",
                     "/static/app.js", "/server.py", "/board.py", "/storage.py", "/about.json", "/data/jobs", "/.git/config",
                     "/AGENTS.md", "/favicon.ico", "/app.js/", "/APP.JS"):
            self.assert_error(self.get(path), 404, "Not found.")
        for path in ("/", "/nothing", "/api", "/api/health", "/api/about", "/api/people", "/app.js", "/api/jobs/",
                     "/api/jobs/" + NO_SUCH_JOB, "/media/0123456789abcdef01234567.jpg"):
            self.assert_error(self.post(path, a_post()), 404, "Not found.")
        job = self.new_job()
        for method in ("PUT", "PATCH", "OPTIONS", "TRACE", "CONNECT", "FETCH"):
            reply = self.call(method, "/api/jobs/" + job["id"], a_post("Edited"), visitor=ANU)
            self.assertEqual(reply.status, 501, method)
        self.assertEqual(self.get("/api/jobs/" + job["id"]).json()["job"]["title"], job["title"])     # a post cannot be edited

    def test_what_is_not_a_proper_request_is_refused_and_does_no_harm(self):
        reply = self.site.raw(b"<script>alert(1)</script> / HTTP/1.1\r\nHost: x\r\n\r\n")
        self.assertEqual(reply.status, 501)
        self.assertNotIn(b"<script>", reply.body)                  # the method is named in the reply, escaped
        self.assertEqual(self.site.raw(b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\nHost: x\r\n\r\n").status, 414)
        self.assertEqual(self.site.raw(b"GET / and more HTTP/1.1\r\nHost: x\r\n\r\n").status, 400)
        self.assertEqual(self.get("/api/health").status, 200)

    def test_no_path_leads_out_of_what_is_served(self):
        for path in ("/../server.py", "/static/../server.py", "/media/../server.py", "/media/../../server.py",
                     "/media/%2e%2e/server.py", "/media/..%2fserver.py", "/media/%2e%2e%2f%2e%2e%2fboard.py", "//etc/passwd",
                     "/media//etc/passwd", "/media/..", "/media/.", "/app.js/../server.py", "/./server.py", "/%2e%2e/server.py",
                     "/api/jobs/../../server.py", "/media/....//....//server.py", "/media/\\..\\server.py"):
            reply = self.get(path)
            self.assert_error(reply, 404, "Not found.")
            self.assertNotIn(b"import", reply.body)

    def test_head_is_get_without_the_body(self):
        job = self.new_job()
        for path in ("/api/jobs", "/api/jobs/" + job["id"], "/api/health", "/", "/app.js"):
            head, full = self.call("HEAD", path), self.get(path)
            self.assertEqual((head.status, head.body), (200, b""))
            self.assertEqual(head.header("Content-Type"), full.header("Content-Type"))
            self.assertGreater(int(head.header("Content-Length")), 0)
        self.assertEqual(self.call("HEAD", "/nothing").status, 404)

    def test_several_requests_on_one_connection(self):
        connection = self.site.connect()
        try:
            job = self.site.send(connection, "POST", "/api/jobs", a_post("On one connection"), visitor=ANU, client=self.client).json()["job"]
            for _ in range(3):
                self.assertEqual(self.site.send(connection, "GET", "/api/jobs/" + job["id"]).json()["job"]["title"], "On one connection")
            refused = self.site.send(connection, "GET", "/api/jobs/" + NO_SUCH_JOB)
            self.assertEqual((refused.status, refused.header("Connection")), (404, None))    # a refusal keeps the connection
            self.assertEqual(self.site.send(connection, "DELETE", "/api/jobs/" + job["id"], visitor=ANU).json(), {"ok": True})
            self.assertEqual(self.site.send(connection, "GET", "/").status, 200)
        finally:
            connection.close()


# ---- attachments over HTTP -----------------------------------------------------

@on_backends()
class Media(object):
    """/media/<name>: whole, in ranges, and never anything but an image or audio."""

    def setUp(self):
        SiteCase.setUp(self)
        cls = type(self)
        if not hasattr(cls, "bodies"):      # two attachments shared by the tests of this class
            cls.bodies = {}
            for body in (photo(50 * K), wav(120 * K)):   # in the database, the first is stored as it is, the second compressed
                cls.bodies[self.upload(body, client="media-setup.test")["url"]] = body

    def test_whole(self):
        for url, body in self.bodies.items():
            reply = self.get(url)
            self.assertEqual((reply.status, reply.body), (200, body))
            self.assertEqual(reply.header("Content-Type"), "image/jpeg" if url.endswith(".jpg") else "audio/wav")
            self.assertEqual((int(reply.header("Content-Length")), reply.header("Accept-Ranges"), reply.header("Content-Range")),
                             (len(body), "bytes", None))

    def test_served_as_inert_media(self):
        for url in self.bodies:
            reply = self.get(url)
            self.assertEqual(reply.header("X-Content-Type-Options"), "nosniff")
            self.assertEqual(reply.header("Content-Security-Policy"), "default-src 'none'; sandbox")
            self.assertEqual(reply.header("Content-Disposition"), "inline")
            self.assertEqual(reply.header("Cache-Control"), "public, max-age=31536000, immutable")   # a name never changes its bytes

    def test_ranges(self):
        for url, body in self.bodies.items():
            size = len(body)
            for asked, first, last in (("bytes=0-99", 0, 99), ("bytes=100-", 100, size - 1), ("bytes=-50", size - 50, size - 1),
                                       ("bytes=0-0", 0, 0), ("bytes=%d-%d" % (size - 10, size + 1000), size - 10, size - 1),
                                       ("bytes=%d-" % (size - 1), size - 1, size - 1), ("bytes=-%d" % (size * 3), 0, size - 1),
                                       ("bytes=12345-23456", 12345, 23456), (" bytes=5-9 ", 5, 9)):
                reply = self.get(url, headers={"Range": asked})
                self.assertEqual((reply.status, reply.header("Content-Range")), (206, "bytes %d-%d/%d" % (first, last, size)), asked)
                self.assertEqual(reply.body, body[first:last + 1], asked)
                self.assertEqual(int(reply.header("Content-Length")), last - first + 1)

    def test_a_range_that_cannot_be_met(self):
        for url, body in self.bodies.items():
            for asked in ("bytes=%d-" % len(body), "bytes=%d-%d" % (len(body) + 5, len(body) + 9), "bytes=9-5", "bytes=-0"):
                reply = self.get(url, headers={"Range": asked})
                self.assertEqual((reply.status, reply.body, reply.header("Content-Range")), (416, b"", "bytes */%d" % len(body)), asked)

    def test_a_range_that_is_not_one_gets_the_whole(self):
        for url, body in self.bodies.items():
            for asked in ("bytes=-", "bytes=abc-def", "items=0-5", "bytes=0-5,10-15", "0-5", "bytes 0-5", ""):
                reply = self.get(url, headers={"Range": asked})
                self.assertEqual((reply.status, len(reply.body), reply.header("Content-Range")), (200, len(body), None), asked)

    def test_head(self):
        for url, body in self.bodies.items():
            reply = self.call("HEAD", url)
            self.assertEqual((reply.status, reply.body, int(reply.header("Content-Length"))), (200, b"", len(body)))
            ranged = self.call("HEAD", url, headers={"Range": "bytes=0-9"})
            self.assertEqual((ranged.status, ranged.body, ranged.header("Content-Range")), (206, b"", "bytes 0-9/%d" % len(body)))

    def test_a_query_changes_nothing(self):
        url, body = sorted(self.bodies.items())[0]
        self.assertEqual(self.get(url + "?download=1&x=../../etc/passwd").body, body)

    def test_names_that_are_not_attachments(self):
        url = sorted(self.bodies)[0]
        name = url[len("/media/"):]
        for wrong in ("/media/", "/media", "/media/x", "/media/ffffffffffffffffffffffff.jpg", "/media/" + name.upper(),
                      "/media/" + name + ".exe", "/media/" + name + "/", "/media/" + name[:-4], "/media/" + name[:-4] + ".png",
                      "/media/" + name[:-4] + ".svg", "/media/" + name[:-4] + ".html", "/media/.tmp-" + name,
                      "/media/../uploads/" + name, "/media/%s%%00.html" % name, "/media/board.sqlite3", "/media/profiles.json",
                      "/uploads/" + name, "/data/uploads/" + name, "/media-cache/" + name):
            self.assert_error(self.get(wrong), 404, "Not found.")

    def test_every_supported_type_has_its_own_content_type(self):
        for extension, head in sorted(helpers.SAMPLES.items()):
            saved = self.upload(head + b"\x00rest of the file" * 30)
            self.assertTrue(saved["file"].endswith("." + extension))
            reply = self.get(saved["url"])
            self.assertEqual((reply.header("Content-Type"), saved["kind"]), MEDIA_TYPES[extension])
            self.assertTrue(reply.header("Content-Type").startswith(("image/", "audio/")))
            self.assertNotIn("svg", reply.header("Content-Type"))


# ---- the page ------------------------------------------------------------------

class StaticFiles(SiteCase):
    FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/app.css": ("app.css", "text/css; charset=utf-8"),
             "/app.js": ("app.js", "text/javascript; charset=utf-8"), "/favicon.svg": ("favicon.svg", "image/svg+xml")}

    def on_disk(self, name):
        with open(os.path.join(ROOT, "handyman_kochi", "static", name), "rb") as handle:
            return handle.read()

    def test_the_four_files_of_the_page(self):
        for path, (name, content_type) in self.FILES.items():
            reply = self.get(path)
            self.assertEqual((reply.status, reply.header("Content-Type")), (200, content_type))
            self.assertEqual(reply.body, self.on_disk(name))
            self.assertEqual(int(reply.header("Content-Length")), len(reply.body))
        self.assertEqual(self.get("/?utm=x#job-" + NO_SUCH_JOB).body, self.on_disk("index.html"))

    def test_everything_the_page_asks_for_is_served(self):
        page = self.on_disk("index.html").decode("utf-8")
        wanted = re.findall(r'(?:src|href)="(/[^"#]*)"', page)
        self.assertEqual(sorted(set(wanted)), ["/", "/app.css", "/app.js", "/favicon.svg", "/privacy", "/tos", "/user-data"])
        for path in wanted:
            self.assertEqual(self.get(path).status, 200)

    def test_the_privacy_page_the_terms_and_the_deletion_steps_are_plain_pages_at_their_addresses(self):
        links = {"/privacy": ["/tos", "/user-data"], "/tos": ["/privacy"], "/user-data": ["/privacy"]}
        for path, name, says in (("/privacy", "privacy.html", "Erasing your information"), ("/tos", "tos.html", "Terms of service"),
                                 ("/user-data", "user-data.html", "Deleting your data")):
            reply = self.get(path)
            self.assertEqual((reply.status, reply.header("Content-Type")), (200, "text/html; charset=utf-8"))
            self.assertEqual(reply.body, self.on_disk(name))
            self.assertEqual(reply.header("Content-Security-Policy"), self.get("/").header("Content-Security-Policy"))
            page = reply.body.decode("utf-8")
            self.assertIn(says, page)
            self.assertNotRegex(page, r"(?i)<script|\son\w+\s*=|<style|style=|<iframe|<form")      # words and links only
            # What they load is the site's own; what they link to is the site, each other and the project's page.
            self.assertEqual(sorted(set(re.findall(r'(?:src|href)="([^"]*)"', page))),
                             sorted(["/", "/app.css", "/favicon.svg", "https://github.com/sidwritescode/handyman-kochi/issues"]
                                    + links[path]))
        for path in ("/privacy/", "/privacy.html", "/tos.html", "/terms", "/user-data.html", "/user-data/"):
            self.assertEqual(self.get(path).status, 404, path)

    def test_the_content_security_policy_allows_only_the_site_itself(self):
        for path in self.FILES:
            policy = self.get(path).header("Content-Security-Policy")
            directives = dict((part.split()[0], part.split()[1:]) for part in policy.split(";"))
            self.assertEqual(directives["default-src"], ["'self'"])
            self.assertEqual(directives["object-src"], ["'none'"])
            self.assertEqual(directives["base-uri"], ["'none'"])
            self.assertEqual(directives["frame-ancestors"], ["'none'"])
            self.assertEqual(directives["form-action"], ["'self'"])
            self.assertNotIn("script-src", directives)       # so scripts fall under default-src: the site's own files only
            self.assertNotIn("style-src", directives)
            for sources in directives.values():
                for source in sources:
                    self.assertIn(source, ("'self'", "'none'", "blob:", "data:"), policy)
            self.assertNotIn("data:", directives.get("media-src", []))
            self.assertEqual(sorted(directives), ["base-uri", "default-src", "form-action", "frame-ancestors", "img-src",
                                                  "media-src", "object-src"])

    def test_the_other_headers(self):
        for path in list(self.FILES) + ["/api/jobs", "/nothing"]:
            reply = self.get(path)
            self.assertEqual(reply.header("X-Content-Type-Options"), "nosniff")
            self.assertEqual(reply.header("Referrer-Policy"), "no-referrer")
            self.assertIsNotNone(reply.header("Content-Security-Policy"))
            self.assertEqual(reply.header("Server").strip(), "HandymanKochi")       # no Python version given away
            self.assertIsNone(reply.header("Access-Control-Allow-Origin"))  # no other site may read the API

    def test_the_page_is_checked_again_each_time_and_not_sent_again_when_unchanged(self):
        for path in self.FILES:
            first = self.get(path)
            self.assertEqual(first.header("Cache-Control"), "no-cache")
            tag = first.header("ETag")
            self.assertRegex(tag, r'^"[0-9a-f]+-[0-9a-f]+"$')
            again = self.get(path, headers={"If-None-Match": tag})
            self.assertEqual((again.status, again.body, again.header("ETag"), again.header("Cache-Control")), (304, b"", tag, "no-cache"))
            self.assertEqual(self.get(path, headers={"If-None-Match": '"something-else"'}).status, 200)

    def test_only_those_files(self):
        for path in ("/index.html", "/static/index.html", "/app.js.map", "/app.css/", "/favicon.svg/x", "/static/", "/static",
                     "/validation.py", "/requirements.txt", "/board.py"):
            self.assert_error(self.get(path), 404, "Not found.")


# ---- what a request may be -----------------------------------------------------

class RequestLimits(SiteCase):
    """Body sizes, missing lengths and bodies that cannot be read."""

    ENV = {"HANDYMAN_MAX_IMAGE_MB": "1", "HANDYMAN_MAX_AUDIO_MB": "2"}

    def raw(self, method, path, headers, body=b""):
        lines = ["%s %s HTTP/1.1" % (method, path), "Host: 127.0.0.1:%d" % self.site.port, "X-Forwarded-For: " + self.client]
        lines += ["%s: %s" % item for item in headers.items()]
        return self.site.raw(("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body)

    def test_a_json_body_is_at_most_64_kb(self):
        job = self.new_job()
        for path, what in (("/api/jobs", "That post"), ("/api/jobs/%s/comments" % job["id"], "That comment"),
                           ("/api/jobs/%s/like" % job["id"], "That request"), ("/api/jobs/%s/resolve" % job["id"], "That request")):
            reply = self.raw("POST", path, {"Content-Type": "application/json", "Content-Length": str(64 * 1024 + 1)})
            self.assert_error(reply, 413, what + " is too large.")      # refused from the length alone; nothing was read
            self.assertEqual(reply.header("Connection"), "close")
        fits = a_post(description="x" * 3900)
        self.assertEqual(self.post("/api/jobs", fits).status, 201)
        padded = json.dumps(a_post()).encode("utf-8") + b" " * (64 * 1024 - len(json.dumps(a_post())))
        self.assertEqual(len(padded), 64 * 1024)
        self.assertEqual(self.call("POST", "/api/jobs", padded).status, 201)       # exactly the limit is fine

    def test_a_length_is_required(self):
        job = self.new_job()
        for path in ("/api/jobs", "/api/uploads", "/api/jobs/%s/like" % job["id"], "/api/jobs/%s/comments" % job["id"]):
            for headers in ({}, {"Content-Length": "abc"}, {"Content-Length": "-5"}, {"Content-Length": "1e3"},
                            {"Transfer-Encoding": "chunked"}):
                reply = self.raw("POST", path, headers)
                self.assert_error(reply, 411, "Content-Length is required.")
                self.assertEqual(reply.header("Connection"), "close")

    def test_a_body_that_is_not_a_json_object(self):
        job = self.new_job()
        for body in (b"{not json", b"[1, 2, 3]", b'"just text"', b"42", b"null", b"\xff\xfe\x00", b'{"title": "x"', b"title=x&contact=y"):
            self.assert_error(self.call("POST", "/api/jobs", body), 400, "That post could not be read.")
            self.assert_error(self.call("POST", "/api/jobs/%s/comments" % job["id"], body), 400, "That comment could not be read.")
            self.assert_error(self.call("POST", "/api/jobs/%s/like" % job["id"], body), 400, "That request could not be read.")
            self.assert_error(self.call("POST", "/api/jobs/%s/resolve" % job["id"], body, visitor=ANU), 400, "That request could not be read.")
        after = self.get("/api/jobs/" + job["id"]).json()["job"]
        self.assertEqual((after["likes"], after["comment_count"], after["resolved"]), (0, 0, 0))

    def test_an_empty_body_is_an_empty_object(self):
        job = self.new_job()
        for body in (b"", b"   ", b"\n"):
            self.assert_error(self.call("POST", "/api/jobs", body), 400, "Please say what needs doing.")
        self.assertEqual(self.call("POST", "/api/jobs/%s/view" % job["id"], b"").json()["counted"], True)

    def test_the_content_type_is_not_what_decides(self):
        reply = self.call("POST", "/api/jobs", json.dumps(a_post("Sent as text")).encode("utf-8"), headers={"Content-Type": "text/plain"})
        self.assertEqual((reply.status, reply.json()["job"]["title"]), (201, "Sent as text"))

    def test_an_upload_is_at_most_the_larger_of_the_two_limits(self):
        reply = self.raw("POST", "/api/uploads", {"Content-Length": str(2 * 1024 * 1024 + 1)})
        self.assert_error(reply, 413, "That file (limit 2 MB) is too large.")
        self.assertEqual(reply.header("Connection"), "close")

    def test_a_photo_and_a_clip_have_their_own_limits(self):
        big_photo, big_clip = jpeg(1024 * 1024 + 1), wav(1024 * 1024 + 1)
        # refused after its first bytes; the rest is never read, so the connection is closed
        reply = self.raw("POST", "/api/uploads", {"Content-Length": str(len(big_photo))}, big_photo[:64])
        self.assert_error(reply, 413, "Photos can be up to 1 MB each.")
        self.assertEqual(reply.header("Connection"), "close")
        self.assertEqual(self.upload(big_photo[:-1])["size"], 1024 * 1024)
        self.assertEqual(self.upload(big_clip)["kind"], "audio")
        self.assertEqual(self.upload(wav(2 * 1024 * 1024))["size"], 2 * 1024 * 1024)
        limits = self.get("/api/about").json()["limits"]
        self.assertEqual((limits["image_mb"], limits["audio_mb"]), (1, 2))

    def test_an_upload_refused_at_once_keeps_the_connection_when_nothing_is_left_unread(self):
        connection = self.site.connect()
        try:
            refused = self.site.send(connection, "POST", "/api/uploads", b"not a photo", client=self.client)
            self.assertEqual((refused.status, refused.header("Connection")), (415, None))
            self.assertEqual(self.site.send(connection, "GET", "/api/health").status, 200)
        finally:
            connection.close()

    def test_an_upload_that_breaks_off_leaves_nothing(self):
        uploads = os.path.join(self.site.data_dir, "uploads")
        before = sorted(os.listdir(uploads))
        connection = socket.create_connection(("127.0.0.1", self.site.port), timeout=30)
        connection.sendall(("POST /api/uploads HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nX-Forwarded-For: %s\r\nContent-Length: 500000\r\n\r\n"
                            % (self.site.port, self.client)).encode("ascii") + jpeg(100000))
        connection.close()
        self.assertEqual(self.get("/api/health").status, 200)
        until(lambda: sorted(os.listdir(uploads)) == before, what="the half-received upload being cleared away")


class SameOrigin(SiteCase):
    """Other websites cannot post or remove through a visitor's browser."""

    def origin(self):
        return "http://127.0.0.1:%d" % self.site.port

    def test_the_page_s_own_requests_are_let_through(self):
        reply = self.post("/api/jobs", a_post("From the page itself"), visitor=ANU, headers={"Origin": self.origin()})
        self.assertEqual(reply.status, 201)
        job = reply.json()["job"]
        path = "/api/jobs/" + job["id"]
        self.assertEqual(self.post(path + "/like", headers={"Origin": self.origin()}).status, 200)
        self.assertEqual(self.post(path + "/comments", {"text": "hi"}, headers={"Origin": self.origin()}).status, 201)
        self.assertEqual(self.call("POST", "/api/uploads", jpeg(), headers={"Origin": self.origin()}).status, 201)
        self.assertEqual(self.post(path + "/resolve", visitor=ANU, headers={"Origin": self.origin()}).status, 200)
        self.assertEqual(self.delete(path, visitor=ANU, headers={"Origin": self.origin()}).status, 200)

    def test_a_request_without_an_origin_is_not_from_a_browser_s_page(self):
        self.assertEqual(self.post("/api/jobs", a_post()).status, 201)

    def test_another_site_is_refused(self):
        job = self.new_job()
        path = "/api/jobs/" + job["id"]
        for origin in ("https://evil.example", "http://evil.example:%d" % self.site.port, "http://127.0.0.1:1",
                       "http://127.0.0.1", "http://localhost:%d" % self.site.port, "null", "", "evil", "//127.0.0.1:%d" % (self.site.port + 1),
                       "http://127.0.0.1:%d.evil.example" % self.site.port, "http://evil.example/127.0.0.1:%d" % self.site.port):
            headers = {"Origin": origin}
            for reply in (self.post("/api/jobs", a_post("From another site"), visitor=ANU, headers=headers),
                          self.post(path + "/like", headers=headers), self.post(path + "/comments", {"text": "spam"}, headers=headers),
                          self.post(path + "/resolve", visitor=ANU, headers=headers),
                          self.call("POST", "/api/uploads", jpeg(), headers=headers),
                          self.post("/nothing", headers=headers), self.delete(path, visitor=ANU, headers=headers)):
                self.assert_error(reply, 403, "Cross-site requests are not allowed.")
                self.assertEqual(reply.header("Connection"), "close")
        after = self.get(path, visitor=ANU).json()["job"]
        self.assertEqual((after["likes"], after["comment_count"], after["resolved"], after["mine"]), (0, 0, 0, True))
        self.assertNotIn("From another site", [listed["title"] for listed in self.get("/api/jobs").json()["jobs"]])

    def test_only_the_host_is_compared_not_the_scheme(self):
        # behind a reverse proxy that speaks HTTPS, the page's origin is https://
        reply = self.post("/api/jobs", a_post(), headers={"Origin": "https://127.0.0.1:%d" % self.site.port})
        self.assertEqual(reply.status, 201)

    def test_behind_a_reverse_proxy_on_this_machine_the_forwarded_host_counts_too(self):
        headers = {"Origin": "https://board.example", "X-Forwarded-Host": "board.example"}
        self.assertEqual(self.post("/api/jobs", a_post(), headers=headers).status, 201)
        self.assert_error(self.post("/api/jobs", a_post(), headers={"Origin": "https://board.example", "X-Forwarded-Host": "other.example"}), 403)
        self.assert_error(self.post("/api/jobs", a_post(), headers={"Origin": "https://board.example"}), 403)

    def test_reading_is_open_to_anyone(self):
        job = self.new_job()
        for path in ("/api/jobs", "/api/jobs/" + job["id"], "/api/people", "/api/health", "/"):
            self.assertEqual(self.get(path, headers={"Origin": "https://evil.example"}).status, 200)


class WhoTheVisitorIs(SiteCase):
    """For rate limits and votes a visitor is their address; behind a proxy
    on this machine, the address the proxy reports."""

    def test_each_address_has_its_own_vote(self):
        job = self.new_job()
        like = "/api/jobs/%s/like" % job["id"]
        self.assertEqual([self.post(like, client=client).json()["counted"] for client in ("a.test", "b.test", "a.test", "b.test")],
                         [True, True, False, False])
        self.assertEqual(self.get("/api/jobs/" + job["id"]).json()["job"]["likes"], 2)

    def test_of_several_forwarded_addresses_the_last_is_the_one_the_proxy_saw(self):
        job = self.new_job()
        like = "/api/jobs/%s/like" % job["id"]
        self.assertTrue(self.post(like, client="made-up-by-the-visitor, real-1.test").json()["counted"])
        self.assertFalse(self.post(like, client="another-made-up-one, real-1.test").json()["counted"])
        self.assertTrue(self.post(like, client="made-up-by-the-visitor, real-2.test").json()["counted"])

    def test_a_forwarded_address_too_long_to_be_one_is_ignored(self):
        job = self.new_job()
        like = "/api/jobs/%s/like" % job["id"]
        self.assertTrue(self.post(like, client="x" * 65).json()["counted"])       # counted for 127.0.0.1 itself
        self.assertFalse(self.post(like, client="y" * 65).json()["counted"])
        self.assertFalse(self.site.post(like).json()["counted"])                  # no header at all: the same 127.0.0.1

    def test_the_key_does_not_buy_a_second_vote_or_a_fresh_rate_limit(self):
        job = self.new_job()
        like = "/api/jobs/%s/like" % job["id"]
        self.assertEqual([self.post(like, visitor=visitor).json()["counted"] for visitor in (ANU, BEN, CAT, None)],
                         [True, False, False, False])


class RateLimits(SiteCase):
    def test_thirty_posts_an_hour(self):
        statuses = [self.post("/api/jobs", a_post("Post %d" % number), visitor=ANU).status for number in range(31)]
        self.assertEqual(statuses, [201] * 30 + [429])
        self.assert_error(self.post("/api/jobs", a_post(), visitor=BEN), 429, "Too many posts from this device. Please try again later.")
        self.assertEqual(self.post("/api/jobs", a_post(), visitor=ANU, client="someone-else.test").status, 201)

    def test_twenty_comments_an_hour(self):
        job = self.new_job()
        path = "/api/jobs/%s/comments" % job["id"]
        statuses = [self.post(path, {"text": "Comment %d" % number}).status for number in range(21)]
        self.assertEqual(statuses, [201] * 20 + [429])
        self.assert_error(self.post(path, {"text": "one more"}), 429, "Too many comments from this device. Please try again later.")
        self.assertEqual(self.get("/api/jobs/" + job["id"]).json()["job"]["comment_count"], 20)

    def test_a_hundred_and_twenty_uploads_an_hour(self):
        statuses = [self.call("POST", "/api/uploads", b"not a photo").status for _ in range(121)]     # refused ones count as tries
        self.assertEqual(statuses, [415] * 120 + [429])
        self.assert_error(self.call("POST", "/api/uploads", jpeg()), 429, "Too many uploads from this device. Please try again later.")


# ---- stopping and starting -----------------------------------------------------

class StopAndStart(OwnSiteCase):
    def visit(self, site):
        picture = photo(30 * K)
        attached = site.request("POST", "/api/uploads", picture, client="poster.test").json()
        job = self.new_job(site, "Survives a restart \u0d15\u0d4a\u0d1a\u0d4d\u0d1a\u0d3f", media=[attached["file"]], contact_name="Anu")
        path = "/api/jobs/" + job["id"]
        for number in range(3):
            site.post(path + "/view", client="viewer-%d.test" % number)
        site.post(path + "/like", client="fan.test", visitor=BEN)
        site.post(path + "/dislike", client="critic.test")
        site.post(path + "/comments", {"text": "Still there?", "name": "Cat"}, client="cat.test", visitor=CAT)
        site.post(path + "/resolve", visitor=ANU, client="poster.test")
        return job, attached, picture

    def check_restart(self, storage):
        site = self.site(storage)
        job, attached, picture = self.visit(site)
        before = site.get("/api/jobs/" + job["id"], visitor=ANU).json()
        self.assertEqual((before["job"]["views"], before["job"]["likes"], before["job"]["dislikes"], before["job"]["comment_count"]),
                         (3, 1, 1, 1))
        people = site.get("/api/people", visitor=CAT).json()

        # stopped the way systemd stops it, moments after the clicks: nothing is lost
        self.assertEqual(site.stop(signal.SIGTERM), 0)
        self.assertNotIn("Traceback", site.log())

        again = self.site(storage)
        self.assertEqual(again.get("/api/jobs/" + job["id"], visitor=ANU).json(), before)
        self.assertEqual(again.get("/api/jobs", visitor=ANU).json()["jobs"], [dict((k, v) for k, v in before["job"].items() if k != "comments")])
        self.assertEqual(again.get(attached["url"]).body, picture)
        self.assertEqual(again.get("/api/people", visitor=CAT).json(), people)
        self.assertEqual(again.get("/api/health").json()["jobs"], 1)
        self.assertIn("1 job(s) loaded from %r storage" % storage, again.log())
        # its poster is still its poster
        self.assertEqual(again.delete("/api/jobs/" + job["id"], visitor=BEN).status, 403)
        self.assertEqual(again.post("/api/jobs/%s/reopen" % job["id"], visitor=ANU).json()["job"]["resolved"], 0)
        self.assertEqual(again.delete("/api/jobs/" + job["id"], visitor=ANU).status, 200)
        self.assertEqual(again.stop(), 0)
        return site

    def test_a_restart_keeps_everything_on_files(self):
        self.check_restart("file")
        self.assertEqual(sorted(os.listdir(self.path("data"))), ["jobs", "profiles.json", "uploads"])
        self.assertEqual((os.listdir(self.path("data", "jobs")), os.listdir(self.path("data", "uploads"))), ([], []))

    def test_a_restart_keeps_everything_in_the_database(self):
        self.check_restart("sqlite")
        self.assertEqual(sorted(os.listdir(self.path("data"))), ["board.sqlite3", "media-cache"])

    def test_sigterm_writes_the_counters_still_in_memory_to_the_job_file(self):
        site = self.site("file")
        job = self.new_job(site)
        for number in range(4):
            site.post("/api/jobs/%s/view" % job["id"], client="viewer-%d.test" % number)
        site.post("/api/jobs/%s/like" % job["id"], client="fan.test")
        job_file = self.path("data", "jobs", job["id"] + ".json")
        with open(job_file, encoding="utf-8") as handle:
            self.assertNotIn("views", json.load(handle))          # a click is not a disk write
        self.assertEqual(site.stop(signal.SIGTERM), 0)
        with open(job_file, encoding="utf-8") as handle:
            stored = json.load(handle)
        self.assertEqual((stored["views"], stored["likes"]), (4, 1))
        self.assertEqual(stored["owner"], visitor_id(ANU))        # the hash; the key itself is nowhere on disk
        for folder, _, names in os.walk(self.tmp):
            for name in names:
                with open(os.path.join(folder, name), "rb") as handle:
                    self.assertNotIn(ANU.encode("ascii"), handle.read(), name)

    def test_sigterm_writes_the_counters_still_in_memory_to_the_database(self):
        site = self.site("sqlite")
        job = self.new_job(site)
        for number in range(4):
            site.post("/api/jobs/%s/view" % job["id"], client="viewer-%d.test" % number)
        site.post("/api/jobs/%s/like" % job["id"], client="fan.test", visitor=BEN)

        def in_database():
            connection = sqlite3.connect(self.path("data", "board.sqlite3"))
            try:
                return (connection.execute("SELECT views, likes FROM handyman_job_meta WHERE job_id = ?", (job["id"],)).fetchone(),
                        connection.execute("SELECT likes FROM handyman_profiles WHERE id = ?", (visitor_id(BEN),)).fetchone())
            finally:
                connection.close()
        self.assertEqual(in_database(), ((0, 0), None))           # batches are written every 20 seconds
        self.assertEqual(site.stop(signal.SIGTERM), 0)
        self.assertEqual(in_database(), ((4, 1), (1,)))

    def test_ctrl_c_stops_it_cleanly_too(self):
        if signal.getsignal(signal.SIGINT) == signal.SIG_IGN:
            self.skipTest("this run ignores SIGINT (started in the background), and so would the server")
        site = self.site("file")
        job = self.new_job(site)
        site.post("/api/jobs/%s/view" % job["id"])
        self.assertEqual(site.stop(signal.SIGINT), 0)
        with open(self.path("data", "jobs", job["id"] + ".json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["views"], 1)
        self.assertNotIn("Traceback", site.log())

    def test_a_data_folder_written_by_older_versions_is_served(self):
        helpers.write_old_job_files(self.path("data"))
        site = self.site("file")
        jobs = site.get("/api/jobs", visitor=ANU).json()["jobs"]
        self.assertEqual([job["title"] for job in jobs], ["Old gate", "Old tap <b>", "Bare"])
        for job in jobs:
            self.assertEqual((job["mine"], job["resolved"]), (False, 0))
            self.assertNotIn("delete_hash", job)
            self.assertNotIn("owner", job)
            self.assertEqual(site.get("/api/jobs/" + job["id"]).status, 200)
        tap = [job for job in jobs if job["title"] == "Old tap <b>"][0]
        self.assertEqual((tap["budget"], tap["description"], tap["area"], tap["contact"], tap["views"]),
                         (None, "", "", "call after 6pm, ask for Anu", 0))
        self.assertEqual(site.get("/media/" + helpers.OLD_PHOTO).body, jpeg(5000))
        self.assertEqual(site.delete("/api/jobs/" + tap["id"], visitor=ANU).status, 403)
        self.assertEqual(site.post("/api/jobs/%s/like" % tap["id"]).json()["job"]["likes"], 1)

    def test_contacts_stored_before_they_had_to_be_ten_digits_are_still_served(self):
        # Email was accepted once, and before that anything at all. Those jobs
        # stay as they are, on either backend; only a new post is checked.
        helpers.write_old_job_files(self.path("data"))
        stored = {"1700000000000-000000d1": "anu@gmail.com", "1700000001000-000000d2": "+91 98470 12345",
                  "1700000002000-000000d3": "Ben.K@Outlook.com or 0484 234 5678"}
        for number, (job_id, contact) in enumerate(sorted(stored.items())):
            record = {"id": job_id, "created": 1700000000 + number, "title": "Stored %d" % number, "description": "x",
                      "category": "other", "area": "Kaloor", "contact_name": "Anu", "contact": contact, "budget": 500, "media": []}
            with open(self.path("data", "jobs", job_id + ".json"), "w", encoding="utf-8") as handle:
                json.dump(record, handle)
        stored[helpers.OLD_FIRST["id"]] = "call after 6pm, ask for Anu"
        for storage in ("file", "sqlite"):           # the second start copies the files into the database
            site = self.site(storage)
            listed = dict((job["id"], job.get("contact")) for job in site.get("/api/jobs").json()["jobs"])   # the barest has none
            self.assertEqual(dict((job_id, listed.get(job_id)) for job_id in stored), stored, storage)
            for job_id, contact in stored.items():
                self.assertEqual(site.get("/api/jobs/" + job_id).json()["job"]["contact"], contact, storage)
            refused = site.post("/api/jobs", a_post(contact="anu@gmail.com"), visitor=ANU, client="poster.test")
            self.assertEqual((refused.status, refused.json()), (400, {"error": CONTACT_HELP}), storage)
            self.assertEqual(self.new_job(site, "Posted on %s" % storage)["contact"], "9847012345")
            site.stop()

    def test_a_job_posted_before_the_word_filter_is_served_as_it_was_written(self):
        rude = dict(helpers.OLD_SECOND, title="Fix this shit gate", description="The shit thing sticks", area="Shit Lane",
                    contact_name="Mr Shit", comments=[{"id": "old1", "created": 1650000100, "name": "SHIT", "text": "What a shit job"}])
        os.makedirs(self.path("data", "jobs"))
        with open(self.path("data", "jobs", rude["id"] + ".json"), "w", encoding="utf-8") as handle:
            json.dump(rude, handle)
        site = self.site("file")
        listed = site.get("/api/jobs").json()["jobs"]
        self.assertEqual([(job["title"], job["description"], job["area"], job["contact_name"]) for job in listed],
                         [(rude["title"], rude["description"], rude["area"], rude["contact_name"])])
        shown = site.get("/api/jobs/" + rude["id"]).json()["job"]
        self.assertEqual((shown["title"], shown["comments"]), (rude["title"], rude["comments"]))
        self.assertEqual(site.post("/api/jobs/%s/like" % rude["id"]).json()["job"]["likes"], rude["likes"] + 1)
        self.assertEqual(site.post("/api/jobs/%s/comments" % rude["id"], {"text": "Still needed?"}).status, 201)

    def test_switching_to_the_database_brings_the_files_along_and_switching_back_finds_them(self):
        on_files = self.site("file")
        job, attached, picture = self.visit(on_files)
        before = on_files.get("/api/jobs/" + job["id"], visitor=ANU).json()
        on_files.stop()

        on_database = self.site("sqlite")
        self.assertEqual(on_database.get("/api/jobs/" + job["id"], visitor=ANU).json(), before)
        self.assertEqual(on_database.get(attached["url"]).body, picture)
        self.assertIn("copied 1 job(s)", on_database.log())
        self.new_job(on_database, "Posted on the database")
        on_database.stop()

        back = self.site("file")
        self.assertEqual(back.get("/api/jobs", visitor=ANU).json()["jobs"], [dict((k, v) for k, v in before["job"].items() if k != "comments")])


class Settings(OwnSiteCase):
    def test_the_limits_come_from_the_environment(self):
        site = self.site(HANDYMAN_MAX_JOBS="3", HANDYMAN_MAX_DATA_MB="7", HANDYMAN_MAX_CONNECTIONS="9")
        health = site.get("/api/health", headers=HEALTH).json()
        self.assertEqual((health["max_jobs"], health["max_data_mb"], health["max_connections"]), (3, 7, 9))
        for number in range(5):
            self.new_job(site, "Job %d" % number)
        self.assertEqual([job["title"] for job in site.get("/api/jobs").json()["jobs"]], ["Job 4", "Job 3", "Job 2"])
        self.assertEqual(site.get("/api/health").json()["jobs"], 3)
        self.assertIn("job limit of 3 reached", site.log())

    def test_too_few_connections_is_raised_to_four(self):
        self.assertEqual(self.site(HANDYMAN_MAX_CONNECTIONS="1").get("/api/health", headers=HEALTH).json()["max_connections"], 4)

    def test_port_is_the_fallback_for_the_port(self):
        site = self.site(start=False)
        port = helpers.free_port()
        site.settings.update(HANDYMAN_PORT="", PORT=str(port))
        site.start(wait=False)
        site.port = port
        site.wait_until_up()
        self.assertEqual(site.get("/api/health").status, 200)
        self.assertIn("listening on port %d" % port, site.log())

    def test_it_says_where_it_is_and_what_it_stands_on(self):
        site = self.site("sqlite")
        log = site.log()
        self.assertIn("Handyman Kochi listening on port %d (worker %d of 1), 0 job(s) loaded from 'sqlite' storage, 'memory' cache, data in %s"
                      % (site.port, site.process.pid, self.path("data")), log)

    def test_requests_are_logged_without_the_visitor_s_key(self):
        site = self.site()
        self.new_job(site, visitor=ANU)
        site.get("/api/jobs", visitor=ANU)
        log = site.log()
        self.assertIn('"POST /api/jobs HTTP/1.1" 201', log)
        self.assertNotIn(ANU, log)
        self.assertNotIn(visitor_id(ANU), log)

    def run_and_wait(self, **env):
        site = self.site(start=False, **env)
        site.start(wait=False)
        try:
            site.process.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self.fail("the server kept running:\n" + site.log())
        return site.process.returncode, site.log()

    def test_an_unknown_backend_or_cache_is_named_and_nothing_starts(self):
        code, log = self.run_and_wait(HANDYMAN_STORAGE="postgres")
        self.assertNotEqual(code, 0)
        self.assertIn("Unknown HANDYMAN_STORAGE 'postgres'. Available: file, mysql, sqlite", log)
        code, log = self.run_and_wait(HANDYMAN_CACHE="redis")
        self.assertNotEqual(code, 0)
        self.assertIn("Unknown HANDYMAN_CACHE 'redis'. Available: memory, sqlite", log)

    def test_mysql_without_its_settings_says_so_in_one_line_and_reaches_for_no_server(self):
        code, log = self.run_and_wait(HANDYMAN_STORAGE="mysql")
        self.assertEqual(code, 1)
        self.assertTrue(log.startswith("Handyman Kochi cannot start: "), log)
        self.assertTrue("PyMySQL" in log or "HANDYMAN_MYSQL_HOST, HANDYMAN_MYSQL_USER, HANDYMAN_MYSQL_DATABASE" in log, log)
        self.assertEqual(len(log.strip().splitlines()), 1)
        self.assertNotIn("Traceback", log)

    def test_a_database_without_its_tables_says_how_to_make_them(self):
        # SQLite makes its own tables, so this is the MySQL situation only in
        # spirit: a database file that is not a database at all.
        os.makedirs(self.path("data"))
        with open(self.path("data", "board.sqlite3"), "w") as handle:
            handle.write("this is not a database " * 100)
        code, log = self.run_and_wait(HANDYMAN_STORAGE="sqlite")
        self.assertEqual(code, 1)
        self.assertTrue(log.startswith("Handyman Kochi cannot start: Could not use the sqlite database at "), log)
        self.assertNotIn("Traceback", log)

    def test_several_workers_are_ignored_on_the_file_backend(self):
        site = self.site("file", HANDYMAN_WORKERS="3")
        health = site.get("/api/health", headers=HEALTH).json()
        self.assertEqual((health["workers"], health["cache"], health["worker"]), (1, "memory", site.process.pid))
        self.assertIn("HANDYMAN_WORKERS=3 ignored", site.log())

    def test_a_shared_cache_can_be_chosen_for_one_worker(self):
        site = self.site("sqlite", HANDYMAN_CACHE="sqlite")
        self.assertEqual(site.get("/api/health", headers=HEALTH).json()["cache"], "sqlite")
        job = self.new_job(site)
        like = "/api/jobs/%s/like" % job["id"]
        self.assertTrue(site.post(like, client="fan.test").json()["counted"])
        site.stop()
        # who voted is in the cache file, so a restart does not hand out a second vote
        again = self.site("sqlite", HANDYMAN_CACHE="sqlite")
        reply = again.post(like, client="fan.test").json()
        self.assertEqual((reply["counted"], reply["job"]["likes"]), (False, 1))
        self.assertTrue(os.path.isfile(self.path("data", "cache.sqlite3")))


if __name__ == "__main__":
    unittest.main()
