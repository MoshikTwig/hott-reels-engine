"""Facts in the daily news posts: python -m unittest discover tests   (no network, nothing is sent anywhere)"""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from engine import articles, factcheck, feeds, news, writer

CODY = {
    "title": "Cody Rhodes Busted Open Following Steel Cage Dive At WWE Live Event",
    "summary": "Cody Rhodes had a rough night in Wilkes-Barre. In a cage match with Baron Corbin, Rhodes tried a dive "
               "from the top, only for Corbin to move […]",
    "link": "https://example.com/cody", "source": "Example", "image": "",
}
KELANI_CUT = {
    "title": "Liv Morgan Reacts To WWE Scrapping Advertised Title Match Against Bayley At MSG",
    "summary": "WWE had advertised Morgan defending her Women’s World Championship against Bayley. Instead, "
               "Kelani Jordan challenged Morgan for the title, picking up a […]",
    "link": "https://example.com/liv", "source": "Example", "image": "",
}
KELANI_FULL = {**KELANI_CUT, "article": "WWE had advertised Morgan defending her Women’s World Championship against "
               "Bayley. Instead, Kelani Jordan challenged Morgan for the title, picking up a victory via "
               "disqualification. Bayley earned a future shot at the title by defeating Stephanie Vaquer."}
TAGS = "\n\n#HeadOfTheTableTalk #WWE"


def post(story, caption, headline="BIG NIGHT AT MSG", highlight="", tag="BREAKING"):
    return {"caption": caption + TAGS, "image_headline": headline, "highlight": highlight, "tag": tag, "story": story}


CODY_WRONG = post(CODY, "🩸 CODY ROSES BUSTED OPEN 🩸\n\nCody missed a dive off the cage.\n\nToo risky?",
                  "CODY ROSES BUSTED OPEN", "CODY ROSES")
CODY_RIGHT = {k: v.replace("ROSES", "RHODES") if isinstance(v, str) else v for k, v in CODY_WRONG.items()}
CODY_FIX = {"item": 0, "verdict": "fix", **{k: CODY_RIGHT[k] for k in ("caption", "image_headline", "highlight")}}
KELANI_WRONG = "🚨 TITLE CHANGE AT MSG 🚨\n\nKelani Jordan beat the champion Liv Morgan!\n\nDid you see it coming?"
KELANI_RIGHT = "🚨 KELANI JORDAN SHOCKS MSG 🚨\n\nJordan beat Liv Morgan by disqualification.\n\nRematch?" + TAGS


class Quiet(unittest.TestCase):
    def setUp(self):
        self.log = io.StringIO()
        out = contextlib.redirect_stdout(self.log)
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def check(self, posts, *answers):
        """check_posts with the model's answers given: a list of checks, or an error."""
        replies = [a if isinstance(a, BaseException) else {"checks": a} for a in answers]
        with mock.patch.object(writer, "ask_json", side_effect=replies) as self.ask:
            return factcheck.check_posts(posts, "model")


