"""Publishing against a pretend Meta: python -m unittest discover tests   (nothing is sent anywhere)"""

import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from engine import meta, notify, publish, reelpost, tick

TOKEN = "SECRET-TOKEN"


class Reply:
    def __init__(self, data, status=200):
        self.data, self.status_code, self.ok, self.text = data, status, status < 400, json.dumps(data)

    def json(self):
        return self.data


class FakeMeta:
    """Keeps what is live. `fail` maps a step to a list of things to go wrong, one per call."""

    def __init__(self):
        self.facebook, self.instagram, self.calls, self.fail, self.captions = [], [], [], {}, {}

    def request(self, method, url, **kw):
        assert TOKEN not in url and TOKEN not in str(kw.get("params")), "token in the URL"
        assert TOKEN in kw["headers"]["Authorization"]
        path, data = url.split(".com/", 1)[1], kw.get("data") or {}
        step = self.step(method, path, data)
        self.calls.append(step)
        problem = (self.fail.get(step) or [None]).pop(0) if self.fail.get(step) else None
        if isinstance(problem, Reply):
            return problem
        if problem == "lost before":
            raise requests.ConnectionError(f"reset {url}")
        answer = Reply(self.act(step, path, data))
        if problem == "lost after":
            raise requests.ReadTimeout("slow")
        return answer

    @staticmethod
    def step(method, path, data):
        last = path.split("?")[0].split("/")[-1]
        if method == "GET":
            return {"me": "me", "published_posts": "feed", "accounts": "accounts", "permissions": "permissions", "media": "list", "C1": "container", "V1": "video"}.get(last, "link")
        if last == "video_reels":
            return "reel " + data["upload_phase"]
        return {"photos": "photo", "V1": "upload", "media": "create", "media_publish": "ig publish"}[last]

    def act(self, step, path, data):
        if step == "me":
            return {"id": "P", "name": "Page", "instagram_business_account": {"id": "I", "username": "ig"}}
        if step == "accounts":
            return {"data": self.pages}
        if step == "permissions":
            return {"data": [{"permission": p, "status": "granted" if p != self.lost else "declined"} for p in meta.NEEDED]}
        if step == "photo":
            self.facebook.append(data["caption"])
            return {"id": "9", "post_id": "P_9"}
        if step == "feed":
            return {"data": [{"id": "P_9", "message": m} for m in self.facebook]}
        if step == "reel start":
            return {"video_id": "V1", "upload_url": "x"}
        if step == "upload":
            assert data == b"video"
            return {"success": True}
        if step == "reel finish":
            self.facebook.append(data["description"])
            return {"success": True}
        if step == "video":
            return {"status": {"video_status": "ready",
                               "publishing_phase": {"publish_status": "published" if self.facebook else "draft"}}}
        if step == "create":
            self.pending = data["caption"]
            return {"id": "C1"}
        if step == "container":
            return {"status_code": "FINISHED"}
        if step == "ig publish":
            self.instagram.append(self.pending)
            return {"id": "M1"}
        if step == "list":
            return {"data": [{"id": "M1", "caption": c} for c in self.instagram]}
        return {"permalink": "https://instagram.com/p/x"}


NO = {"error": {"message": "Invalid token", "code": 190}}
BUSY = {"error": {"message": "Rate limit", "code": 4}}
ODD = {"error": {"message": "Unknown", "code": 1}}


class Case(unittest.TestCase):
    def setUp(self):
        self.meta, self.told = FakeMeta(), []
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        env = {"PUBLISH_VIA": "meta", "META_PAGE_TOKEN": TOKEN, "MAKE_API_TOKEN": "x", "MAKE_WEBHOOK_URL": "https://make"}
        for patch in (mock.patch.dict(os.environ, env), mock.patch("time.sleep"),
                      mock.patch.object(requests, "request", self.meta.request),
                      mock.patch.object(notify, "send_text", self.told.append)):
            patch.start()
            self.addCleanup(patch.stop)

    def queue(self, count=3):
        day = self.dir / f"{dt.datetime.now(dt.UTC):%Y-%m-%d}-news"
        day.mkdir()
        (day / "p.jpg").write_bytes(b"image")
        self.file = day / "posts.json"
        self.file.write_text(json.dumps([{"image": "p.jpg", "caption": f"post {i}", "image_headline": f"H{i}"}
                                         for i in range(count)]))

    def posts(self):
        return json.loads(self.file.read_text())


