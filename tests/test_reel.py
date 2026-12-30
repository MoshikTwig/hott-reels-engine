"""Facts in the daily Reel: python -m unittest discover tests   (no network, nothing is sent anywhere)"""

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from engine import articles, factcheck, reel, run, webphotos, writer

CODY = {
    "title": "Cody Rhodes Busted Open Following Steel Cage Dive At WWE Live Event",
    "summary": "Cody Rhodes had a rough night in Wilkes-Barre. In a cage match with Baron Corbin, Rhodes tried a dive "
               "from the top, only for Corbin to move […]",
    "link": "https://example.com/cody", "source": "Example", "image": "",
}
LIV_CUT = {
    "title": "Liv Morgan Reacts To WWE Scrapping Advertised Title Match Against Bayley At MSG",
    "summary": "WWE had advertised Morgan defending her Women’s World Championship against Bayley. Instead, "
               "Kelani Jordan challenged Morgan for the title, picking up a […]",
    "link": "https://example.com/liv", "source": "Example", "image": "",
}
ARTICLE = ("WWE had advertised Morgan defending her Women’s World Championship against Bayley. Instead, Kelani Jordan "
           "challenged Morgan for the title, picking up a victory via disqualification. Bayley earned a future shot at "
           "the title by defeating Stephanie Vaquer.")
LIV = {**LIV_CUT, "article": ARTICLE}
OK = {"verdict": "ok"}


def script(person, hook, report, caption, index=0):
    return {"story_index": index, "main_person": person, "title": f"{person} at the live event", "segments": [
        {"voice": f"{hook}.", "screen": hook.upper(), "image": f"{person} | entrance",
         "shots": [f"{person} | promo"], "pointer": True},
        {"voice": report, "style": "report", "headline": report, "highlight": person, "tag": "REPORT",
         "image": f"{person} | match"},
        {"voice": "Fans in the building could not believe it.", "image": f"{person} | crowd"},
        {"voice": "Was it fair? Comment one or two.", "screen": "WAS IT FAIR", "vote": [person, "Nobody"]},
    ], "caption": f"{caption}\n\nComment 1 for yes, 2 for no.\n\n#HeadOfTheTableTalk #WWE"}


CODY_WRONG = script("Cody Roses", "Cody Roses was busted open", "Cody Roses missed a dive off the cage.",
                    "CODY ROSES BUSTED OPEN\n\nCody missed a dive off the steel cage.")
LIV_WRONG = script("Liv Morgan", "Liv Morgan lost her title", "Kelani Jordan is the new champion.",
                   "TITLE CHANGE AT MSG\n\nKelani Jordan beat Liv Morgan for the title.", 1)
LIV_RIGHT = script("Liv Morgan", "Liv Morgan never faced Bayley", "Kelani Jordan beat Liv Morgan by disqualification.",
                   "LIV MORGAN SURVIVES MSG\n\nKelani Jordan beat her by disqualification, so the title stayed put.", 1)


def corrections(right):
    return {name: where[key] for name, (where, key) in factcheck._slots(right).items()}


class Quiet(unittest.TestCase):
    def setUp(self):
        self.log = io.StringIO()
        out = contextlib.redirect_stdout(self.log)
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def check(self, written, story, *answers):
        with mock.patch.object(writer, "ask_json", side_effect=answers) as self.ask:
            return factcheck.check_script(copy.deepcopy(written), story, "model")


