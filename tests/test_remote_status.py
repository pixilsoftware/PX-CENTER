from datetime import datetime
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from my_fedora_center import remote_status
from my_fedora_center.quick_readings import QuickReadings
from my_fedora_center.remote_status import RemoteService, build_status, make_handler, new_token, read_token, scriptable_script, serve, status_url, tailscale_address, tailscale_name


def answer(text="", code=0): return subprocess.CompletedProcess([], code, text, "")


class RemoteStatusTests(unittest.TestCase):
    def test_only_a_tailscale_address_is_ever_accepted(self):
        self.assertEqual(tailscale_address(lambda a: answer("100.64.0.7\n")), "100.64.0.7")
        for other in ("192.168.1.34\n", "0.0.0.0\n", "127.0.0.1\n", "nonsense\n", ""): self.assertIsNone(tailscale_address(lambda a, text=other: answer(text)), other)
        self.assertIsNone(tailscale_address(lambda a: answer("100.64.0.7\n", 1)))
        def missing(a): raise FileNotFoundError("tailscale")
        self.assertIsNone(tailscale_address(missing)); self.assertIsNone(tailscale_name(missing))
        self.assertEqual(tailscale_name(lambda a: answer(json.dumps({"Self": {"DNSName": "laptop.tail1.ts.net."}}))), "laptop.tail1.ts.net")
        self.assertIsNone(tailscale_name(lambda a: answer(json.dumps({"Self": {"DNSName": "bad name/../x"}}))))
        for address in ("0.0.0.0", "127.0.0.1", "192.168.1.34"):
            with self.assertRaises(ValueError): serve(address, "k" * 40, lambda: {})

    def test_the_key_is_long_private_and_can_be_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state" / "remote-key"
            self.assertIsNone(read_token(path)); token = read_token(path, create=True)
            self.assertGreaterEqual(len(token), 40); self.assertEqual(read_token(path), token); self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            fresh = new_token(path); self.assertNotEqual(fresh, token); self.assertEqual(read_token(path), fresh)
            path.write_text("short"); self.assertIsNone(read_token(path))
        self.assertEqual(status_url("laptop.tail1.ts.net", "abc", 47631), "http://laptop.tail1.ts.net:47631/status/abc.json")

    def test_the_status_holds_plain_figures_only(self):
        readings = QuickReadings(cpu=11.4, memory=39.6, connection="Ethernet", battery=97, battery_status="Discharging", has_battery=True, hottest=("CPU package", 61.2), drive_used=47.3, drive_free=130_800_000_000)
        now = datetime(2026, 11, 22, 10, 0, 0)
        status = build_status(readings, now, boot=now.timestamp() - 3600, notifications=(4, ["a", "b", "c", "d"]), updates={"total": 35, "security": 3}, backup=datetime(2026, 11, 19, 9), name="laptop")
        self.assertEqual(status, {"name": "laptop", "at": "2026-11-22T10:00:00", "cpu": 11.0, "memory": 40.0, "temperature": 61.0, "drive_used": 47.0, "drive_free_gb": 130.8, "battery": 97,
                                  "battery_status": "Discharging", "online": True, "uptime_seconds": 3600, "attention": 4, "attention_titles": ["a", "b", "c"], "updates": 35, "security_updates": 3, "backup_days": 3,
                                  "power": "", "battery_minutes": None, "task": "", "connection": "Ethernet", "temperature_peak": None})
        full = build_status(readings, now, name="laptop", power=("battery", 95), task="Installing updates (Fedora packages)", hottest_seen=83.4,
                            slow={"restart_for": ["kernel-core"], "drive_health": "Good", "data_used_gb": 5.2, "data_limit_gb": 15.0, "data_network": "Home", "secret": "never passed on"})
        self.assertEqual((full["power"], full["battery_minutes"], full["task"], full["temperature_peak"], full["restart_for"], full["drive_health"], full["data_used_gb"]),
                         ("battery", 95, "Installing updates (Fedora packages)", 83.0, ["kernel-core"], "Good", 5.2)); self.assertNotIn("secret", full)
        empty = build_status(QuickReadings(has_battery=False), now, name="desktop")
        self.assertEqual((empty["cpu"], empty["battery"], empty["online"], empty["backup_days"], empty["updates"]), (None, None, False, None, None))

    def test_only_the_exact_address_is_answered_and_nothing_can_be_written(self):
        from http.server import ThreadingHTTPServer
        token = "k" * 43; server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(token, lambda: {"name": "laptop", "at": "now"}))   # the handler, tried on this machine only
        threading.Thread(target=server.serve_forever, daemon=True).start(); base = f"http://127.0.0.1:{server.server_address[1]}"
        def code(path, method="GET"):
            try:
                with urllib.request.urlopen(urllib.request.Request(base + path, method=method), timeout=5) as reply: return reply.status, reply.read(), reply.headers
            except urllib.error.HTTPError as error: return error.code, b"", error.headers
        try:
            status, body, headers = code(f"/status/{token}.json")
            self.assertEqual((status, json.loads(body)), (200, {"name": "laptop", "at": "now"})); self.assertEqual(headers["Cache-Control"], "no-store")
            for path in ("/", "/status/", "/status/wrong.json", f"/status/{token}.json?x=1", f"/status/{token}.jsonx", f"/status/{token[:-1]}.json"): self.assertEqual(code(path)[0], 404, path)
            for method in ("POST", "PUT", "DELETE", "PATCH"): self.assertEqual(code(f"/status/{token}.json", method)[0], 405, method)
        finally: server.shutdown(); server.server_close()

    def test_the_service_is_turned_on_and_off_and_the_script_carries_only_the_address(self):
        with tempfile.TemporaryDirectory() as directory:
            state = {"active": False}; calls = []
            def runner(arguments):
                calls.append(arguments[2:])
                if arguments[2:4] == ["enable", "--now"]: state["active"] = True
                if arguments[2:4] == ["disable", "--now"]: state["active"] = False
                if arguments[2] == "is-active": return answer("active\n" if state["active"] else "inactive\n", 0 if state["active"] else 3)
                return answer()
            service = RemoteService(Path("/opt/app"), Path(directory), runner)
            self.assertFalse(service.active()); self.assertTrue(service.enable()); self.assertIn("-m my_fedora_center.remote_status", service.unit_path.read_text())
            self.assertTrue(service.restart()); self.assertEqual(calls[-3:-1], [["reset-failed", "my-fedora-center-remote.service"], ["restart", "my-fedora-center-remote.service"]])
            self.assertTrue(service.disable()); self.assertFalse(service.unit_path.exists())
        script = scriptable_script("http://laptop.tail1.ts.net:47631/status/abc.json")
        self.assertIn('const URL = "http://laptop.tail1.ts.net:47631/status/abc.json";', script); self.assertNotIn("__URL__", script); self.assertEqual(script.count("new Request("), 1)

    def test_only_real_problems_reach_the_phone_and_the_pace_quickens_while_somebody_watches(self):
        from types import SimpleNamespace as N
        from my_fedora_center.remote_status import LIVE_SECONDS, SAMPLE_SECONDS, Reader, problems
        items = [N(title="SKHynix was connected", read=False, category="devices"), N(title="Main drive is 91% full", read=False, category="storage"), N(title="Old", read=True, category="storage")]
        self.assertEqual(problems(items), ["Main drive is 91% full"])
        reader = Reader.__new__(Reader); reader._lock = threading.Lock(); reader._latest = {"at": "x"}; reader._asked = 0.0
        self.assertEqual(reader.pace(now=1000.0), SAMPLE_SECONDS); reader.latest(); self.assertEqual(reader.pace(), LIVE_SECONDS)

    def test_the_live_page_is_served_only_with_the_key_and_may_load_nothing_from_elsewhere(self):
        from http.server import ThreadingHTTPServer
        from my_fedora_center.remote_status import live_url
        token = "k" * 43; server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(token, lambda: {"name": "laptop", "at": "now"}))
        threading.Thread(target=server.serve_forever, daemon=True).start(); base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with urllib.request.urlopen(f"{base}/live/{token}", timeout=5) as reply: page = reply.read().decode(); policy = reply.headers["Content-Security-Policy"]
            self.assertIn(f'const STATUS = "/status/{token}.json";', page); self.assertNotIn("__STATUS__", page); self.assertNotIn("http://", page); self.assertNotIn("https://", page)
            self.assertIn("default-src 'none'", policy); self.assertIn("connect-src 'self'", policy)
            for path in ("/live/", "/live/wrong", f"/live/{token}/x"):
                with self.assertRaises(urllib.error.HTTPError): urllib.request.urlopen(base + path, timeout=5)
        finally: server.shutdown(); server.server_close()
        script = scriptable_script("http://h:1/status/a.json", live_url("h", "a", 1)); self.assertIn('const LIVE = "http://h:1/live/a";', script); self.assertIn("5 * 60 * 1000", script)

    def test_the_phone_fetches_the_widget_code_itself_so_the_script_is_pasted_only_once(self):
        from http.server import ThreadingHTTPServer
        from my_fedora_center.remote_status import loader_script, widget_url
        token = "k" * 43; server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(token, lambda: {"at": "now"}))
        threading.Thread(target=server.serve_forever, daemon=True).start(); port = server.server_address[1]; base = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(f"{base}/widget/{token}.js", timeout=5) as reply: code = reply.read().decode()
            self.assertIn(f'const URL = "http://127.0.0.1:{port}/status/{token}.json";', code); self.assertIn(f'const LIVE = "http://127.0.0.1:{port}/live/{token}";', code); self.assertIn("ListWidget", code)
            with self.assertRaises(urllib.error.HTTPError): urllib.request.urlopen(f"{base}/widget/wrong.js", timeout=5)
            odd = urllib.request.Request(f"{base}/widget/{token}.js", headers={"Host": 'evil.example"; alert(1)//'})
            with self.assertRaises(urllib.error.HTTPError): urllib.request.urlopen(odd, timeout=5)                      # an odd host name never ends up inside the code
        finally: server.shutdown(); server.server_close()
        loader = loader_script(widget_url("laptop.tail1.ts.net", "abc", 47631))
        self.assertIn('const WIDGET = "http://laptop.tail1.ts.net:47631/widget/abc.js";', loader); self.assertIn("my-computer-widget.js", loader); self.assertEqual(loader.count("new Request("), 1)

    def test_power_state_tells_mains_from_battery_and_how_long_it_lasts(self):
        from my_fedora_center.remote_status import power_state
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); self.assertEqual(power_state(root), ("", None)); self.assertEqual(power_state(root / "missing"), ("", None))
            battery = root / "BAT0"; battery.mkdir(); (battery / "type").write_text("Battery\n"); (battery / "status").write_text("Full\n")
            mouse = root / "hidpp_battery_0"; mouse.mkdir(); (mouse / "type").write_text("Battery\n"); (mouse / "scope").write_text("Device\n"); (mouse / "status").write_text("Discharging\n")
            self.assertEqual(power_state(root), ("mains", None))                                    # the mouse's battery does not count
            (battery / "status").write_text("Discharging\n"); self.assertEqual(power_state(root), ("battery", None))
            (battery / "charge_now").write_text("1604000\n"); (battery / "current_now").write_text("802000\n"); self.assertEqual(power_state(root), ("battery", 120))
            (battery / "energy_now").write_text("30000000\n"); (battery / "power_now").write_text("-20000000\n"); self.assertEqual(power_state(root), ("battery", 90))
            (battery / "power_now").write_text("0\n"); (battery / "current_now").write_text("0\n"); self.assertEqual(power_state(root), ("battery", None))   # no rate yet: no guess

    def test_history_keeps_one_averaged_point_per_five_minutes_for_six_hours(self):
        from my_fedora_center.remote_status import History
        history = History(seconds=300, points=3)
        self.assertEqual(history.series(), {"minutes": 5, "cpu": [], "temperature": []})
        for second, cpu in ((0, 10), (100, 20), (200, 90), (300, 40)): history.add(float(second), cpu, 50 + cpu / 10)
        self.assertEqual(history.series()["cpu"], [40]); self.assertEqual(history.series()["temperature"], [54])     # the average of the four: a spike is not lost
        history.add(600.0, None, None); self.assertEqual(history.series()["cpu"], [40, None])                         # nothing readable: a gap, not a zero
        for step in range(3, 8): history.add(step * 300.0, step, step)
        self.assertEqual(len(history.series()["cpu"]), 3)                                                              # only the newest points are kept


if __name__ == "__main__":
    unittest.main()
