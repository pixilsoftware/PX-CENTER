"""Connection Details view: interface cards and stable re-rendering.

Mixin for NetworkView; methods moved verbatim from network_view.py."""
from __future__ import annotations

from datetime import datetime

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk
from my_fedora_center.charts import MeterBar
from my_fedora_center.design_system import CardRow, make_detail_expander
from my_fedora_center.network import InterfaceRate, NetworkInterface, NetworkSnapshot, format_rate
from my_fedora_center.network_usage import format_usage_bytes
from my_fedora_center.network_view_helpers import format_bytes


class NetworkDetailsMixin:
    def _build_details(self) -> None:
        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        title = self._label("Connection Details")
        title.add_css_class("section-heading")
        heading.append(title)
        heading.append(
            self._label(
                "Local connection state does not confirm internet access.",
                True,
            )
        )
        self.details_view.append(heading)

        self.connection_strip = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=12
        )
        self.connection_strip.add_css_class("network-connection-strip")
        strip_title = self._label("Current connection")
        strip_title.add_css_class("network-card-title")
        self.connection_strip.append(strip_title)

        self.detail_content = CardRow(3, least_width=240, spacing=12)   # three figures with clear space between them, equal in height
        connection_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7, hexpand=True)
        connection_card.set_valign(Gtk.Align.START)
        connection_card.add_css_class("network-connection-metric")
        connection_heading = self._label("Active network")
        connection_heading.add_css_class("network-usage-title")
        connection_card.append(connection_heading)
        connection_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        connection_copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
        self.detail_connection_name = self._label("No active connection")
        self.detail_connection_name.add_css_class("network-card-value")
        self.detail_connection_state = self._label("Connection facts unavailable.", True)
        connection_copy.append(self.detail_connection_name)
        connection_copy.append(self.detail_connection_state)
        connection_row.append(connection_copy)
        self.detail_signal = MeterBar(10); self.detail_signal.set_size_request(140, -1); self.detail_signal.set_valign(Gtk.Align.CENTER)
        self.detail_signal.set_visible(False)
        connection_row.append(self.detail_signal)
        connection_card.append(connection_row)

        receive_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, hexpand=True)
        receive_card.set_valign(Gtk.Align.START)
        receive_card.add_css_class("network-connection-metric")
        receive_heading = self._label("Download now")
        receive_heading.add_css_class("network-usage-title")
        receive_card.append(receive_heading)
        self.detail_receive_value = self._label("Unavailable")
        self.detail_receive_value.add_css_class("network-rate-value")
        receive_card.append(self.detail_receive_value)
        receive_card.append(self._label("Bytes received per second", True))

        send_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, hexpand=True)
        send_card.set_valign(Gtk.Align.START)
        send_card.add_css_class("network-connection-metric")
        send_heading = self._label("Upload now")
        send_heading.add_css_class("network-usage-title")
        send_card.append(send_heading)
        self.detail_send_value = self._label("Unavailable")
        self.detail_send_value.add_css_class("network-rate-value")
        send_card.append(self.detail_send_value)
        send_card.append(self._label("Bytes sent per second", True))

        self.detail_content.append(connection_card)
        self.detail_content.append(receive_card)
        self.detail_content.append(send_card)
        self.connection_strip.append(self.detail_content)
        self.details_view.append(self.connection_strip)

        config_card, config_body = self._card_shell(
            "Local configuration",
            "network-server-symbolic",
            css_class="network-config-panel",
        )
        self.config_summary = self._label(
            "Gateway and DNS information unavailable.", True
        )
        config_body.append(self.config_summary)
        self.config_details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        config_body.append(
            make_detail_expander("Technical details", self.config_details)
        )
        self.details_view.append(config_card)

        interfaces_panel = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True
        )
        interfaces_panel.set_valign(Gtk.Align.START)
        interfaces_panel.add_css_class("network-interface-panel")
        interfaces_heading = self._label("Network adapters")
        interfaces_heading.add_css_class("section-heading")
        interfaces_panel.append(interfaces_heading)
        self.interfaces = CardRow(4, least_width=260, spacing=12)   # one card per adapter, the same space between them as between other cards
        interfaces_panel.append(self.interfaces)
        self.details_view.append(interfaces_panel)
        self._detail_structure_signature: tuple | None = None
        self._interface_live_labels: dict[str, tuple[Gtk.Label, Gtk.Label, Gtk.Label]] = {}

    def _interface_card(
        self,
        item: NetworkInterface,
        rate: InterfaceRate | None,
        primary: bool,
    ) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7, hexpand=True)
        card.set_valign(Gtk.Align.START)
        card.add_css_class("network-interface-card")
        if primary:
            card.add_css_class("primary-interface")
        summary = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        icon = Gtk.Image.new_from_icon_name(
            "network-wired-symbolic"
            if item.interface_type != "Wi-Fi"
            else "network-wireless-symbolic"
        )
        icon.set_pixel_size(18)
        icon.add_css_class("network-usage-icon")
        summary.append(icon)
        identity = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        title = self._label(f"{item.name} · {item.interface_type}")
        title.add_css_class("network-interface-title")
        identity.append(title)
        state = item.connection_state or item.operational_state or "State unavailable"
        value = self._label(state)
        value.add_css_class("network-interface-state")
        identity.append(value)
        summary.append(identity)
        transfer = self._label(
            f"↓ {format_rate(rate.rx_bytes_per_second if rate else None)}   "
            f"↑ {format_rate(rate.tx_bytes_per_second if rate else None)}",
            True,
        )
        transfer.add_css_class("network-interface-rate")
        summary.append(transfer)
        card.append(summary)
        addresses = [f"IPv4: {address.address}/{address.prefix}" for address in item.ipv4]
        addresses += [f"IPv6: {address.address}/{address.prefix}" for address in item.ipv6]
        technical = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for line in (
            f"Connection profile: {item.connection_name or 'Unavailable'}",
            f"Operational state: {item.operational_state or 'Unavailable'}",
            f"Connection state: {item.connection_state or 'Unavailable'}",
            f"Addresses: {' · '.join(addresses) if addresses else 'Unavailable'}",
        ):
            technical.append(self._label(line, True))
        received_total = self._label(f"Received total: {format_bytes(item.rx_bytes)}", True)
        sent_total = self._label(f"Sent total: {format_bytes(item.tx_bytes)}", True)
        technical.append(received_total)
        technical.append(sent_total)
        card.append(make_detail_expander("Technical details", technical))
        self._interface_live_labels[item.name] = (
            transfer,
            received_total,
            sent_total,
        )
        return card

    @classmethod
    def _connection_detail_state(
        cls,
        snapshot: NetworkSnapshot,
        rates: tuple[InterfaceRate, ...],
    ) -> tuple[NetworkInterface | None, str, str]:
        primary = cls._primary_interface(snapshot)
        if primary is None:
            return None, "Unavailable", "Unavailable"
        rate = next((sample for sample in rates if sample.name == primary.name), None)
        return (
            primary,
            format_rate(rate.rx_bytes_per_second if rate else None),
            format_rate(rate.tx_bytes_per_second if rate else None),
        )

    @staticmethod
    def _detail_structure_key(
        snapshot: NetworkSnapshot,
        primary: NetworkInterface | None,
    ) -> tuple:
        return (
            primary.name if primary else None,
            snapshot.default_gateway,
            snapshot.dns_servers,
            tuple(
                (
                    item.name,
                    item.interface_type,
                    item.operational_state,
                    item.connection_state,
                    item.connection_name,
                    item.connection_type,
                    item.ssid,
                    item.connection_uuid,
                    item.ipv4,
                    item.ipv6,
                )
                for item in snapshot.interfaces
            ),
        )

    def _render_details(
        self,
        snapshot: NetworkSnapshot,
        rates: tuple[InterfaceRate, ...],
    ) -> None:
        by_name = {rate.name: rate for rate in rates}
        primary, receive, send = self._connection_detail_state(snapshot, rates)
        if primary is None:
            self.detail_connection_name.set_label("No active connection")
            self.detail_connection_state.set_label(
                "No active local network interface was identified."
            )
            self.detail_signal.set_visible(False)
        else:
            self.detail_connection_name.set_label(
                primary.ssid or primary.connection_name or primary.name
            )
            self.detail_connection_state.set_label(
                f"{primary.interface_type} · {primary.name} · "
                f"{primary.connection_state or primary.operational_state or 'State unavailable'}"
            )
            signal = primary.signal_percent if primary.interface_type == "Wi-Fi" else None
            self.detail_signal.set_visible(signal is not None)
            self.detail_signal.set_fraction(signal / 100 if signal is not None else None, f"Wi-Fi signal {signal}%" if signal is not None else "Wi-Fi signal unavailable")

        self.detail_receive_value.set_label(receive)
        self.detail_send_value.set_label(send)

        structure_signature = self._detail_structure_key(snapshot, primary)
        if structure_signature != self._detail_structure_signature:
            self._detail_structure_signature = structure_signature
            self._clear(self.interfaces)
            self._clear(self.config_details)
            self._interface_live_labels.clear()
            for item in snapshot.interfaces:
                self.interfaces.append(
                    self._interface_card(item, by_name.get(item.name), item is primary)
                )
            if not snapshot.interfaces:
                self.interfaces.append(
                    self._label("No local network interfaces were available.", True)
                )
            gateway = snapshot.default_gateway or "Unavailable"
            dns = ", ".join(snapshot.dns_servers) if snapshot.dns_servers else "Unavailable"
            for line in (
                f"Default gateway: {gateway}",
                f"DNS servers: {dns}",
                "Connection names identify profiles; a Wi-Fi SSID is shown only when cached local NetworkManager data provides it.",
                "No ping, DNS lookup, HTTP request, speed test, or internet probe is performed.",
            ):
                self.config_details.append(self._label(line, True))

        for item in snapshot.interfaces:
            labels = self._interface_live_labels.get(item.name)
            if labels is None:
                continue
            transfer, received_total, sent_total = labels
            rate = by_name.get(item.name)
            transfer.set_label(
                f"↓ {format_rate(rate.rx_bytes_per_second if rate else None)}   "
                f"↑ {format_rate(rate.tx_bytes_per_second if rate else None)}"
            )
            received_total.set_label(f"Received total: {format_bytes(item.rx_bytes)}")
            sent_total.set_label(f"Sent total: {format_bytes(item.tx_bytes)}")

        gateway = snapshot.default_gateway or "Unavailable"
        dns = ", ".join(snapshot.dns_servers) if snapshot.dns_servers else "Unavailable"
        self.config_summary.set_label(f"Default gateway {gateway} · DNS {dns}")
