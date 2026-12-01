import unittest

from my_fedora_center.monitoring import RepeatingTimer


class RepeatingTimerTests(unittest.TestCase):
    def test_repeated_starts_create_one_timer_and_stop_removes_it(self):
        scheduled = []
        removed = []
        timer = RepeatingTimer(lambda seconds, callback: scheduled.append((seconds, callback)) or 42, removed.append)
        timer.start(2, lambda: None)
        timer.start(2, lambda: None)
        self.assertEqual(len(scheduled), 1)
        self.assertTrue(timer.active)
        timer.stop()
        timer.stop()
        self.assertEqual(removed, [42])
        self.assertFalse(timer.active)

    def test_timer_callback_repeats(self):
        scheduled = []
        calls = []
        timer = RepeatingTimer(lambda _seconds, callback: scheduled.append(callback) or 1, lambda _source: None)
        timer.start(3, lambda: calls.append("tick"))
        self.assertTrue(scheduled[0]())
        self.assertEqual(calls, ["tick"])
