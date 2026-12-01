"""Read-only local network discovery and byte-rate sampling."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import ipaddress
import json
from pathlib import Path
import subprocess
import time
from typing import Callable
from uuid import UUID


@dataclass(frozen=True)
class NetworkAddress:
    address: str
    prefix: int | None


@dataclass(frozen=True)
class NetworkInterface:
    name: str
    interface_type: str
    operational_state: str | None
    connection_state: str | None
    connection_name: str | None
    connection_type: str | None
    ssid: str | None
    signal_percent: int | None
    link_speed_mbps: int | None
    ipv4: tuple[NetworkAddress, ...]
    ipv6: tuple[NetworkAddress, ...]
    rx_bytes: int | None
    tx_bytes: int | None
    connection_uuid: str | None = None

    @property
    def connected(self) -> bool:
        return self.connection_state == "connected" or self.operational_state == "up"


@dataclass(frozen=True)
class NetworkSnapshot:
    checked_at: datetime
    interfaces: tuple[NetworkInterface, ...]
    default_gateway: str | None
    default_interface: str | None
    dns_servers: tuple[str, ...]
    state: str
    message: str


@dataclass(frozen=True)
class InterfaceRate:
    name: str
    rx_bytes_per_second: float | None
    tx_bytes_per_second: float | None
    rx_total: int | None
    tx_total: int | None


@dataclass(frozen=True)
class ConnectionCard:
    """What the Network page says about the connection this computer is using now."""
    heading: str            # the card's title
    icon: str
    name: str               # the network's own name, in large print
    state: str
    detail: str
    signal: int | None = None      # Wi-Fi only
    interface: str | None = None   # the adapter described; None when nothing is connected


# What NetworkManager calls a kind of connection -> (card title, icon, how to say it in a sentence).
CONNECTION_KINDS = {
    "ethernet": ("Connected by cable", "network-wired-symbolic", "a network cable"),
    "gsm": ("Connected by mobile broadband", "network-cellular-symbolic", "mobile broadband"),
    "cdma": ("Connected by mobile broadband", "network-cellular-symbolic", "mobile broadband"),
    "bluetooth": ("Connected through Bluetooth", "bluetooth-symbolic", "a Bluetooth device"),
}


def link_speed_text(mbps: int | None) -> str:
    """"1 Gb/s" or "100 Mb/s"; empty when the adapter does not report a speed (a phone on a USB cable does not)."""
    if not mbps or mbps <= 0: return ""
    return f"{mbps / 1000:g} Gb/s" if mbps >= 1000 else f"{mbps} Mb/s"


def describe_connection(snapshot: NetworkSnapshot, wifi_interface: str | None = None, wifi_profile: str | None = None) -> ConnectionCard:
    """The connection the internet comes through, whatever its kind. A VPN rides on another connection, so the
    Wi-Fi or cable under it is the one described."""
    connected = [item for item in snapshot.interfaces if item.connected and item.interface_type != "Loopback"]
    wifis = [item for item in connected if item.interface_type == "Wi-Fi"]
    wired = [item for item in connected if item.interface_type == "Ethernet"]
    route = next((item for item in connected if item.name == snapshot.default_interface), None)
    if route is not None and route.interface_type in ("Wi-Fi", "Ethernet"): chosen = route
    else: chosen = next((item for item in wifis if item.name == wifi_interface), None) or (wifis or wired or [route])[0]
    if chosen is None:
        return ConnectionCard("Connection", "network-offline-symbolic", "Not connected", "This computer is not connected to any network.",
                              "Connect to a Wi-Fi network or plug in a network cable.")
    if chosen.interface_type == "Wi-Fi":
        state = chosen.connection_state or chosen.operational_state or "Unavailable"
        return ConnectionCard("Connected Wi-Fi", "network-wireless-symbolic", chosen.ssid or chosen.connection_name or "Connected Wi-Fi",
                              f"{state.capitalize()} to the network. This does not confirm internet access.",
                              f"Wi-Fi · {chosen.name}" + (f" · profile {wifi_profile}" if wifi_profile and chosen.name == wifi_interface else ""), chosen.signal_percent, chosen.name)
    heading, icon, means = CONNECTION_KINDS.get(chosen.connection_type or ("ethernet" if chosen.interface_type == "Ethernet" else ""),
                                                ("Connection", "network-vpn-symbolic" if chosen.interface_type == "VPN or tunnel" else "network-wired-symbolic", ""))
    kind = {"Connected by cable": "Network cable", "Connected by mobile broadband": "Mobile broadband", "Connected through Bluetooth": "Bluetooth"}.get(heading, chosen.interface_type)
    detail = " · ".join(piece for piece in (kind, chosen.name, f"link speed {link_speed_text(chosen.link_speed_mbps)}" if link_speed_text(chosen.link_speed_mbps) else "") if piece)
    other = next((item for item in wifis if item is not chosen), None)
    if other is not None: detail += f". Wi-Fi ({other.ssid or other.connection_name or other.name}) is connected too, but this connection is the one in use."
    return ConnectionCard(heading, icon, chosen.connection_name or kind, f"Connected through {means}. This does not confirm internet access." if means else "Connected. This does not confirm internet access.",
                          detail, None, chosen.name)


Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, text=True, capture_output=True, timeout=8, check=False)


def _is_address(text: str) -> bool:
    try: ipaddress.ip_address(text); return True
    except ValueError: return False


def _split_nmcli(line: str) -> list[str]:
    """Split terse nmcli fields while accepting its escaped delimiters."""
    fields, current, escaped = [], [], False
    for char in line.rstrip("\n"):
        if escaped:
            current.append(char); escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            fields.append("".join(current)); current = []
        else:
            current.append(char)
    if escaped:
        current.append("\\")
    fields.append("".join(current))
    return fields


def format_rate(value: float | None) -> str:
    if value is None:
        return "Unavailable"
    units = ("B/s", "kB/s", "MB/s", "GB/s")  # decimal, as GNOME shows network speeds
    amount = value
    for unit in units:
        if amount < 1000 or unit == units[-1]:
            return f"{amount:.1f} {unit}"
        amount /= 1000
    return "Unavailable"


class TrafficSampler:
    """Derive rates from two valid counter samples and elapsed monotonic time."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._previous: tuple[float, dict[str, tuple[int | None, int | None]]] | None = None

    def reset(self) -> None:
        self._previous = None

    def sample(self, interfaces: tuple[NetworkInterface, ...]) -> tuple[InterfaceRate, ...]:
        now = self._clock()
        current = {item.name: (item.rx_bytes, item.tx_bytes) for item in interfaces}
        previous = self._previous
        self._previous = (now, current)
        if previous is None or now <= previous[0]:
            return tuple(InterfaceRate(item.name, None, None, item.rx_bytes, item.tx_bytes) for item in interfaces)
        elapsed = now - previous[0]
        results = []
        for item in interfaces:
            old = previous[1].get(item.name)
            rx_rate = self._rate(old[0], item.rx_bytes, elapsed) if old else None
            tx_rate = self._rate(old[1], item.tx_bytes, elapsed) if old else None
            results.append(InterfaceRate(item.name, rx_rate, tx_rate, item.rx_bytes, item.tx_bytes))
        return tuple(results)

    @staticmethod
    def _rate(old: int | None, new: int | None, elapsed: float) -> float | None:
        if old is None or new is None or elapsed <= 0 or new < old:
            return None
        return (new - old) / elapsed