class News(Case):
    def test_both_places(self):
        self.queue()
        self.assertTrue(publish.publish_next(self.dir))
        self.assertEqual((self.meta.facebook, self.meta.instagram), (["post 0"], ["post 0"]))
        self.assertTrue(self.posts()[0]["published"])
        self.assertIn("https://www.facebook.com/P_9", self.told[0])

    def test_refused_stays_queued_then_catches_up(self):
        self.queue()
        self.meta.fail["photo"] = [Reply(NO, 400)]
        self.assertFalse(publish.publish_next(self.dir))
        self.assertEqual((self.meta.facebook, self.meta.instagram), ([], ["post 0"]))
        self.assertNotIn("published", self.posts()[0])
        self.assertTrue(publish.publish_next(self.dir))
        self.assertEqual(self.meta.facebook, ["post 0", "post 1"])
        self.assertEqual(self.meta.instagram, ["post 0", "post 1"])  # post 0 not twice

    def test_busy_is_retried_in_the_same_run(self):
        self.queue()
        self.meta.fail["photo"] = [Reply(BUSY, 400), Reply(BUSY, 400)]
        self.assertTrue(publish.publish_next(self.dir))
        self.assertEqual(self.meta.facebook, ["post 0"])

    def test_lost_answer_never_posts_twice(self):
        for step in ("photo", "ig publish"):
            for problem in ("lost after", "lost before", Reply(ODD, 500)):
                with self.subTest(step=step, problem=problem):
                    self.meta.facebook.clear(), self.meta.instagram.clear()
                    self.meta.fail[step] = [problem]
                    record = {}
                    image = self.dir / "a.jpg"
                    image.write_bytes(b"i")
                    self.assertTrue(meta.deliver(record, "cap", image=image, image_url="u"))
                    self.assertEqual((self.meta.facebook, self.meta.instagram), (["cap"], ["cap"]))

    def test_unsure_is_not_sent_again(self):
        self.queue()
        self.meta.fail.update({"photo": ["lost after"], "feed": [Reply(NO, 400)] * 3})
        self.assertFalse(publish.publish_next(self.dir))
        self.assertTrue(self.posts()[0]["published"])
        self.assertEqual(self.meta.facebook, ["post 0"])
        self.assertIn("not sure", self.told[0])

    def test_gives_up_after_three(self):
        self.queue(1)
        self.meta.fail["me"] = [Reply(NO, 400)] * 3
        for _ in range(3):
            self.assertFalse(publish.publish_next(self.dir))
        self.assertTrue(self.posts()[0]["published"])
        self.assertIn("Given up", self.told[-1])

    def test_make_is_the_default(self):
        self.queue()
        os.environ["PUBLISH_VIA"] = ""
        with mock.patch.object(requests, "post", return_value=Reply({})) as post:
            self.assertTrue(publish.publish_next(self.dir))
        self.assertEqual(post.call_args.args[0], "https://make")
        self.assertEqual(self.meta.calls, [])
        self.assertTrue(self.posts()[0]["sent_to_make"] and self.posts()[0]["published"])

    def test_make_refusal_is_retried_and_silence_is_not(self):
        self.queue()
        os.environ["PUBLISH_VIA"] = "make"
        with mock.patch.object(requests, "post", return_value=Reply({}, 500)):
            self.assertFalse(publish.publish_next(self.dir))
        self.assertNotIn("published", self.posts()[0])
        with mock.patch.object(requests, "post", side_effect=requests.ReadTimeout):
            self.assertFalse(publish.publish_next(self.dir))
        self.assertTrue(self.posts()[0]["published"])


