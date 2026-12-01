from pathlib import Path
import json
import subprocess
import tempfile
import unittest
from unittest import mock

from my_fedora_center.network import NetworkCollector, NetworkInterface, TrafficSampler, _split_nmcli, format_rate


class Clock:
    def __init__(self): self.value = 0.0
    def __call__(self): return self.value


class NetworkCollectorTests(unittest.TestCase):
    def _roots(self, root: Path) -> tuple[Path, Path]:
        sys_root = root / "sys"; net = sys_root / "class" / "net"; net.mkdir(parents=True)
        resolv = root / "resolv.conf"; resolv.write_text("nameserver 192.0.2.53\nnameserver 2001:db8::53\n")
        return sys_root, resolv

    @staticmethod
    def _interface(net: Path, name: str, *, wireless: bool = False, physical: bool = False, rx: int = 100, tx: int = 50) -> None:
        path = net / name; (path / "statistics").mkdir(parents=True)
        (path / "operstate").write_text("up\n"); (path / "speed").write_text("1000\n")
        (path / "statistics" / "rx_bytes").write_text(str(rx)); (path / "statistics" / "tx_bytes").write_text(str(tx))
        if wireless: (path / "wireless").mkdir()
        if physical: (path / "device").mkdir()

    def test_collects_multiple_interface_types_addresses_and_cached_wifi(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); sys_root, resolv = self._roots(root); net = sys_root / "class" / "net"
            self._interface(net, "wlan0", wireless=True, physical=True); self._interface(net, "enp1s0", physical=True); self._interface(net, "wg0"); self._interface(net, "lo")
            addresses = [{"ifname": "wlan0", "addr_info": [{"family": "inet", "local": "192.0.2.10", "prefixlen": 24}, {"family": "inet6", "local": "2001:db8::10", "prefixlen": 64}]}, {"ifname": "enp1s0", "addr_info": []}]
            def runner(args):
                if args[:3] == ["nmcli", "--get-values", "GENERAL.CON-UUID"]: return subprocess.CompletedProcess(args, 0, "11111111-1111-1111-1111-111111111111\n", "")
                if args[0] == "nmcli" and "wifi" not in args: return subprocess.CompletedProcess(args, 0, "wlan0:wifi:connected:Home\\:Network\nenp1s0:ethernet:disconnected:\n", "")
                if args[0] == "nmcli": return subprocess.CompletedProcess(args, 0, "*:Home\\:Network:73\n", "")
                if args[-2:] == ["show", "default"]: return subprocess.CompletedProcess(args, 0, json.dumps([{ "gateway": "192.0.2.1", "dev": "wlan0" }]), "")
                return subprocess.CompletedProcess(args, 0, json.dumps(addresses), "")
            snapshot = NetworkCollector(sys_root, resolv, runner).collect()
            wlan = next(item for item in snapshot.interfaces if item.name == "wlan0")
            self.assertEqual((wlan.interface_type, wlan.connection_name, wlan.ssid, wlan.signal_percent, wlan.connection_uuid), ("Wi-Fi", "Home:Network", "Home:Network", 73, "11111111-1111-1111-1111-111111111111"))
            self.assertEqual((wlan.ipv4[0].address, wlan.ipv6[0].prefix), ("192.0.2.10", 64))
            self.assertEqual(snapshot.default_interface, "wlan0")
            self.assertEqual(snapshot.dns_servers, ("192.0.2.53", "2001:db8::53"))
            self.assertEqual(next(item for item in snapshot.interfaces if item.name == "wg0").interface_type, "VPN or tunnel")
            self.assertEqual(next(item for item in snapshot.interfaces if item.name == "lo").interface_type, "Loopback")

    def test_missing_commands_leave_local_interfaces_available_with_honest_message(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); sys_root, resolv = self._roots(root); self._interface(sys_root / "class" / "net", "enp1s0", physical=True)
            snapshot = NetworkCollector(sys_root, resolv, lambda _args: (_ for _ in ()).throw(FileNotFoundError())).collect()
            self.assertEqual(snapshot.state, "ready")
            self.assertIn("unavailable", snapshot.message)
            self.assertEqual(snapshot.interfaces[0].name, "enp1s0")

    def test_permission_error_for_interface_root_is_distinguished(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); sys_root, resolv = self._roots(root)
            # A collector subclass gives this test a deterministic permission failure.
            collector = NetworkCollector(sys_root, resolv, lambda args: subprocess.CompletedProcess(args, 0, "[]", ""))
            original = Path.iterdir
            def denied(path):
                if path == sys_root / "class" / "net": raise PermissionError()
                return original(path)
            with mock.patch.object(Path, "iterdir", denied):
                self.assertEqual(collector.collect().state, "permission_error")

    def test_traffic_rates_use_elapsed_time_and_reject_reset_or_invalid_samples(self):
        clock = Clock(); sampler = TrafficSampler(clock)
        interface = NetworkInterface("eth0", "Ethernet", "up", "connected", None, None, None, None, None, (), (), 100, 200)
        first = sampler.sample((interface,))[0]
        self.assertIsNone(first.rx_bytes_per_second)
        clock.value = 2
        second = sampler.sample((interface.__class__(**{**interface.__dict__, "rx_bytes": 300, "tx_bytes": 260}),))[0]
        self.assertEqual((second.rx_bytes_per_second, second.tx_bytes_per_second), (100.0, 30.0))
        clock.value = 3
        reset = sampler.sample((interface.__class__(**{**interface.__dict__, "rx_bytes": 10, "tx_bytes": 1}),))[0]
        self.assertIsNone(reset.rx_bytes_per_second)
        self.assertEqual(format_rate(1024), "1.0 kB/s")

    def test_nmcli_escaped_field_parser_preserves_colons(self):
        self.assertEqual(_split_nmcli(r"wlan0:wifi:connected:Home\:Office"), ["wlan0", "wifi", "connected", "Home:Office"])


