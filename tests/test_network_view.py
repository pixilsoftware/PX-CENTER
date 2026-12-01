from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
import unittest

from my_fedora_center.network import InterfaceRate, NetworkInterface, NetworkSnapshot
from my_fedora_center.network_view import NetworkView


class FakeButton:
    def __init__(self) -> None:
        self.visible = True
        self.sensitive = True
        self.label = ""

    def set_visible(self, value: bool) -> None:
        self.visible = value

    def set_sensitive(self, value: bool) -> None:
        self.sensitive = value

    def set_label(self, value: str) -> None:
        self.label = value

    def update_property(self, _properties: list, values: list[str]) -> None:
        self.accessible_label = values[0]


class FakeVisibleWidget:
    def __init__(self) -> None:
        self.visible = True
        self.revealed = True

    def set_visible(self, value: bool) -> None:
        self.visible = value

    def set_reveal_child(self, value: bool) -> None:
        self.revealed = value


class NetworkViewStateTests(unittest.TestCase):
    @staticmethod
    def _controls(state: str, changing: bool = False) -> SimpleNamespace:
        target = SimpleNamespace(
            _usage_state=state,
            _usage_changing=changing,
            enable_usage_button=FakeButton(),
            stop_usage_button=FakeButton(),
        )
        NetworkView._update_tracking_controls(target)
        return target

    def test_tracking_controls_present_only_the_relevant_labeled_action(self):
        stopped = self._controls("off")
        self.assertEqual(
            (stopped.enable_usage_button.visible, stopped.enable_usage_button.label),
            (True, "Start Tracking"),
        )
        self.assertFalse(stopped.stop_usage_button.visible)
        self.assertEqual(stopped.enable_usage_button.accessible_label, "Start Tracking")

        tracking = self._controls("tracking")
        self.assertFalse(tracking.enable_usage_button.visible)
        self.assertEqual(
            (
                tracking.stop_usage_button.visible,
                tracking.stop_usage_button.sensitive,
                tracking.stop_usage_button.label,
            ),
            (True, True, "Stop Tracking"),
        )

        stopping = self._controls("tracking", changing=True)
        self.assertEqual(stopping.stop_usage_button.label, "Stopping Tracking…")
        self.assertFalse(stopping.stop_usage_button.sensitive)
        self.assertEqual(stopping.stop_usage_button.accessible_label, "Stopping Tracking…")

    def test_connection_detail_state_tracks_live_samples_and_unavailable_data(self):
        interface = NetworkInterface(
            "wlp2s0",
            "Wi-Fi",
            "up",
            "connected",
            "Hotspot",
            "wifi",
            "Hotspot",
            72,
            None,
            (),
            (),
            1000,
            500,
        )
        snapshot = NetworkSnapshot(
            datetime.now(),
            (interface,),
            "192.0.2.1",
            "wlp2s0",
            ("192.0.2.53",),
            "ready",
            "Ready",
        )
        first = NetworkView._connection_detail_state(
            snapshot,
            (InterfaceRate("wlp2s0", 1024.0, 2048.0, 1000, 500),),
        )
        second = NetworkView._connection_detail_state(
            snapshot,
            (InterfaceRate("wlp2s0", 4096.0, 8192.0, 5000, 8500),),
        )
        self.assertEqual(first[0], interface)
        self.assertEqual(first[1:], ("1.0 kB/s", "2.0 kB/s"))
        self.assertEqual(second[1:], ("4.1 kB/s", "8.2 kB/s"))

        updated_interface = replace(interface, rx_bytes=5000, tx_bytes=8500)
        updated_snapshot = replace(snapshot, interfaces=(updated_interface,))
        self.assertEqual(
            NetworkView._detail_structure_key(snapshot, interface),
            NetworkView._detail_structure_key(updated_snapshot, updated_interface),
        )

        unavailable = NetworkSnapshot(
            datetime.now(), (), None, None, (), "ready", "No interfaces"
        )
        self.assertEqual(
            NetworkView._connection_detail_state(unavailable, ()),
            (None, "Unavailable", "Unavailable"),
        )

    def test_cancel_budget_editor_restores_persisted_settings_without_saving(self):
        persisted = object()
        loaded = []
        store = SimpleNamespace(
            budget_settings=lambda profile_id: (
                persisted if profile_id == "profile-uuid" else None
            )
        )
        target = SimpleNamespace(
            _usage_selected="profile-uuid",
            _usage_store=store,
            _load_budget_controls=loaded.append,
            budget_feedback=FakeVisibleWidget(),
            budget_revealer=FakeVisibleWidget(),
        )
        NetworkView._cancel_budget_editor(target)
        self.assertEqual(loaded, [persisted])
        self.assertFalse(target.budget_feedback.visible)
        self.assertFalse(target.budget_revealer.revealed)


if __name__ == "__main__":
    unittest.main()