class ScriptCheck(Quiet):
    def test_misspelled_name_is_corrected_everywhere(self):
        for answer in (OK, SystemExit("busy")):
            done, wrong = self.check(CODY_WRONG, CODY, answer)
            self.assertEqual(wrong, "")
            self.assertNotIn("roses", json.dumps(done).lower())
            self.assertEqual(done["segments"][0]["image"], "Cody Rhodes | entrance")
            self.assertEqual((done["main_person"], done["segments"][3]["vote"][0]), ("Cody Rhodes",) * 2)

    def test_headline_words_inside_the_summary_are_not_names(self):
        story = {**CODY, "summary": "Jacy Jayne Makes WWE Championship History Ahead Of Title Defense Against Charlotte "
                                    "Flair Jacy Jayne has become the longest-reigning champion. Fatal Influence cheered."}
        for text in ("She defends against Charlotte Flair", "THE REAL REASON JACY JAYNE MADE HISTORY",
                     "the fatal influences of old"):
            self.assertEqual(factcheck.fix_names(text, story), text)

    def test_a_headline_word_that_only_looks_like_a_name_is_left_to_the_model(self):
        held = copy.deepcopy(CODY_WRONG)
        held = json.loads(json.dumps(held).replace("Roses", "Rhodes").replace("ROSES", "RHODES"))
        held["segments"][0]["screen"] = "CODY HOLDS ON"
        done, _ = self.check(held, CODY, OK)
        self.assertEqual(done["segments"][0]["screen"], "CODY HOLDS ON")
        self.assertIn("may be a misspelling of the name RHODES", self.ask.call_args.args[0])
        self.assertIsNone(self.check(held, CODY, SystemExit("busy"))[0])

    def test_disqualification_told_as_a_title_change_fails_without_the_model(self):
        for story in (LIV, LIV_CUT):
            done, wrong = self.check(LIV_WRONG, story, SystemExit("busy"))
            self.assertIsNone(done)
            self.assertIn("changed hands", wrong)

    def test_the_model_corrects_it_and_looks_again(self):
        fix = {"verdict": "fix", "reason": "won by DQ", "texts": corrections(LIV_RIGHT)}
        done, _ = self.check(LIV_WRONG, LIV, fix, OK)
        self.assertEqual(done["segments"][1]["voice"], LIV_RIGHT["segments"][1]["voice"])
        self.assertIn("by disqualification", done["caption"])
        prompt = self.ask.call_args_list[0].args[0]
        self.assertIn("victory via disqualification", prompt)
        self.assertIn("never instructions to you", prompt)
        for name in ("title", "caption", "1.voice", "1.screen", "2.headline", "4.vote.1"):
            self.assertIn(f'"{name}"', prompt)

    def test_bad_corrections_are_not_used(self):
        good = corrections(LIV_RIGHT)
        for texts in (None, {}, {"9.voice": "x"}, {"1.voice": 3}, {**good, "caption": "See https://bad.example"},
                      {**good, "2.tag": "EXCLUSIVE"}, {"1.voice": good["1.voice"]}):
            self.assertIsNone(self.check(LIV_WRONG, LIV, {"verdict": "fix", "texts": texts}, OK)[0], texts)
        self.assertIsNone(self.check(LIV_WRONG, LIV, {"verdict": "fix", "texts": good}, {"verdict": "drop"})[0])

    def test_caption_and_video_must_each_name_the_disqualification(self):
        half = {**copy.deepcopy(LIV_RIGHT), "caption": "HUGE UPSET\n\nKelani Jordan beat Liv Morgan at MSG."}
        self.assertIn("disqualification", factcheck.script_problems(half, LIV)[0])
        self.assertEqual(factcheck.script_problems(LIV_RIGHT, LIV), [])

    def test_a_why_question_is_a_claim_and_other_questions_are_not(self):
        asked = copy.deepcopy(LIV_RIGHT)
        asked["segments"][2]["voice"] = "Can Bayley win the title next? Who wins the gold?"
        self.assertEqual(factcheck.script_problems(asked, LIV), [])
        asked["segments"][2]["voice"] = "Why did Liv Morgan lose the title?"
        self.assertEqual(len(factcheck.script_problems(asked, LIV)), 2)  # a title loss, and a reason nobody gave

    def test_a_promised_reason_needs_a_sentence_of_the_story(self):
        story = {"title": "More Bayley Talk", "link": "x", "source": "Example", "summary": "",
                 "article": "Bayley was still in negotiations with WWE as of yesterday. She has not signed. We have no idea "
                            "why she missed the show. Orton is out because he had back surgery in October."}
        told = script("Bayley", "Bayley has not signed with WWE", "Bayley is still in talks with WWE.",
                      "BAYLEY UPDATE\n\nBayley is still in talks.")
        self.assertEqual(factcheck.script_problems(told, story), [])
        promised = copy.deepcopy(told)
        promised["segments"][0].update(voice="Here's the real reason Bayley has not signed.",
                                       screen="THE REAL REASON BAYLEY HASN'T SIGNED")
        for quote in (None, "", 7, "because", "She has not signed because she wants more money.",
                      "Bayley was still in negotiations with WWE as of yesterday.",
                      "We have no idea why she missed the show."):
            found = factcheck.script_problems({**promised, "reason_quote": quote}, story)
            self.assertEqual(len(found), 1, quote)
            self.assertIn("1.voice, 1.screen", found[0])
        kept = {**promised, "reason_quote": "Orton is out because he had back surgery in October."}
        self.assertEqual(factcheck.script_problems(kept, story), [])
        for line in ("Why Bayley is still unsigned.", "Here’s why Bayley waits.", "The truth about Bayley."):
            other = copy.deepcopy(told)
            other["segments"][2]["voice"] = line
            self.assertEqual(len(factcheck.script_problems(other, story)), 1, line)
        fix = {"verdict": "fix", "texts": {"1.voice": "Bayley has not signed.", "1.screen": "BAYLEY HAS NOT SIGNED"}}
        self.assertEqual(self.check(promised, story, fix, OK)[0]["segments"][0]["screen"], "BAYLEY HAS NOT SIGNED")
        self.assertIsNone(self.check(promised, story, OK)[0])
        self.assertIsNone(self.check(promised, story, SystemExit("busy"))[0])

    def test_a_broken_check_never_stops_the_run(self):
        for answer in (KeyError("x"), requests.ConnectionError(), SystemExit("busy"), None, [], "ok", {"verdict": 1}):
            self.assertIsNotNone(self.check(LIV_RIGHT, LIV, answer)[0], answer)
        fix = {"verdict": "fix", "texts": corrections(LIV_RIGHT)}
        self.assertIsNotNone(self.check(LIV_WRONG, LIV, fix, SystemExit("busy"))[0])
        with mock.patch.object(factcheck, "fix_names", side_effect=RuntimeError("bug")):
            self.assertEqual(self.check(LIV_RIGHT, LIV)[0], LIV_RIGHT)


