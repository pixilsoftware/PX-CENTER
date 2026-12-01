import subprocess
import threading
import unittest

from my_fedora_center.services import Service, ServiceCollector, parse_services, service_state_category, service_state_counts, state_explanation


SYSTEM = "ssh.service loaded active running OpenSSH server daemon\nfailed.service loaded failed failed Failed example\n"
USER = "portal.service loaded inactive dead User portal service\n"


class ServiceCollectorTests(unittest.TestCase):
    def test_parses_system_and_user_services_and_states(self):
        calls = []
        def runner(args, _cancelled):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, USER if "--user" in args else SYSTEM, "")
        check = ServiceCollector(runner).check()
        system, user = check.sources
        self.assertEqual(system.services[0].name, "ssh.service")
        self.assertTrue(system.services[1].failed)
        self.assertEqual(user.services[0].active_state, "inactive")
        self.assertNotIn("--user", calls[0])
        self.assertIn("--user", calls[1])
        self.assertIn("Not running now", state_explanation(user.services[0]))

    def test_missing_permission_timeout_and_cancellation_are_distinguished(self):
        def missing(_args, _cancelled):
            raise FileNotFoundError()
        self.assertEqual([source.state for source in ServiceCollector(missing).check().sources], ["unavailable", "unavailable"])

        def permission(args, _cancelled):
            return subprocess.CompletedProcess(args, 1, "", "Failed to connect: Permission denied")
        self.assertEqual([source.state for source in ServiceCollector(permission).check().sources], ["permission_error", "permission_error"])

        def timeout(_args, _cancelled):
            raise subprocess.TimeoutExpired([], 30)
        self.assertEqual([source.state for source in ServiceCollector(timeout).check().sources], ["failed", "failed"])

        cancelled = threading.Event(); cancelled.set()
        check = ServiceCollector(lambda args, _cancelled: subprocess.CompletedProcess(args, 0, SYSTEM, "")).check(cancelled)
        self.assertEqual([source.state for source in check.sources], ["cancelled", "cancelled"])

    def test_selected_service_details_use_fixed_read_only_show_command(self):
        calls = []
        service = Service("ssh.service", "SSH", "active", "running", "loaded", "System services")
        def runner(args, _cancelled):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "Id=ssh.service\nActiveState=active\nUnitFileState=enabled\n", "")
        details = ServiceCollector(runner).details(service)
        self.assertEqual(details.state, "ready")
        self.assertIn(("UnitFileState", "enabled"), details.properties)
        self.assertEqual(calls[0][:3], ["systemctl", "show", "ssh.service"])
        invalid = Service("../bad.service", "", "", "", "", "System services")
        self.assertEqual(ServiceCollector(runner).details(invalid).state, "unavailable")

    def test_parser_ignores_non_service_and_malformed_rows(self):
        self.assertEqual(parse_services("bad row\nthing.socket loaded active running Socket\n", "System services"), ())

    def test_active_exited_service_is_not_described_or_filtered_as_running(self):
        completed = Service("oneshot.service", "One-shot task", "active", "exited", "loaded", "System services")
        running = Service("daemon.service", "Daemon", "active", "running", "loaded", "System services")
        self.assertFalse(completed.running)
        self.assertTrue(running.running)
        self.assertIn("finished its job successfully", state_explanation(completed))
        self.assertEqual(state_explanation(running), "Running now.")

    def test_state_summary_counts_every_raw_state_once_without_guessing(self):
        services = (
            Service("run.service", "", "active", "running", "loaded", "System services"),
            Service("done.service", "", "active", "exited", "loaded", "System services"),
            Service("stop.service", "", "inactive", "dead", "loaded", "System services"),
            Service("bad.service", "", "failed", "failed", "loaded", "System services"),
            Service("wait.service", "", "activating", "start", "loaded", "System services"),
        )
        self.assertEqual(service_state_category(services[-1]), "other")
        self.assertEqual(service_state_counts(services), {"running": 1, "completed": 1, "inactive": 1, "failed": 1, "other": 1})
