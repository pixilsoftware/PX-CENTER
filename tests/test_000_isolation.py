"""Imported first by discovery (file names sort), before any test runs: every test reads and
writes settings, history and state in a throwaway folder, never in the real home folder."""
import atexit
import os
import shutil
import tempfile
import unittest

_HOME = tempfile.mkdtemp(prefix="mfc-tests-")
atexit.register(shutil.rmtree, _HOME, ignore_errors=True)
for _name in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):  # settings and saved history; storage tests build their own home
    os.environ[_name] = os.path.join(_HOME, _name.lower())


class IsolationTests(unittest.TestCase):
    def test_tests_use_a_throwaway_home(self):
        from my_fedora_center.network_usage import state_directory
        from my_fedora_center.settings import settings_path
        self.assertTrue(str(state_directory()).startswith(_HOME)); self.assertTrue(str(settings_path()).startswith(_HOME))