class Day(Case):
    """The posting times: news at 11, 15 and 19, yesterday's debate at 7. All hours are Israel time."""

    def at(self, day, hour, minute=0):
        return dt.datetime(2026, 12, day, hour, minute, tzinfo=tick.ZONE).astimezone(dt.UTC)

    def batch(self, day, news=3, debate=True):
        folder = self.dir / f"2026-12-{day}-news"
        folder.mkdir()
        (folder / "p.jpg").write_bytes(b"image")
        posts = [{"image": "p.jpg", "caption": f"{day} news {i}", "image_headline": "H"} for i in range(news)]
        posts += [{"image": "p.jpg", "caption": f"{day} debate", "image_headline": "H", "kicker": "?"}] * debate
        (folder / "posts.json").write_text(json.dumps(posts))

    def load(self, day):
        file = self.dir / f"2026-12-{day}-news" / "posts.json"
        return json.loads(file.read_text()) if file.exists() else None

    def wake(self, day, hour, minute=0):
        """What Tick would do, done."""
        now = self.at(day, hour, minute)
        action = tick.decide(now, self.load(day), self.load(day - 1))
        before = len(self.meta.facebook)
        if action == "publish":
            publish.publish_due(self.dir, now)
        return action, self.meta.facebook[before:]

    def test_two_whole_days(self):
        seen = {}
        for day in (28, 29):
            for hour in range(24):
                for minute in (0, 41):  # Make's clock and GitHub's timer
                    if (hour, minute) == (10, 41):
                        self.batch(day)
                    action, sent = self.wake(day, hour, minute)
                    if sent:
                        seen[day, hour, minute] = sent
                    if action == "news":
                        self.assertTrue(8 <= hour <= 10)
        self.assertEqual(seen, {
            (28, 11, 0): ["28 news 0"], (28, 15, 0): ["28 news 1"], (28, 19, 0): ["28 news 2"],
            (29, 7, 0): ["28 debate"],
            (29, 11, 0): ["29 news 0"], (29, 15, 0): ["29 news 1"], (29, 19, 0): ["29 news 2"]})
        self.assertEqual(self.meta.facebook, self.meta.instagram)

    def test_late_batch_still_goes_out(self):
        self.assertEqual(self.wake(28, 11), ("news", []))
        self.batch(28)
        publish.publish_due(self.dir, self.at(28, 11, 12))  # the news run's own last step
        publish.publish_due(self.dir, self.at(28, 11, 13))  # and a wake right behind it
        self.assertEqual(self.meta.facebook, ["28 news 0"])

    def test_fewer_news_posts_leave_the_debate_for_the_morning(self):
        self.batch(28, news=1)
        self.assertEqual([self.wake(28, hour)[1] for hour in (11, 15, 19)], [["28 news 0"], [], []])
        self.assertEqual(self.wake(29, 7)[1], ["28 debate"])

    def test_no_debate_yesterday(self):
        self.batch(28, debate=False)
        self.assertEqual((self.wake(29, 7)[0], self.wake(29, 8)[0]), ("nothing", "news"))

    def test_refused_post_catches_up_without_the_next_one_early(self):
        self.batch(28)
        self.meta.fail["photo"] = [Reply(NO, 400)]
        self.wake(28, 11)
        self.assertEqual(self.wake(28, 12)[1], ["28 news 0"])
        self.assertEqual(self.wake(28, 15)[1], ["28 news 1"])


class SystemUser(Case):
    PAGE = {"id": "P", "name": "Page", "access_token": TOKEN + "-page",
            "instagram_business_account": {"id": "I", "username": "ig"}}
    NOT_A_PAGE = {"error": {"message": "nonexisting field (instagram_business_account)", "code": 100}}

    def test_uses_the_page_token(self):
        self.meta.fail["me"], self.meta.pages = [Reply(self.NOT_A_PAGE, 400)], [dict(self.PAGE)]
        page, instagram, token = meta.accounts(TOKEN)
        self.assertEqual((page["id"], instagram["id"], token), ("P", "I", TOKEN + "-page"))
        self.assertNotIn("access_token", page)

    def test_several_pages_need_a_choice(self):
        self.meta.pages = [dict(self.PAGE), {**self.PAGE, "id": "Q"}]
        self.meta.fail["me"] = [Reply(self.NOT_A_PAGE, 400)] * 2
        with self.assertRaises(meta.MetaError):
            meta.accounts(TOKEN)
        os.environ["META_PAGE_ID"] = "Q"
        self.assertEqual(meta.accounts(TOKEN)[0]["id"], "Q")

    def test_bad_token_is_said_plainly(self):
        self.meta.fail["me"] = [Reply(NO, 400)]
        with self.assertRaisesRegex(meta.MetaError, "190"):
            meta.accounts(TOKEN)