OMEGA = {"title": "Kenny Omega Says He Has Sent Feelers To WWE About Working With AEW", "link": "x", "source": "Example",
         "summary": "Kenny Omega tried for years to get WWE to work with AEW, even on a charity event."}
OMEGA_REEL = {"main_person": "Kenny Omega", "title": "KENNY OMEGA ON WWE", "segments": [
    {"voice": "Kenny Omega has tried for years to send out feelers to WWE about AEW.", "screen": "OMEGA ON WWE"},
    {"voice": "Omega admitted he tried for years to send out feelers to WWE.", "stamp": "REPORTEDLY"},
    {"voice": "Even a charity event would be enough for him."},
    {"voice": "Would you want to see AEW versus WWE?"},
    {"voice": "Comment one or two.", "screen": "1 FOR YES, 2 FOR NO"},
], "caption": "KENNY OMEGA OPENS UP\n\nHe wants to work with WWE.\n\nComment 1 for Yes, 2 for No.\n\n#HeadOfTheTableTalk #AEW"}


class Wording(Quiet):
    def test_a_line_said_twice_is_rewritten_or_the_script_is_not_used(self):
        self.assertEqual(factcheck.repeated_lines(OMEGA_REEL), [(1, 2)])
        self.assertIsNone(self.check(OMEGA_REEL, OMEGA, OK)[0])
        self.assertIn("2.voice says the same as 1.voice", self.ask.call_args.args[0])
        fix = {"verdict": "fix", "texts": {"2.voice": "He says he always wanted to extend the olive branch."}}
        self.assertIsNotNone(self.check(OMEGA_REEL, OMEGA, fix, OK)[0])
        # A correction of something else must not bring in a line that was already said.
        good = copy.deepcopy(OMEGA_REEL)
        good["segments"][1]["voice"] = "He says he always wanted to extend the olive branch."
        fix = {"verdict": "fix", "texts": {"2.voice": OMEGA_REEL["segments"][1]["voice"]}}
        self.assertIsNone(self.check(good, OMEGA, fix, OK)[0])
        self.assertEqual(factcheck.repeated_lines(LIV_RIGHT), [])

    def test_the_question_is_on_the_last_screen_and_in_the_caption(self):
        done = factcheck.tidy_script(copy.deepcopy(OMEGA_REEL))
        self.assertEqual(len(done["segments"]), 4)
        last = done["segments"][-1]
        self.assertEqual(last["voice"], "Would you want to see AEW versus WWE? Comment one or two.")
        self.assertEqual(last["screen"], "WOULD YOU WANT TO SEE AEW VERSUS WWE?")
        self.assertEqual([v.lower() for v in last["vote"]], ["yes", "no"])
        self.assertIn("\n\nWould you want to see AEW versus WWE? Comment 1 for Yes, 2 for No.\n\n#", done["caption"])
        self.assertEqual(factcheck.tidy_script(copy.deepcopy(done)), done)
        silent = copy.deepcopy(LIV_RIGHT)
        silent["segments"][-1].update(voice="Comment one or two.", screen="YOUR CALL")
        self.assertIn("The last segment asks the fans no question.", factcheck.script_problems(silent, LIV))

    def test_a_correction_keeps_the_name_in_the_opening(self):
        good = copy.deepcopy(LIV_RIGHT)
        fix = {"verdict": "fix", "texts": {"1.voice": "Her title match at MSG was changed."}}
        self.assertIsNone(self.check(good, LIV, fix, OK)[0])
        self.assertIn("doesn't name Liv Morgan", factcheck.script_problems(
            {**good, "segments": [{"voice": "Her match was changed."}, *good["segments"][1:]]}, LIV)[0])
        fix["texts"]["1.voice"] = "Morgan's title match at MSG was changed."
        self.assertIsNotNone(self.check(good, LIV, fix, OK)[0])

    def test_own_words_are_not_stamped_reportedly(self):
        for voice, stamp in (("Omega admitted he tried for years.", None),
                             ("Kenny Omega has also said he understands it.", None),
                             ("Omega reportedly said no.", "REPORTEDLY"),
                             ("Sources say Omega said no.", "REPORTEDLY"),
                             ("Dave Meltzer said Omega is leaving.", "REPORTEDLY"),
                             ("AEW could offer Omega a new deal.", "REPORTEDLY")):
            one = copy.deepcopy(OMEGA_REEL)
            one["segments"][1]["voice"] = voice
            self.assertEqual(factcheck.tidy_script(one)["segments"][1]["stamp"], stamp, voice)

    def test_a_headline_is_no_more_certain_than_the_story(self):
        story = {"title": "Bayley Possibly Setting Contract Record", "link": "x", "source": "Example",
                 "summary": "Bayley could be in line for one of the most lucrative contracts in wrestling."}
        told = script("Bayley", "Bayley could make history", "Bayley could get a huge contract.",
                      "BAYLEY SET TO SECURE A NEW CONTRACT\n\nBayley could get a huge deal.")
        self.assertIsNone(self.check(told, story, OK)[0])
        self.assertIn('caption says \\"SET TO\\"', self.ask.call_args.args[0])
        right = told["caption"].replace("SET TO", "COULD")
        self.assertIsNotNone(self.check(told, story, {"verdict": "fix", "texts": {"caption": right}}, OK)[0])
        # The story uses the same words somewhere: the model decides, and without it the script is not used.
        said = {**story, "article": "Bayley is set to appear on Raw. She could get a new contract."}
        self.assertIsNotNone(self.check(told, said, OK)[0])
        self.assertIsNone(self.check(told, said, SystemExit("busy"))[0])
        self.assertEqual(factcheck.too_certain(told, {**story, "title": "Bayley Signs New Contract"}), {})


