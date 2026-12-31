"""The script writer against a simulated Gemini: quotas, retired models and untidy answers."""

import json
import unittest
from unittest import mock

from engine import faces, reel, webphotos, writer

GOOD = {"story_index": 0, "main_person": "Liv Morgan", "title": "T", "caption": "HEADLINE\n\nEnough words for a caption here. #WWE",
        "segments": [{"voice": "This is the real reason", "screen": "THE REAL REASON", "image": "Liv Morgan | belt"},
                     {"voice": "It was reported", "screen": None, "style": "report", "headline": None},
                     {"voice": "Then this", "screen": None, "image": None},
                     {"voice": "Agree?", "screen": None, "vote": ["Yes", "No"]}]}
STORIES = [{"title": "Liv Morgan Reacts", "summary": "Liv Morgan spoke.", "source": "S", "link": "L"}]


class Answer:
    def __init__(self, status=200, body=None):
        self.status_code, self.ok, self.body, self.text = status, status < 400, body, str(body)

    def json(self):
        return self.body

    def raise_for_status(self):
        pass


def says(text):
    return Answer(200, {"candidates": [{"content": {"parts": [{"text": text}]}}]})


def quota(limit, delay):
    return Answer(429, {"error": {"details": [{"violations": [{"quotaId": limit}]}, {"retryDelay": delay}]}})