class Reels(Case):
    def reel(self):
        folder = self.dir / "2026-12-28-reel"
        folder.mkdir()
        (folder / "reel.mp4").write_bytes(b"video")
        self.status = folder / "status.json"
        self.status.write_text(json.dumps({"date": "2026-12-28", "caption": "reel", "title": "T", "state": "waiting"}))

    def state(self):
        return json.loads(self.status.read_text())

    def test_posts(self):
        self.reel()
        reelpost.post_now(self.dir, "2026-12-28")
        self.assertEqual(self.state()["state"], "posted")
        self.assertEqual((self.meta.facebook, self.meta.instagram), (["reel"], ["reel"]))
        self.assertIn("facebook.com/reel/V1", self.told[0])

    def test_half_posted_is_finished_later(self):
        self.reel()
        self.meta.fail["create"] = [Reply(NO, 400)]
        reelpost.post_now(self.dir, "2026-12-28")
        self.assertEqual(self.state()["state"], "approved")
        self.assertEqual(tick.decide_afternoon(dt.datetime.now(dt.UTC), self.state()), "check")
        self.assertTrue(reelpost.retry_approved(self.dir))
        self.assertEqual(self.state()["state"], "posted")
        self.assertEqual((self.meta.facebook, self.meta.instagram), (["reel"], ["reel"]))
        self.assertFalse(reelpost.retry_approved(self.dir))

    def test_never_shown_as_published_is_unsure(self):
        self.reel()
        self.meta.fail["video"] = [Reply({"status": {"video_status": "processing"}})] * 40
        reelpost.post_now(self.dir, "2026-12-28")
        self.assertEqual(self.meta.calls.count("reel finish"), 1)
        self.assertEqual(self.state()["unsure"], ["facebook"])

    def test_make_still_works(self):
        self.reel()
        os.environ["PUBLISH_VIA"] = ""
        with mock.patch.object(requests, "post", return_value=Reply({})), \
                mock.patch.object(reelpost.make, "last_run_status", return_value=(1, "", None)):
            reelpost.post_now(self.dir, "2026-12-28")
        self.assertEqual((self.state()["state"], self.state()["make_result"]), ("sent to Make", "ok"))
        self.assertEqual(self.meta.calls, [])


class TokenWatch(Case):
    def watch(self, lost="", **fail):
        self.meta.lost, self.meta.fail = lost, fail
        self.told.clear()
        try:
            publish.watch_meta()
        except SystemExit:
            return self.told[0]
        self.assertEqual(self.told, [])
        return ""

    def test_quiet_while_all_is_well(self):
        self.assertEqual(self.watch(), "")
        self.assertEqual(set(self.meta.calls), {"me", "permissions"})  # nothing is posted

    def test_warns(self):
        self.assertIn("missing these permissions: instagram_basic", self.watch("instagram_basic"))
        self.assertIn("Invalid token", self.watch(me=[Reply(NO, 400)]))

    def test_a_hiccup_or_an_unanswered_detail_is_no_alarm(self):
        self.assertEqual(self.watch(me=[Reply(BUSY, 400)] * 3), "")
        self.assertEqual(self.watch(permissions=[Reply(ODD, 400)]), "")

    def test_checked_once_in_the_evening(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(tick, "_queued_posts", return_value=None), \
                mock.patch.object(tick, "_todays_reel", return_value=None), mock.patch.object(tick, "dt") as clock:
            clock.UTC, clock.timedelta = dt.UTC, dt.timedelta
            for hour, due in ((17, "false"), (18, "true"), (19, "false")):  # 20:00 in Israel is 18:00 UTC in winter
                out = Path(folder) / str(hour)
                clock.datetime.now.return_value = dt.datetime(2026, 12, 30, hour, tzinfo=dt.UTC)
                with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(out)}):
                    tick.main()
                self.assertIn(f"token={due}", out.read_text())


class Telegram(unittest.TestCase):
    def test_dropped_connection_does_not_raise(self):
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"}), mock.patch("time.sleep"), \
                mock.patch.object(requests, "post", side_effect=requests.ConnectionError) as post:
            notify.send_text("hi")
        self.assertEqual(post.call_count, 3)

    def send_posts(self, answers, schedule):
        with tempfile.TemporaryDirectory() as folder, mock.patch("time.sleep"), \
                mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"}), \
                mock.patch.object(requests, "post", side_effect=answers) as post:
            image = Path(folder) / "post-1.jpg"
            image.write_bytes(b"jpg")
            try:
                notify.send_posts([{"image": str(image), "caption": "one"}, {"image": str(image), "caption": "two"}], schedule)
            finally:
                self.calls = [(call.args[0].rsplit("/", 1)[1], (call.kwargs["files"] or {}).get("photo"))
                              for call in post.call_args_list]

    def test_a_drop_in_the_middle_is_tried_again_with_the_whole_photo(self):
        drop = requests.ConnectionError
        self.send_posts([mock.Mock(), drop, mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock()], ["11:00", "15:00"])
        text, photo = ("sendMessage", None), ("sendPhoto", ("post.jpg", b"jpg"))
        self.assertEqual(self.calls, [text, photo, photo, text, photo, text])

    def test_telegram_down_stops_only_posts_that_wait_for_the_owner(self):
        self.send_posts(requests.ConnectionError, ["11:00", "15:00"])
        self.assertEqual(len(self.calls), 3)  # gives up after the first message
        with self.assertRaises(SystemExit):
            self.send_posts(requests.ConnectionError, None)


if __name__ == "__main__":
    unittest.main()