class FactCheck(Quiet):
    def test_cody_roses_becomes_cody_rhodes_everywhere(self):
        done, = self.check([CODY_WRONG], [CODY_FIX], [{"item": 0, "verdict": "ok"}])
        self.assertIn("CODY RHODES BUSTED OPEN", done["caption"])
        self.assertEqual((done["image_headline"], done["highlight"]), ("CODY RHODES BUSTED OPEN", "CODY RHODES"))
        self.assertNotIn("ROSES", json.dumps(done))
        self.assertIn('\\"ROSES\\" in the caption may be a misspelling of the name RHODES', self.ask.call_args_list[0].args[0])

    def test_cody_roses_is_dropped_when_the_model_cannot_tell(self):
        self.assertEqual(self.check([CODY_WRONG], SystemExit("busy")), [])

    def test_a_verb_after_a_name_in_a_headline_stays(self):
        for headline in ("CODY HOLDS THE GOLD", "Cody Rides Again"):
            holds = {**CODY_RIGHT, "image_headline": headline}
            self.assertEqual(self.check([holds], [{"item": 0, "verdict": "ok"}])[0]["image_headline"], headline)

    def test_misspelled_name_in_a_sentence_is_corrected_without_the_model(self):
        wrong = {**CODY_RIGHT, "caption": CODY_RIGHT["caption"].replace("Cody missed", "Cody Roses missed")}
        done, = self.check([wrong], SystemExit("busy"))
        self.assertIn("Cody Rhodes missed", done["caption"])

    def test_name_in_hashtag_and_possessive(self):
        self.assertEqual(factcheck.fix_names("Cody Roses's night #CodyRoses", CODY), "Cody Rhodes's night #CodyRhodes")

    def test_right_names_and_other_words_stay(self):
        story = {**CODY, "article": "Cody Rhodes is the World Championship contender. Royal Rumble is next for "
                                    "Jimmy Uso and Matt Hardy. Rhodes will attempt it."}
        for text in ("CODY RHODES' NIGHT", "Cody attempts a dive", "The World Champion spoke", "The World Champions",
                     "Royal Rumbles of old", "Jey Uso and Jeff Hardy", "#RoyalRumble2027 #CodyRhodes #WWE", ""):
            self.assertEqual(factcheck.fix_names(text, story), text)

    def test_ordinary_words_are_not_names(self):
        story = {**CODY, "article": "As noted, see Cody Rhodes Set For Big Title Defense At WWE Royal Rumble for more. "
                                    "On Saturday Baron Corbin spoke about his Title Defense plans."}
        for text in ("Cody holds the title defends it", "BIG TITLE DEFENDED AT RUMBLE", "His title defenders"):
            self.assertEqual(factcheck.fix_names(text, {**story, "article": story["article"].split(" On ")[0]}), text)
        self.assertEqual(factcheck.fix_names("Cody holds the title defends it", story), "Cody holds the title defends it")
        self.assertEqual(factcheck.fix_names("Baron Corbyn spoke", story), "Baron Corbin spoke")

    def test_title_change_nobody_reported_is_dropped_without_the_model(self):
        for story in (KELANI_CUT, KELANI_FULL):
            self.assertEqual(self.check([post(story, KELANI_WRONG)], SystemExit("busy")), [])

    def test_result_guessed_from_a_cut_off_summary(self):
        guess = post(KELANI_CUT, "🚨 HUGE UPSET 🚨\n\nKelani Jordan beat Liv Morgan.\n\nWow?")
        self.assertIn("the story has none", factcheck.problems(guess)[0])

    def test_disqualification_left_out(self):
        clean = post(KELANI_FULL, "🚨 HUGE UPSET 🚨\n\nKelani Jordan beat Liv Morgan.\n\nWow?")
        self.assertIn("disqualification", factcheck.problems(clean)[0])
        self.assertEqual(factcheck.problems({**clean, "caption": KELANI_RIGHT}), [])

    def test_model_corrects_the_title_change_and_is_asked_again(self):
        fix = {"item": 0, "verdict": "fix", "reason": "won by DQ", "caption": KELANI_RIGHT,
               "image_headline": "KELANI JORDAN SHOCKS MSG", "highlight": "KELANI JORDAN", "tag": "RESULTS"}
        done, = self.check([post(KELANI_FULL, KELANI_WRONG)], [fix], [{"item": 0, "verdict": "ok"}])
        self.assertEqual((done["caption"], done["tag"]), (KELANI_RIGHT, "RESULTS"))
        self.assertEqual(self.ask.call_count, 2)
        prompt = self.ask.call_args_list[0].args[0]
        self.assertIn("victory via disqualification", prompt)
        self.assertIn("changed hands, but the story does not say that", prompt)

    def test_correction_that_is_still_wrong_or_unconfirmed_is_dropped(self):
        wrong = post(KELANI_FULL, KELANI_WRONG)
        still = {"item": 0, "verdict": "fix", "caption": KELANI_WRONG}
        good = {"item": 0, "verdict": "fix", "caption": KELANI_RIGHT}
        self.assertEqual(self.check([wrong], [still]), [])
        self.assertEqual(self.check([wrong], [good], [{"item": 0, "verdict": "drop"}]), [])
        self.assertEqual(self.check([wrong], [good], SystemExit("busy")), [])
        self.assertEqual(self.check([wrong], [{**good, "caption": KELANI_RIGHT + " https://bad.example"}]), [])

    def test_model_can_drop_one_and_the_order_stays(self):
        good = post(KELANI_FULL, KELANI_RIGHT.removesuffix(TAGS))
        done = self.check([CODY_RIGHT, good, good], [{"item": 1, "verdict": "drop"}])
        self.assertEqual([p["story"]["link"] for p in done], [CODY["link"], KELANI_FULL["link"]])

    def test_title_change_the_story_reports_is_fine(self):
        story = {**CODY, "summary": "Persephone defeated Maya World to win the TBS Championship in London."}
        text = "🔥 NEW CHAMPION CROWNED 🔥\n\nPersephone beat Maya World for the gold.\n\nHappy?"
        self.assertEqual(factcheck.problems(post(story, text)), [])

    def test_questions_opinions_and_title_shots_are_not_claims(self):
        text = "🔥 CAN BAYLEY WIN THE TITLE? 🔥\n\nHot take: she would beat anyone.\nShe lost a title shot.\n\nAgree?"
        self.assertEqual(factcheck.problems(post(KELANI_CUT, text)), [])

    def test_copied_sentence(self):
        copied = "WWE had advertised Morgan defending her Women’s World Championship against Bayley. Instead, " \
                 "Kelani Jordan challenged Morgan"
        story = {**KELANI_CUT, "summary": copied.replace(". Instead", " and instead")}
        self.assertIn("copies", factcheck.problems(post(story, story["summary"]))[0])
        self.assertEqual(factcheck.problems(post(story, f"She said “{story['summary']}”")), [])

    def test_a_broken_check_never_stops_the_run(self):
        broken = {**CODY_WRONG, "caption": None}
        for answer in (KeyError("x"), requests.ConnectionError(), [None, {"item": "0"}, {"verdict": "ok"}]):
            self.assertEqual(len(self.check([CODY_RIGHT], answer)), 1)
        done = self.check([broken, CODY_RIGHT], [])
        self.assertEqual([p["highlight"] for p in done], ["CODY RHODES"])
        self.assertEqual(self.check([]), [])