class WriterTest(unittest.TestCase):
    def setUp(self):
        writer._resting.clear()
        self.asked, self.answers, self.listed = [], {}, []
        for patch in (mock.patch.dict("os.environ", {"GEMINI_API_KEY": "k"}),
                      mock.patch.object(writer.requests, "post", self.post),
                      mock.patch.object(writer.requests, "get", self.get)):
            patch.start()
            self.addCleanup(patch.stop)
        self.sleep = mock.patch.object(writer.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def post(self, url, **_):
        model = url.split("/")[-1].split(":")[0]
        self.asked.append(model)
        queue = self.answers.get(model) or [Answer(404)]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def get(self, url, **_):
        return Answer(200, {"models": [{"name": f"models/{n}", "supportedGenerationMethods": ["generateContent"]}
                                       for n in self.listed]})

    def test_daily_quota_is_not_retried_and_rests_for_the_next_story(self):
        self.answers = {"main": [quota("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "30s")],
                        writer.BACKUP_MODEL: [says('{"a": 1}')]}
        self.assertEqual(writer.ask_json("p", "main"), {"a": 1})
        writer.ask_json("p", "main")
        self.assertEqual(self.asked, ["main", writer.BACKUP_MODEL, writer.BACKUP_MODEL])
        self.sleep.assert_not_called()

    def test_minute_quota_waits_as_long_as_google_asks(self):
        self.answers = {"main": [quota("GenerateRequestsPerMinute", "37.5s"), says('{"a": 1}')]}
        self.assertEqual(writer.ask_json("p", "main"), {"a": 1})
        self.sleep.assert_called_once_with(38.5)

    def test_429_without_details_is_retried(self):
        self.answers = {"main": [Answer(429, "busy"), says('{"a": 1}')]}
        self.assertEqual(writer.ask_json("p", "main"), {"a": 1})

    def test_uses_the_models_google_lists_now(self):
        self.listed = ["gemini-9-flash", "gemini-9-flash-image", "gemini-9-pro"]
        self.answers = {"gemini-9-flash": [says('{"a": 1}')]}
        self.assertEqual(writer.ask_json("p", "main"), {"a": 1})
        self.assertEqual(self.asked, ["main", writer.BACKUP_MODEL, "gemini-9-flash"])

    def test_gives_up_when_nothing_answers(self):
        self.listed = ["a-flash", "b-flash", "c-flash", "d-flash", "e-flash"]
        with self.assertRaises(SystemExit):
            writer.ask_json("p", "main")
        self.assertEqual(len(self.asked), writer.MAX_MODELS)

    def test_impatient_call_tries_three_models_once_without_waiting(self):
        self.listed = ["a-flash", "b-flash", "c-flash"]
        self.answers = {name: [Answer(503)] for name in ("main", writer.BACKUP_MODEL, *self.listed)}
        with self.assertRaises(SystemExit):
            writer.ask_json("p", "main", temperature=0, patient=False)
        self.assertEqual(self.asked, ["main", writer.BACKUP_MODEL, "c-flash"])
        self.sleep.assert_not_called()

    def test_extra_data_after_the_answer(self):
        self.assertEqual(writer.parse_json('{"a": 1}\n}'), {"a": 1})
        self.assertEqual(writer.parse_json('```json\n{"a": "it\\\'s"}\n```'), {"a": "it\\'s"})

    def test_empty_fields_do_not_crash_the_reel(self):
        with mock.patch.object(writer, "ask_json", return_value=json.loads(json.dumps(GOOD))):
            script = reel.write_script(STORIES, "main")
        self.assertEqual([s["screen"] for s in script["segments"]], ["THE REAL REASON", "", "", ""])
        self.assertEqual(script["segments"][1]["headline"], "Liv Morgan Reacts")

    def test_unusable_scripts_are_reported_as_such(self):
        silent = json.loads(json.dumps(GOOD))
        silent["segments"][1]["voice"] = None
        for bad in ([], {}, {"segments": None}, {"segments": ["a", "b", "c"]}, silent):
            with mock.patch.object(writer, "ask_json", return_value=bad), self.assertRaises(writer.BadScript):
                reel.write_script(STORIES, "main")

    def test_every_news_site_is_asked_until_enough_photos_name_the_person(self):
        site = Answer(200, [{"title": {"rendered": "Someone else"}, "link": "",
                             "_embedded": {"wp:featuredmedia": [{"source_url": "u"}]}}] * 20)
        with mock.patch.object(webphotos.requests, "get", return_value=site) as get:
            webphotos.news_sites("Liv Morgan")
        self.assertEqual(get.call_count, len(webphotos.WP_SITES))

    def reference_from(self, photo, name="Liv Morgan", extract=""):
        """The file the reference face is read from, when Wikipedia leads with `photo` and Commons search is down."""
        page = {"type": "standard", "description": "wrestler", "extract": extract, "originalimage": {"source": photo}}
        listed = {"query": {"pages": {"1": {"index": 0, "title": "File:Liv Morgan 2024.jpg", "imageinfo": [
            {"thumburl": "https://x/Liv_Morgan_2024.jpg", "width": 900, "height": 900}]}}}}

        def get(url, params=None, **_):
            if "commons" not in url:
                return Answer(200, page)
            return Answer(200, listed if params["generator"] == "allimages" else {"error": {"code": "too-busy"}})

        faces._references.clear()
        with mock.patch.object(faces.requests, "get", get), mock.patch.object(faces, "available", return_value=True), \
                mock.patch.object(faces, "_one_face", side_effect=lambda source, strict: source):
            return faces.reference(name)

    def test_a_wikipedia_photo_of_something_else_is_not_the_reference(self):
        self.assertEqual(self.reference_from("https://x/Wrestling_-_Sikeston%2C_MO_1938.jpg"), "https://x/Liv_Morgan_2024.jpg")
        self.assertEqual(self.reference_from("https://x/Liv_Morgan%2C_2025.jpg"), "https://x/Liv_Morgan%2C_2025.jpg")

    def test_a_photo_under_the_full_name_counts(self):
        photo = "https://x/Maxwell_Jacob_Friedman%2C_2024.jpg"
        self.assertEqual(self.reference_from(photo, "MJF", "Maxwell Jacob Friedman (born 1996), known as MJF, is"), photo)

    def test_the_hook_shows_the_person_the_reel_is_about(self):
        class Picker:
            def __init__(self, *_):
                self.by_person = {"Bayley": ["b"], "Liv Morgan": ["l"]}

            def photo_for(self, wanted, key):
                return "l" if wanted.startswith("Liv") and key != "0" else "b"

        script = {"main_person": "Liv Morgan", "segments": [
            {"image": "Liv Morgan | a"}, {"image": "Liv Morgan | b"}, {"voice": "?"}]}
        with mock.patch.object(webphotos, "WebPhotoPicker", Picker):
            found, distinct, own = reel.find_photos(script, None)
        self.assertEqual((found["0"], distinct, own), ("l", 2, 1))
        self.assertEqual(script["other_people"], {})

    def test_photos_of_someone_else_are_named_by_who_is_in_them(self):
        class Picker:
            def __init__(self, *_):
                self.by_person = {"Kenny Omega": ["k"], "Will Ospreay": ["w"]}

            def photo_for(self, wanted, key):
                return "w" if wanted.startswith("Will") or key == "2" else "k"  # 2 asks for Omega and gets a reused photo

        script = {"main_person": "Kenny Omega", "segments": [
            {"image": "Kenny Omega | a"}, {"image": "Kenny Omega | b", "shots": ["Will Ospreay | c"]},
            {"image": "Kenny Omega | d"}, {"voice": "?"}]}
        with mock.patch.object(webphotos, "WebPhotoPicker", Picker):
            reel.find_photos(script, None)
        self.assertEqual(script["other_people"], {"1_1": "Will Ospreay", "2": "Will Ospreay"})


if __name__ == "__main__":
    unittest.main()
