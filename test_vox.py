import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import vox


def showtimes(*names):
    return "".join(f"<h3>{name}</h3><p>7:30 pm</p>" for name in names)


class WatcherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pages = {
            vox.COMING_SOON_URL: "",
            vox.NOW_SHOWING_URL: (
                '<a href="/movies/dune">Dune: Part Three</a>'
                '<a href="/movies/other">Other Movie</a>'
            ),
            vox.BASE + "/movies/dune": "",
            vox.BASE + "/movies/other": "",
        }
        self.messages = []
        self.start_patch(patch.multiple(
            vox, STATE_FILE=Path(tmp.name) / "state.json", TOKEN="", CHAT_ID="",
            WATCH_MOVIES=[], WATCH_CINEMAS=[], send=self.messages.append,
            log=lambda msg: None,
        ))
        self.fetch = self.start_patch(patch.object(vox, "fetch", side_effect=self.pages.__getitem__))
        self.start_patch(patch.object(vox.time, "sleep"))
        vox.save_state({"initialized": True})

    def start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def check(self):
        self.messages.clear()
        vox.run()
        state = vox.load_state()
        self.assertNotIn("fail_count", state)
        return state

    def test_movie_filter_applies_to_listings_and_bookings(self):
        vox.WATCH_MOVIES = vox.parse_filter(" , Avengers, DUNE, ")
        self.pages[vox.BASE + "/movies/dune"] = showtimes("Mall of Egypt")
        state = self.check()
        self.assertEqual(len(self.messages), 2)
        self.assertTrue(all("Dune: Part Three" in msg for msg in self.messages))
        self.fetch.assert_any_call(vox.BASE + "/movies/dune")
        self.assertEqual(self.fetch.call_count, 3)
        self.assertIn("other", state["movies"])
        vox.WATCH_MOVIES = []
        self.check()
        self.assertEqual(self.messages, [])

    def test_waits_for_matching_cinema_then_only_alerts_for_new_matches(self):
        vox.WATCH_MOVIES = ["dune"]
        vox.WATCH_CINEMAS = ["almaza", "mall"]
        url = vox.BASE + "/movies/dune"
        for page in ("", "<p>7:30 pm</p>", showtimes("Alexandria")):
            self.pages[url] = page
            self.check()
            self.assertEqual(self.messages, [])

        self.pages[url] = showtimes("Alexandria", "City Centre Almaza")
        self.check()
        self.assertEqual(len(self.messages), 1)
        self.assertIn("BOOKING OPEN", self.messages[0])
        self.assertIn("City Centre Almaza", self.messages[0])
        self.assertNotIn("Alexandria", self.messages[0])

        self.pages[url] += showtimes("Mall of Egypt", "Unwanted")
        self.check()
        self.assertEqual(len(self.messages), 1)
        self.assertIn("More showtimes", self.messages[0])
        self.assertIn("Mall of Egypt", self.messages[0])
        self.assertNotIn("Almaza", self.messages[0])
        self.assertNotIn("Unwanted", self.messages[0])
        self.check()
        self.assertEqual(self.messages, [])

    def test_cinema_only_baseline_and_repeat_are_quiet(self):
        vox.save_state({})
        vox.WATCH_CINEMAS = ["Egypt"]
        self.pages[vox.BASE + "/movies/other"] = showtimes("Mall of Egypt")
        self.check()
        self.assertEqual(len(self.messages), 1)
        self.assertIn("Tracking 2 movies", self.messages[0])
        self.check()
        self.assertEqual(self.messages, [])

    def test_previous_alert_elsewhere_does_not_hide_almaza(self):
        vox.WATCH_CINEMAS = ["Almaza"]
        vox.save_state({"initialized": True, "movies": {
            "dune": {"alerted": True, "cinemas": ["City Centre Alexandria"]},
        }})
        self.pages[vox.BASE + "/movies/dune"] = showtimes(
            "City Centre Alexandria", "City Centre Almaza", "Mall of Egypt"
        )
        self.check()
        self.assertEqual(len(self.messages), 1)
        self.assertIn("City Centre Almaza", self.messages[0])
        self.assertNotIn("Alexandria", self.messages[0])
        self.assertNotIn("Mall of Egypt", self.messages[0])
        self.check()
        self.assertEqual(self.messages, [])

    def test_no_filters_keeps_unnamed_showtimes_and_listings(self):
        self.pages[vox.BASE + "/movies/dune"] = "<p>7:30 pm</p>"
        self.check()
        self.assertEqual(len(self.messages), 3)
        self.assertIn("see page", self.messages[-1])

    @patch.object(vox.requests, "get")
    def test_commands_apply_before_alerts_and_persist(self, get):
        vox.TOKEN, vox.CHAT_ID = "test", "42"
        response = get.return_value
        response.json.return_value = {"result": [
            {"update_id": 10, "message": {"chat": {"id": 42}, "text": "/movies Dune, Doomsday"}},
            {"update_id": 11, "message": {"chat": {"id": 42}, "text": "/cinemas Almaza"}},
            {"update_id": 12, "message": {"chat": {"id": 99}, "text": "/movies all"}},
            {"update_id": 13, "message": {"chat": {"id": 42}, "text": "/filters"}},
        ]}
        self.pages[vox.COMING_SOON_URL] = '<a href="/movies/avengers">Avengers: Doomsday</a>'
        self.pages[vox.BASE + "/movies/avengers"] = showtimes("Alexandria")
        self.pages[vox.BASE + "/movies/dune"] = showtimes("City Centre Almaza", "Mall of Egypt")
        state = self.check()
        self.assertEqual(vox.active_filters(state), (["Dune", "Doomsday"], ["Almaza"]))
        self.assertEqual(len(self.messages), 4)
        self.assertIn("Movies: Dune, Doomsday", self.messages[2])
        self.assertIn("Cinemas: Almaza", self.messages[2])
        self.assertIn("Dune: Part Three", self.messages[3])
        self.assertNotIn("Mall of Egypt", self.messages[3])

        response.json.return_value = {"result": []}
        self.pages[vox.BASE + "/movies/avengers"] += showtimes("City Centre Almaza")
        self.check()
        self.assertEqual(get.call_args.kwargs["params"]["offset"], 14)
        self.assertEqual(len(self.messages), 1)
        self.assertIn("Avengers: Doomsday", self.messages[0])

    def test_commands_replace_or_clear_one_list_at_a_time(self):
        state = {}
        vox.handle_command(state, "/cinemas Almaza")
        vox.handle_command(state, "/movies Dune, Doomsday")
        vox.handle_command(state, "/movies Avatar")
        vox.handle_command(state, "/movies , ,")
        self.assertEqual(vox.active_filters(state), (["Avatar"], ["Almaza"]))
        vox.handle_command(state, "/movies all")
        self.assertEqual(vox.active_filters(state), ([], ["Almaza"]))
        vox.handle_command(state, "/cinemas ALL")
        self.assertEqual(vox.active_filters(state), ([], []))

    @patch.object(vox.requests, "get", side_effect=vox.requests.Timeout)
    def test_poll_failure_keeps_existing_filters(self, get):
        vox.TOKEN, vox.CHAT_ID = "test", "42"
        vox.save_state({"initialized": True, "filters": {"movies": ["Dune"]}})
        self.check()
        self.assertEqual(len(self.messages), 1)
        self.assertIn("Dune: Part Three", self.messages[0])
