import unittest
from my_fedora_center.navigation import NavigationState


class NavigationTests(unittest.TestCase):
    def test_navigation_reaches_all_three_pages(self):
        navigation = NavigationState()
        self.assertEqual(navigation.current, "dashboard")
        self.assertEqual(navigation.show_startup(), "startup")
        self.assertEqual(navigation.show_performance(), "performance")
        self.assertEqual(navigation.show_dashboard(), "dashboard")

    def test_can_navigate_to_performance_and_back(self):
        navigation = NavigationState()
        self.assertEqual(navigation.show_performance(), "performance")
        self.assertEqual(navigation.show_dashboard(), "dashboard")

    def test_can_navigate_to_storage_and_back(self):
        navigation = NavigationState()
        self.assertEqual(navigation.show_storage(), "storage")
        self.assertEqual(navigation.show_dashboard(), "dashboard")

    def test_can_navigate_to_updates_and_back(self):
        navigation = NavigationState()
        self.assertEqual(navigation.show_updates(), "updates")
        self.assertEqual(navigation.show_dashboard(), "dashboard")

    def test_can_navigate_to_services_and_back(self):
        navigation = NavigationState()
        self.assertEqual(navigation.show_services(), "services")
        self.assertEqual(navigation.show_dashboard(), "dashboard")

    def test_can_navigate_to_hardware_and_back(self):
        navigation = NavigationState()
        self.assertEqual(navigation.show_hardware(), "hardware")
        self.assertEqual(navigation.show_dashboard(), "dashboard")

    def test_can_navigate_to_network_and_back(self):
        navigation = NavigationState()
        self.assertEqual(navigation.show_network(), "network")
        self.assertEqual(navigation.show_dashboard(), "dashboard")

    def test_can_navigate_to_diagnostics_and_back(self):
        navigation = NavigationState()
        self.assertEqual(navigation.show_diagnostics(), "diagnostics")
        self.assertEqual(navigation.show_dashboard(), "dashboard")

    def test_can_navigate_to_startup_applications_and_back(self):
        navigation = NavigationState()
        self.assertEqual(navigation.show_startup_apps(), "startup_apps")
        self.assertEqual(navigation.show_dashboard(), "dashboard")

    def test_can_navigate_to_software_and_back(self):
        navigation = NavigationState()
        self.assertEqual(navigation.show_software(), "software")
        self.assertEqual(navigation.show_dashboard(), "dashboard")