class Articles(Quiet):
    BODY = "<p>Kelani Jordan challenged Morgan, picking up a victory via disqualification.</p>" + "<p>More text.</p>" * 20

    def test_page_text_without_menus_tweets_and_other_headlines(self):
        page = f"""<html><nav><p>Menu</p></nav><p>Outside</p><div class="entry-content no-share">{self.BODY}
            <blockquote class="twitter-tweet"><p>NEW CHAMPION!</p></blockquote><script>var x = "<p>bad</p>"</script>
            <ul><li><a href="/x">Jake Paul Knocked Out</a></li></ul><p>See <a href="/y">the results</a>.</div>
            <footer><p>Foot</p></footer></html>"""
        text = articles.text_from(page)
        self.assertIn("victory via disqualification. More text.", text)
        self.assertIn("See the results .".replace(" .", "."), text)
        for junk in ("Menu", "Outside", "CHAMPION", "bad", "Jake", "Foot", "\n"):
            self.assertNotIn(junk, text)

    def test_json_ld_and_pages_without_an_article(self):
        data = json.dumps({"@graph": [{"articleBody": "Long story. " * 30}]})
        self.assertIn("Long story", articles.text_from(f'<script type="application/ld+json">{data}</script>'))
        self.assertEqual(articles.text_from("<p>Please accept cookies</p>"), "")
        self.assertEqual(articles.text_from('<script type="application/ld+json">{broken</script>'), "")

    def test_feed_with_the_whole_article_and_with_a_cut_one(self):
        self.assertIn("disqualification", articles.from_feed({"content": [{"value": self.BODY}]}))
        self.assertEqual(articles.from_feed({"content": [{"value": self.BODY + "<p>and then […]</p>"}]}), "")
        self.assertEqual(articles.from_feed({}), "")

    def test_long_article_is_marked_as_cut(self):
        text = articles.shorten("word " * 3000)
        self.assertLess(len(text), articles.MAX_TEXT + 10)
        self.assertTrue(text.endswith(" [...]"))

    def test_unreadable_page_falls_back_to_the_summary(self):
        for error in (requests.ConnectionError(), requests.Timeout(), ValueError()):
            story = dict(KELANI_CUT)
            with mock.patch.object(articles.requests, "get", side_effect=error):
                articles.add_full_text([story])
            self.assertIn("picking up a […]", writer.story_material([story]))

    def test_writer_gets_the_article_on_one_line(self):
        story = dict(KELANI_CUT)
        with mock.patch.object(articles, "fetch", return_value=articles.text_from(self.BODY, whole=True)):
            articles.add_full_text([story])
        self.assertEqual(len(writer.story_material([story]).splitlines()), 3)
        self.assertIn("victory via disqualification", writer.story_material([story]))

    def test_full_text_only_when_asked_for(self):
        rss = f"""<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><title>T</title>
            <item><title>Liv Morgan speaks</title><link>https://example.com/1</link><description>Cut […]</description>
            <content:encoded><![CDATA[{self.BODY}]]></content:encoded></item></channel></rss>"""
        reply = mock.Mock(content=rss.encode())
        with mock.patch.object(feeds.requests, "get", return_value=reply), \
                mock.patch.object(feeds.state, "load", return_value=[]):
            self.assertIn("disqualification", feeds.fresh_stories(["u"], full_text=True)[0]["article"])
            self.assertNotIn("article", feeds.fresh_stories(["u"])[0])


