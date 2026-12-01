"""Small, testable navigation state for the two approved application views."""
from dataclasses import dataclass


@dataclass
class NavigationState:
    current: str = "dashboard"

    def show_startup(self) -> str:
        self.current = "startup"
        return self.current

    def show(self, page: str) -> str:
        self.current = page
        return self.current

    def show_dashboard(self) -> str:
        self.current = "dashboard"
        return self.current

    def show_performance(self) -> str:
        self.current = "performance"
        return self.current

    def show_storage(self) -> str:
        self.current = "storage"
        return self.current

    def show_updates(self) -> str:
        self.current = "updates"
        return self.current

    def show_services(self) -> str:
        self.current = "services"
        return self.current

    def show_hardware(self) -> str:
        self.current = "hardware"
        return self.current

    def show_network(self) -> str:
        self.current = "network"
        return self.current

    def show_diagnostics(self) -> str:
        self.current = "diagnostics"
        return self.current

    def show_startup_apps(self) -> str:
        self.current = "startup_apps"
        return self.current

    def show_software(self) -> str:
        self.current = "software"
        return self.current
