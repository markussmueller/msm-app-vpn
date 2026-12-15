"""Tests the root switch script as install writes it, run against a temporary folder and a fake launchctl.

    /usr/bin/python3 -m unittest discover -s tests

Needs no admin rights and touches no real launchd job: the script under test is generated with the
temporary paths baked in, the same way install bakes in the real ones.
"""
import importlib.machinery
import importlib.util
import os
import plistlib
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader("msm_app_vpn", os.path.join(HERE, "..", "msm-app-vpn"))
spec = importlib.util.spec_from_loader("msm_app_vpn", loader)
vpn = importlib.util.module_from_spec(spec)
loader.exec_module(vpn)

FAKE_LAUNCHCTL = """#!/bin/sh
# Records each call; "loaded" exists while the fake job is loaded.
echo "$*" >> '{d}/calls'
case "$1" in
  print) [ -e '{d}/loaded' ] ;;
  bootout) rm -f '{d}/loaded'; if [ -e '{d}/flip' ]; then rm -f '{d}/switch/off'; fi ;;
  bootstrap) touch '{d}/loaded' ;;
  enable|disable) : ;;
esac
"""


class SwitchScript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        self.flag = os.path.join(d, "switch", "off")
        os.mkdir(os.path.join(d, "switch"))
        self.plist = os.path.join(d, "job.plist")
        open(self.plist, "w").close()
        fake = os.path.join(d, "launchctl")
        with open(fake, "w") as f:
            f.write(FAKE_LAUNCHCTL.format(d=d))
        os.chmod(fake, 0o755)
        self.script = os.path.join(d, "switch.sh")
        with open(self.script, "w") as f:
            f.write(vpn.switch_script(flag=self.flag, plist=self.plist, label="msm.app-vpn", launchctl=fake))

    def tearDown(self):
        self.tmp.cleanup()

    def run_switch(self, loaded):
        for p in ("calls",):
            if os.path.exists(os.path.join(self.d, p)):
                os.remove(os.path.join(self.d, p))
        marker = os.path.join(self.d, "loaded")
        if loaded:
            open(marker, "w").close()
        elif os.path.exists(marker):
            os.remove(marker)
        r = subprocess.run(["/bin/sh", self.script], capture_output=True, text=True, env={}, cwd=self.d)
        self.assertEqual(r.returncode, 0, r.stderr)
        calls_path = os.path.join(self.d, "calls")
        calls = []
        if os.path.exists(calls_path):
            with open(calls_path) as f:
                calls = f.read().split("\n")
        return [c for c in calls if c and not c.startswith("print")], os.path.exists(marker)

    def test_flag_file_and_loaded_switches_off(self):
        open(self.flag, "w").close()
        calls, loaded = self.run_switch(loaded=True)
        self.assertEqual(calls, ["disable system/msm.app-vpn", "bootout system/msm.app-vpn"])
        self.assertFalse(loaded)

    def test_flip_during_bootout_converges_to_the_new_state(self):
        # He switches on again while the slow bootout runs: the script looks again and starts the job.
        open(self.flag, "w").close()
        open(os.path.join(self.d, "flip"), "w").close()
        calls, loaded = self.run_switch(loaded=True)
        self.assertEqual(calls, ["disable system/msm.app-vpn", "bootout system/msm.app-vpn",
                                 "enable system/msm.app-vpn", "bootstrap system %s" % self.plist])
        self.assertTrue(loaded)

    def test_flag_file_and_not_loaded_does_nothing(self):
        open(self.flag, "w").close()
        calls, loaded = self.run_switch(loaded=False)
        self.assertEqual(calls, [])
        self.assertFalse(loaded)

    def test_no_flag_and_not_loaded_switches_on(self):
        calls, loaded = self.run_switch(loaded=False)
        self.assertEqual(calls, ["enable system/msm.app-vpn", "bootstrap system %s" % self.plist])
        self.assertTrue(loaded)

    def test_no_flag_and_loaded_does_nothing(self):
        calls, loaded = self.run_switch(loaded=True)
        self.assertEqual(calls, [])
        self.assertTrue(loaded)

    def test_symlink_counts_as_absent(self):
        target = os.path.join(self.d, "elsewhere")
        open(target, "w").close()
        os.symlink(target, self.flag)
        calls, loaded = self.run_switch(loaded=True)
        self.assertEqual(calls, [])
        self.assertTrue(loaded)

    def test_dangling_symlink_counts_as_absent(self):
        os.symlink(os.path.join(self.d, "missing"), self.flag)
        calls, loaded = self.run_switch(loaded=False)
        self.assertIn("bootstrap system %s" % self.plist, calls)
        self.assertTrue(loaded)

    def test_folder_counts_as_absent(self):
        os.mkdir(self.flag)
        calls, loaded = self.run_switch(loaded=False)
        self.assertIn("bootstrap system %s" % self.plist, calls)
        self.assertTrue(loaded)

    def test_missing_job_plist_is_not_started(self):
        os.remove(self.plist)
        calls, loaded = self.run_switch(loaded=False)
        self.assertEqual(calls, [])
        self.assertFalse(loaded)

    def test_hostile_flag_name_is_not_run(self):
        # The script never interpolates anything from the folder, so a file named like a command is just a name.
        open(os.path.join(self.d, "switch", "$(touch pwned)"), "w").close()
        self.run_switch(loaded=False)
        self.assertFalse(os.path.exists(os.path.join(self.d, "pwned")))
        self.assertFalse(os.path.exists("pwned"))

    def test_unsafe_paths_are_refused(self):
        for bad in ("/tmp/it's", "relative/off", "/tmp/$(x)", "/tmp/a`b`", "/tmp/a\nb"):
            with self.assertRaises(vpn.Stop):
                vpn.switch_script(flag=bad)
        with self.assertRaises(vpn.Stop):
            vpn.switch_script(label="x; rm")


class Generated(unittest.TestCase):
    def test_plists_parse_and_lint(self):
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("a.plist", vpn.daemon_plist()), ("b.plist", vpn.switch_plist())):
                p = os.path.join(d, name)
                with open(p, "w") as f:
                    f.write(text)
                r = subprocess.run(["/usr/bin/plutil", "-lint", p], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout)
            sw = plistlib.loads(vpn.switch_plist().encode())
            self.assertEqual(sw["ProgramArguments"], ["/bin/sh", vpn.SWITCH_SCRIPT])
            self.assertEqual(sw["WatchPaths"], [vpn.SWITCH_DIR])
            self.assertTrue(sw["RunAtLoad"])

    def test_installed_script_uses_fixed_paths(self):
        text = vpn.switch_script()
        self.assertIn("FLAG='%s'" % vpn.FLAG, text)
        self.assertIn("LAUNCHCTL='/bin/launchctl'", text)
        self.assertNotIn("$HOME", text)
        r = subprocess.run(["/bin/sh", "-n"], input=text, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_switch_uid_validation(self):
        for bad in (0, -1, True, "501", None, 1.5):
            with self.assertRaises(vpn.Stop):
                vpn.valid_switch_uid(bad)
        os.environ.pop("SUDO_UID", None)
        self.assertEqual(vpn.valid_switch_uid(os.getuid()), os.getuid())
        os.environ["SUDO_UID"] = str(os.getuid() + 1)
        try:
            with self.assertRaises(vpn.Stop):
                vpn.valid_switch_uid(os.getuid())
        finally:
            del os.environ["SUDO_UID"]


if __name__ == "__main__":
    unittest.main()