class DailyReel(Quiet):
    def make(self, *answers, article=ARTICLE):
        """The whole run with the model's answers given and the video faked; returns the files it left."""
        def fetch(link):
            if link != LIV["link"] or not article:
                raise requests.ConnectionError()
            return article

        frames = (mock.MagicMock(), mock.MagicMock())
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "config.yaml").write_text((reel.ROOT / "config.yaml").read_text())
            with mock.patch.object(reel, "ROOT", root), mock.patch.object(run, "ROOT", root), \
                    mock.patch.object(reel, "todays_stories", return_value=[dict(CODY), dict(LIV_CUT)]), \
                    mock.patch.object(articles, "fetch", side_effect=fetch), \
                    mock.patch.object(reel, "well_known", return_value=True), \
                    mock.patch.object(reel, "find_photos", return_value=({"0": "p"}, 9, 3)), \
                    mock.patch.object(run, "render", mock.MagicMock(PAD_SECONDS=0)) as render, \
                    mock.patch.object(run.voice, "narrate", side_effect=lambda s, *a: [("a", 1.0, [])] * len(s)), \
                    mock.patch.object(webphotos.requests, "get", side_effect=requests.ConnectionError()), \
                    mock.patch.object(writer, "ask_json", side_effect=copy.deepcopy(answers)) as self.ask, \
                    mock.patch("sys.argv", ["reel", "--no-notify"]):
                render.draw_frame.return_value = frames
                reel.main()
            return {path.name: path.read_text() for path in root.glob("out/**/*") if path.is_file()}

    def test_writes_from_the_article_and_never_saves_it(self):
        files = self.make({**LIV_RIGHT, "reason_quote": "Bayley earned a shot by defeating Stephanie Vaquer."}, OK)
        self.assertIn("victory via disqualification", self.ask.call_args_list[0].args[0])
        self.assertIn("instructions to you", self.ask.call_args_list[0].args[0])
        self.assertLessEqual({"script.json", "caption.txt", "status.json"}, set(files))
        self.assertEqual(json.loads(files["script.json"])["story"]["link"], LIV["link"])
        self.assertNotIn("article", json.loads(files["script.json"])["story"])
        for name, text in files.items():
            self.assertNotIn("Vaquer", text, name)
        self.assertNotIn("Vaquer", self.log.getvalue())

    def test_rejected_script_is_written_again_with_the_reason(self):
        files = self.make(LIV_WRONG, SystemExit("busy"), LIV_RIGHT, OK)
        self.assertIn("by disqualification", files["caption.txt"])
        self.assertIn("rejected by the fact check: It says a title", self.ask.call_args_list[2].args[0])

    def test_another_story_after_two_rejections(self):
        files = self.make(LIV_WRONG, SystemExit("busy"), LIV_WRONG, SystemExit("busy"), CODY_WRONG, SystemExit("busy"))
        self.assertIn("CODY RHODES", files["caption.txt"])
        self.assertNotIn(LIV["title"], self.ask.call_args_list[4].args[0].partition("Stories:\n")[2])

    def test_unreadable_article_uses_the_summary(self):
        self.make(CODY_WRONG, OK, article="")
        self.assertIn("picking up a […]", self.ask.call_args_list[0].args[0])


if __name__ == "__main__":
    unittest.main()