class ConnectionCardTests(unittest.TestCase):
    """The Network page names the connection in use whatever its kind, not only Wi-Fi."""
    @staticmethod
    def _snapshot(interfaces, default=None):
        from datetime import datetime
        from my_fedora_center.network import NetworkSnapshot
        return NetworkSnapshot(datetime(2026, 11, 18), tuple(interfaces), "192.0.2.1", default, (), "ready", "")

    CABLE = NetworkInterface("enp0s31f6", "Ethernet", "up", "connected", "Wired connection 1", "ethernet", None, None, 1000, (), (), 1, 1)
    WIFI = NetworkInterface("wlp2s0", "Wi-Fi", "up", "connected", "Home", "wifi", "Home", 71, None, (), (), 1, 1)
    WIFI_OFF = NetworkInterface("wlp2s0", "Wi-Fi", "down", "unavailable", None, "wifi", None, None, None, (), (), 1, 1)
    LOOP = NetworkInterface("lo", "Loopback", "unknown", "connected (externally)", "lo", "loopback", None, None, None, (), (), 1, 1)
    TAILSCALE = NetworkInterface("tailscale0", "Virtual interface", "unknown", "connected (externally)", "tailscale0", "tun", None, None, None, (), (), 1, 1)
    VPN = NetworkInterface("tun0", "VPN or tunnel", "up", "connected", "Work VPN", "tun", None, None, None, (), (), 1, 1)

    def test_a_cable_is_shown_as_the_connection_when_wifi_is_off(self):
        from my_fedora_center.network import describe_connection
        card = describe_connection(self._snapshot([self.CABLE, self.WIFI_OFF, self.LOOP, self.TAILSCALE], "enp0s31f6"))
        self.assertEqual((card.heading, card.name, card.interface), ("Connected by cable", "Wired connection 1", "enp0s31f6"))
        self.assertEqual(card.detail, "Network cable · enp0s31f6 · link speed 1 Gb/s")
        self.assertIn("network cable", card.state); self.assertIsNone(card.signal)

    def test_wifi_keeps_its_name_signal_and_profile(self):
        from my_fedora_center.network import describe_connection
        card = describe_connection(self._snapshot([self.WIFI, self.LOOP], "wlp2s0"), "wlp2s0", "Home 5G")
        self.assertEqual((card.heading, card.name, card.signal, card.detail), ("Connected Wi-Fi", "Home", 71, "Wi-Fi · wlp2s0 · profile Home 5G"))

    def test_the_connection_the_internet_uses_wins_and_the_other_is_mentioned(self):
        from my_fedora_center.network import describe_connection
        card = describe_connection(self._snapshot([self.CABLE, self.WIFI], "enp0s31f6"), "wlp2s0", "Home")
        self.assertEqual(card.heading, "Connected by cable"); self.assertIn("Wi-Fi (Home) is connected too", card.detail)
        self.assertEqual(describe_connection(self._snapshot([self.CABLE, self.WIFI], "wlp2s0")).heading, "Connected Wi-Fi")

    def test_a_vpn_does_not_hide_the_connection_under_it(self):
        from my_fedora_center.network import describe_connection
        self.assertEqual(describe_connection(self._snapshot([self.VPN, self.CABLE], "tun0")).interface, "enp0s31f6")
        self.assertEqual(describe_connection(self._snapshot([self.VPN, self.WIFI], "tun0")).interface, "wlp2s0")

    def test_nothing_connected_says_so_plainly(self):
        from my_fedora_center.network import describe_connection
        card = describe_connection(self._snapshot([self.WIFI_OFF, self.LOOP, self.TAILSCALE]))
        self.assertEqual((card.name, card.interface, card.signal), ("Not connected", None, None))

    def test_a_phone_on_a_usb_cable_reports_no_link_speed(self):
        from dataclasses import replace
        from my_fedora_center.network import describe_connection, link_speed_text
        phone = replace(self.CABLE, name="enp0s20f0u1", connection_name="Wired connection 2", link_speed_mbps=-1)
        self.assertEqual(describe_connection(self._snapshot([phone], "enp0s20f0u1")).detail, "Network cable · enp0s20f0u1")
        self.assertEqual((link_speed_text(100), link_speed_text(2500), link_speed_text(None)), ("100 Mb/s", "2.5 Gb/s", ""))


class LinkMarkTests(unittest.TestCase):
    def test_link_marks_change_when_a_cable_is_plugged_or_an_adapter_appears(self):
        with tempfile.TemporaryDirectory() as temporary:
            net = Path(temporary) / "class" / "net"; (net / "eth0").mkdir(parents=True); (net / "eth0" / "carrier_changes").write_text("2\n")
            collector = NetworkCollector(sys_root=Path(temporary)); before = collector.link_marks()
            self.assertEqual(before, {"eth0": "2"})
            (net / "eth0" / "carrier_changes").write_text("3\n"); self.assertNotEqual(collector.link_marks(), before)
            (net / "usb0").mkdir(); self.assertEqual(set(collector.link_marks()), {"eth0", "usb0"})
            self.assertEqual(NetworkCollector(sys_root=Path(temporary) / "missing").link_marks(), {})