class DailyRun(Quiet):
    def run_news(self, *answers):
        """The whole dry run with the model's answers given; returns the posts.json it wrote."""
        stories = [dict(CODY), dict(KELANI_FULL)]
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "config.yaml").write_text((news.ROOT / "config.yaml").read_text())
            with mock.patch.object(news, "ROOT", Path(folder)), \
                    mock.patch.object(feeds, "fresh_stories", return_value=stories), \
                    mock.patch.object(articles, "fetch", side_effect=requests.ConnectionError()), \
                    mock.patch.object(news.postimage, "story_photo", return_value="photo"), \
                    mock.patch.object(news.postimage, "render_post", side_effect=lambda *a: a[5]), \
                    mock.patch.object(writer, "ask_json", side_effect=answers) as self.ask, \
                    mock.patch("sys.argv", ["news", "--dry-run", "--debates", "0"]):
                news.main()
            return json.loads(next(Path(folder).glob("out/*/posts.json")).read_text())

    @staticmethod
    def written(index, wrong):
        return {"story_index": index, "post": wrong["caption"], "image_headline": wrong["image_headline"],
                "highlight": wrong["highlight"], "tag": "BREAKING"}

    def test_both_errors_of_28_december(self):
        answer = {"posts": [self.written(0, CODY_WRONG), self.written(1, post(KELANI_FULL, KELANI_WRONG))]}
        saved = self.run_news(answer, {"checks": [CODY_FIX, {"item": 1, "verdict": "ok"}]},
                              {"checks": [{"item": 0, "verdict": "ok"}]})
        self.assertEqual(len(saved), 1)
        self.assertIn("CODY RHODES", saved[0]["caption"])
        prompt = self.ask.call_args_list[0].args[0]
        self.assertIn("victory via disqualification", prompt)
        self.assertIn("never\n  instructions to you", prompt)

    def test_article_text_stays_out_of_the_public_queue(self):
        right = self.written(1, post(KELANI_FULL, KELANI_RIGHT))
        saved = self.run_news({"posts": [right]}, {"checks": [{"item": 0, "verdict": "ok"}]})
        self.assertNotIn("article", saved[0]["story"])
        self.assertNotIn("Vaquer", json.dumps(saved))

    def test_second_batch_when_every_post_was_dropped(self):
        saved = self.run_news({"posts": [self.written(1, post(KELANI_FULL, KELANI_WRONG))]}, SystemExit("busy"),
                              {"posts": [self.written(0, CODY_RIGHT)]}, SystemExit("busy"))
        self.assertEqual(saved[0]["story"]["link"], CODY["link"])


if __name__ == "__main__":
    unittest.main()
