import tempfile
import unittest
from pathlib import Path

from px_center import speed_test as S


class FakeResponse:
    def __init__(self, status=200, body=b"", timing="cfSpeedEdge;dur=2, cfSpeedWorker;dur=8"):
        self.status, self.body, self.timing = status, body, timing
    def read(self, limit=-1): return self.body
    def getheader(self, name, default=None): return self.timing if name == "Server-Timing" else default
    def getheaders(self): return [("Server-Timing", self.timing)]


class FakeConnection:
    """Answers like the speed server, on a clock that advances by the time each answer would take on a 8 Mbit/s line
    with a 100 ms round trip."""
    def __init__(self, clock):
        self.clock = clock; self.pending = None
    def request(self, method, path, body=None, headers=None):
        assert headers["User-Agent"] == "px-center-speed-test"
        self.pending = (method, path, body)
    def getresponse(self):
        method, path, body = self.pending
        if path == "/meta": return FakeResponse(body=b'{"asOrganization": "Example Net", "clientIp": "192.0.2.7", "colo": {"city": "Marseille", "cca2": "FR"}}')
        self.clock.now += 0.1 + 0.01   # a round trip and the server's 10 ms
        if method == "POST": self.clock.now += len(body) * 8 / 8e6
        size = int(path.split("=")[1]) if "bytes=" in path else 0
        response = FakeResponse(body=b"x" * size)
        original = response.read
        def read(limit=-1):
            self.clock.now += size * 8 / 8e6; return original()
        response.read = read
        return response
    def close(self): pass


class Clock:
    def __init__(self): self.now = 0.0
    def __call__(self): return self.now


class Measuring(unittest.TestCase):
    def test_a_run_on_a_known_line(self):
        clock = Clock()
        test = S.SpeedTest(connect=lambda: FakeConnection(clock), ping=lambda: "50 packets transmitted, 49 received, 2% packet loss", clock=clock)
        steps = []
        result = test.run(lambda fraction, words: steps.append(words))
        self.assertAlmostEqual(result.idle, 100, delta=1)               # the server's own time is taken off
        self.assertAlmostEqual(result.download, 8, delta=0.5); self.assertAlmostEqual(result.upload, 8, delta=0.5)
        self.assertEqual((result.loss, result.provider, result.server, result.address), (2.0, "Example Net", "Marseille, FR", "192.0.2.7"))
        self.assertEqual(steps[-1], "Done"); self.assertTrue(any(step.startswith("Download · 1 MB") for step in steps))

    def test_stopping(self):
        clock = Clock()
        test = S.SpeedTest(connect=lambda: FakeConnection(clock), ping=lambda: "", clock=clock)
        with self.assertRaises(S.Cancelled): test.run(cancelled=lambda: True)


class Meaning(unittest.TestCase):
    def result(self, **figures):
        values = dict(when="2026-12-03T10:00:00", download=11.5, upload=2.5, idle=134.0, loaded=441.0, jitter=67.0, loss=1.4)
        values.update(figures); return S.Result(**values)

    def test_a_slow_unsteady_line(self):
        r = self.result()
        self.assertEqual(S.watching(r).stars, 3); self.assertEqual(S.gaming(r).stars, 1); self.assertLessEqual(S.calls(r).stars, 2)
        self.assertTrue(S.headline(r).startswith("Enough for everyday use")); self.assertIn("Upload is the tighter one", S.headline(r))
        notes = S.quality_notes(r)
        self.assertEqual(notes["loaded"][0], "bad"); self.assertIn("Up 307 ms", notes["loaded"][1]); self.assertEqual(notes["loss"][0], "bad")

    def test_a_good_line(self):
        r = self.result(download=200, upload=50, idle=12, loaded=15, jitter=2, loss=0)
        self.assertEqual([S.watching(r).stars, S.gaming(r).stars, S.calls(r).stars], [5, 5, 5])
        self.assertTrue(S.headline(r).startswith("Fast")); self.assertEqual({tone for tone, _note in S.quality_notes(r).values()}, {"good"})

    def test_busy_delay_is_judged_by_the_milliseconds_added(self):
        tone = lambda idle, loaded: S.quality_notes(self.result(idle=idle, loaded=loaded))["loaded"]
        self.assertEqual(tone(11, 24)[0], "good"); self.assertIn("hardly noticed", tone(11, 24)[1])   # twice as much, but only 13 ms
        self.assertEqual(tone(20, 22), ("good", "Stays steady when the line is used"))
        self.assertEqual(tone(40, 110)[0], "caution"); self.assertEqual(tone(40, 200)[0], "bad")
        self.assertEqual(tone(300, 400)[0], "good")   # a slow line that barely rises (under 1.5×) is steady

    def test_helpers(self):
        self.assertEqual(S.server_time("cfSpeedEdge;dur=4, cfSpeedWorker;dur=60"), 64)
        self.assertEqual(S.loss_from_ping("50 packets transmitted, 50 received, 0% packet loss"), 0.0)
        self.assertIsNone(S.loss_from_ping("ping: connect: Network is unreachable"))
        self.assertEqual(S.speed_of([(100_000, 3.0), (1_000_000, 7.0), (1_000_000, 9.0), (1_000_000, 8.0)]), 8.0)
        self.assertEqual(S.jitter_of([100, 110, 100]), 10)


class History(unittest.TestCase):
    def test_kept_without_the_address(self):
        path = Path(tempfile.mkdtemp()) / "speed-tests.json"
        S.save_result(S.Result("2026-12-03T10:00:00", 11.5, 2.5, 134, 441, 67, 1.4, "Example Net", "Marseille, FR", 9_000_000, "192.0.2.7"), path)
        self.assertNotIn("192.0.2.7", path.read_text())
        saved = S.load_history(path); self.assertEqual((len(saved), saved[0].download, saved[0].address), (1, 11.5, ""))


if __name__ == "__main__":
    unittest.main()