class NetworkCollector:
    """Use bounded, local system sources and fixed command arguments only."""

    def __init__(self, sys_root: Path = Path("/sys"), resolv_conf: Path = Path("/etc/resolv.conf"), runner: Runner = _run) -> None:
        self.sys_root = sys_root
        self.resolv_conf = resolv_conf
        self._runner = runner

    @staticmethod
    def _read(path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8", errors="replace").strip()
        except (OSError, UnicodeError):
            return None

    @staticmethod
    def _number(value: str | None) -> int | None:
        try:
            number = int(value) if value is not None else None
            return number if number is None or number >= 0 else None
        except ValueError:
            return None

    def _command(self, args: list[str]) -> tuple[str | None, str | None]:
        try:
            result = self._runner(args)
        except FileNotFoundError:
            return None, "The required local network utility is unavailable."
        except subprocess.TimeoutExpired:
            return None, "A local network query timed out."
        except OSError as error:
            return None, f"Could not read local network information: {error}."
        if result.returncode != 0:
            return None, (result.stderr or "Local network information is unavailable.").strip()
        return result.stdout, None

    def _nmcli_status(self) -> tuple[dict[str, tuple[str, str, str]], dict[str, tuple[str | None, int | None]], dict[str, str], str | None]:
        output, error = self._command(["nmcli", "--terse", "--escape", "yes", "--fields", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"])
        if output is None:
            return {}, {}, {}, error
        statuses = {}
        for line in output.splitlines():
            fields = _split_nmcli(line)
            if len(fields) == 4 and fields[0]:
                statuses[fields[0]] = (fields[1], fields[2], fields[3] or "")
        wifi_output, _wifi_error = self._command(["nmcli", "--terse", "--escape", "yes", "--fields", "IN-USE,SSID,SIGNAL,DEVICE", "device", "wifi", "list", "--rescan", "no"])
        wifi = {}  # per Wi-Fi device: the network it is joined to, so two adapters never share one name
        if wifi_output is not None:
            for line in wifi_output.splitlines():
                fields = _split_nmcli(line)
                if len(fields) >= 3 and fields[0] == "*":
                    entry = (fields[1] or None, self._number(fields[2]))
                    wifi[fields[3] if len(fields) > 3 and fields[3] else "active"] = entry
                    wifi.setdefault("active", entry)
        uuids = {}
        for device, (kind, state, _connection) in statuses.items():
            if kind not in ("wifi", "ethernet") or not state.startswith("connected"):  # includes "connected (site only)" behind a sign-in page
                continue
            uuid_output, _uuid_error = self._command(["nmcli", "--get-values", "GENERAL.CON-UUID", "device", "show", device])
            uuid = (uuid_output or "").strip().splitlines()
            if uuid and uuid[0]:
                try:
                    uuids[device] = str(UUID(uuid[0]))
                except ValueError:
                    pass
        return statuses, wifi, uuids, None

    def _addresses(self) -> tuple[dict[str, tuple[tuple[NetworkAddress, ...], tuple[NetworkAddress, ...]]], str | None]:
        output, error = self._command(["ip", "--json", "address", "show"])
        if output is None:
            return {}, error
        try:
            data = json.loads(output)
        except json.JSONDecodeError:
            return {}, "The local address information could not be read."
        addresses = {}
        for item in data if isinstance(data, list) else []:
            name = item.get("ifname")
            if not isinstance(name, str):
                continue
            ipv4, ipv6 = [], []
            for info in item.get("addr_info", []):
                address, family = info.get("local"), info.get("family")
                if not isinstance(address, str) or family not in ("inet", "inet6"):
                    continue
                entry = NetworkAddress(address, info.get("prefixlen") if isinstance(info.get("prefixlen"), int) else None)
                (ipv4 if family == "inet" else ipv6).append(entry)
            addresses[name] = (tuple(ipv4), tuple(ipv6))
        return addresses, None

    def _route(self) -> tuple[str | None, str | None]:
        output, error = self._command(["ip", "--json", "route", "show", "default"])
        if output is None:
            return None, None
        try:
            routes = json.loads(output)
        except json.JSONDecodeError:
            return None, None
        for route in routes if isinstance(routes, list) else []:
            if isinstance(route, dict):
                gateway, device = route.get("gateway"), route.get("dev")
                return gateway if isinstance(gateway, str) else None, device if isinstance(device, str) else None
        return None, None

    def _dns(self, device: str | None = None) -> tuple[str, ...]:
        """The servers the connection really uses. Fedora's resolv.conf names only systemd-resolved's
        local stub (127.0.0.53), so NetworkManager is asked first."""
        if device:
            output, _error = self._command(["nmcli", "--terse", "--get-values", "IP4.DNS,IP6.DNS", "device", "show", device])
            servers = tuple(dict.fromkeys(part.strip() for line in (output or "").splitlines() for part in line.split("|") if _is_address(part.strip())))
            if servers: return servers
        text = self._read(self.resolv_conf) or ""
        servers = tuple(line.split()[1] for line in text.splitlines() if line.strip().startswith("nameserver ") and len(line.split()) >= 2)
        return tuple(server for server in servers if server != "127.0.0.53") or servers

    def _type(self, name: str, path: Path) -> str:
        if name == "lo": return "Loopback"
        if (path / "wireless").exists(): return "Wi-Fi"
        if name.startswith(("tun", "tap", "ppp", "wg")): return "VPN or tunnel"
        if not (path / "device").exists(): return "Virtual interface"
        return "Ethernet"

    def counters(self, names: tuple[str, ...]) -> dict[str, tuple[int | None, int | None]]:
        """Read only the changing byte counters for known interfaces."""
        root = self.sys_root / "class" / "net"
        return {name: (self._number(self._read(root / name / "statistics" / "rx_bytes")), self._number(self._read(root / name / "statistics" / "tx_bytes"))) for name in names}

    def link_marks(self) -> dict[str, str]:
        """Adapter -> how many times its link went up or down, straight from /sys. A changed answer means a cable
        was plugged or pulled, a Wi-Fi network was joined or left, or an adapter appeared: time to read everything again."""
        try: paths = sorted((self.sys_root / "class" / "net").iterdir())
        except OSError: return {}
        return {path.name: self._read(path / "carrier_changes") or "" for path in paths}

    def collect(self) -> NetworkSnapshot:
        statuses, wifi, uuids, nm_error = self._nmcli_status()
        addresses, ip_error = self._addresses()
        gateway, default_interface = self._route()
        net_root = self.sys_root / "class" / "net"
        try:
            paths = sorted(net_root.iterdir())
        except PermissionError:
            return NetworkSnapshot(datetime.now(), (), None, None, (), "permission_error", "Permission was denied while reading local network interfaces.")
        except OSError:
            return NetworkSnapshot(datetime.now(), (), None, None, (), "unavailable", "Local network interfaces are unavailable.")
        interfaces = []
        for path in paths:
            name = path.name
            nm_type, nm_state, connection = statuses.get(name, (None, None, None))
            ipv4, ipv6 = addresses.get(name, ((), ()))
            ssid, signal = wifi.get(name, wifi.get("active", (None, None))) if nm_type == "wifi" else (None, None)
            interfaces.append(NetworkInterface(name, self._type(name, path), self._read(path / "operstate"), nm_state, connection or None, nm_type, ssid, signal, self._number(self._read(path / "speed")), ipv4, ipv6, self._number(self._read(path / "statistics" / "rx_bytes")), self._number(self._read(path / "statistics" / "tx_bytes")), uuids.get(name)))
        interfaces.sort(key=lambda item: (not item.connected, item.interface_type in ("Virtual interface", "Loopback"), item.name))
        errors = [error for error in (nm_error, ip_error) if error]
        state = "ready" if interfaces else "unavailable"
        message = "Local connection information is available." if not errors else "Some local connection details are unavailable: " + " ".join(errors)
        return NetworkSnapshot(datetime.now(), tuple(interfaces), gateway, default_interface, self._dns(default_interface), state, message)
