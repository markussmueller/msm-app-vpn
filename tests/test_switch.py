"""Tests the root switch script as install writes it, run against a temporary folder and a fake launchctl.

    /usr/bin/python3 -m unittest discover -s tests

Needs no admin rights and touches no real launchd job: the script under test is generated with the
temporary paths baked in, the same way install bakes in the real ones.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import plistlib
import subprocess
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader("msm_app_vpn", os.path.join(HERE, "..", "msm-app-vpn"))
spec = importlib.util.spec_from_loader("msm_app_vpn", loader)
vpn = importlib.util.module_from_spec(spec)
loader.exec_module(vpn)

FAKE_LAUNCHCTL = """#!/bin/sh
# Records each call; "loaded" exists while the fake job is loaded, "disabled" while launchd has it disabled.
echo "$*" >> '{d}/calls'
case "$1" in
  print) [ -e '{d}/loaded' ] ;;
  print-disabled) echo 'disabled services = {{'
                  if [ -e '{d}/disabled' ]; then echo '	"msm.app-vpn" => disabled'; fi
                  echo '}}' ;;
  bootout) rm -f '{d}/loaded'
           if [ -e '{d}/flip' ]; then rm -f '{d}/switch/off'; fi
           if [ -e '{d}/nord-after-bootout' ]; then mv '{d}/nord-after-bootout' '{d}/nord'; fi ;;
  bootstrap) touch '{d}/loaded' ;;
  enable) rm -f '{d}/disabled' ;;
  disable) touch '{d}/disabled' ;;
esac
"""

# `scutil --nc list` as this Mac prints it. "nord" holds the NordVPN service's status, one line per call (the
# last line stays); Tailscale, another network extension VPN, is always connected.
FAKE_SCUTIL = """#!/bin/sh
[ "$1 $2" = "--nc list" ] || exit 64
s=$(head -n 1 '{d}/nord' 2>/dev/null)
[ -n "$s" ] || s=Disconnected
if [ "$(wc -l < '{d}/nord' 2>/dev/null)" -gt 1 ]; then tail -n +2 '{d}/nord' > '{d}/nord.next'; mv '{d}/nord.next' '{d}/nord'; fi
echo 'Available network connection services in the current set (*=enabled):'
echo "* ($s)   882246A0-F192-4A1E-A94E-244FA5CAD225 VPN (com.nordvpn.NordVPN) \\"NordVPN - NordLynx\\"             [VPN:com.nordvpn.NordVPN]"
echo '* (Connected)      3DE01B05-7843-444B-91E7-B50DB03E4419 VPN (io.tailscale.ipn.macsys) "Tailscale"                      [VPN:io.tailscale.ipn.macsys]'
"""


class SwitchScript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        self.flag = os.path.join(d, "switch", "off")
        os.mkdir(os.path.join(d, "switch"))
        self.plist = os.path.join(d, "job.plist")
        open(self.plist, "w").close()
        fakes = {}
        for name, text in (("launchctl", FAKE_LAUNCHCTL), ("scutil", FAKE_SCUTIL)):
            fakes[name] = os.path.join(d, name)
            with open(fakes[name], "w") as f:
                f.write(text.format(d=d))
            os.chmod(fakes[name], 0o755)
        self.script = os.path.join(d, "switch.sh")
        with open(self.script, "w") as f:
            f.write(vpn.switch_script(flag=self.flag, plist=self.plist, label="msm.app-vpn",
                                      launchctl=fakes["launchctl"], scutil=fakes["scutil"], settle=0))

    def tearDown(self):
        self.tmp.cleanup()

    def nord(self, *states):
        with open(os.path.join(self.d, "nord"), "w") as f:
            f.write("".join(s + "\n" for s in states))

    def disabled(self):
        return os.path.exists(os.path.join(self.d, "disabled"))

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
        self.stdout = r.stdout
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
        open(os.path.join(self.d, "disabled"), "w").close()
        calls, loaded = self.run_switch(loaded=False)
        self.assertEqual(calls, [])
        self.assertFalse(loaded)

    def test_flag_file_and_booted_out_but_enabled_gets_disabled(self):
        # Switched off while paused for NordVPN: the job is out but still enabled; off must survive a restart.
        open(self.flag, "w").close()
        calls, loaded = self.run_switch(loaded=False)
        self.assertEqual(calls, ["disable system/msm.app-vpn"])
        self.assertFalse(loaded)
        self.assertTrue(self.disabled())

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
        for bad in ("scutil", "/tmp/$(x)"):
            with self.assertRaises(vpn.Stop):
                vpn.switch_script(scutil=bad)
        for bad in (-1, 31, "2", True):
            with self.assertRaises(vpn.Stop):
                vpn.switch_script(settle=bad)


    # ---- the NordVPN app (paused)

    def test_nordvpn_connected_pauses_without_disabling(self):
        self.nord("Connected")
        calls, loaded = self.run_switch(loaded=True)
        self.assertEqual(calls, ["bootout system/msm.app-vpn"])
        self.assertFalse(loaded)
        self.assertFalse(self.disabled())
        self.assertIn("paused: the NordVPN app is connected", self.stdout)
        self.assertFalse(os.path.exists(self.flag))   # his on/off flag is never touched

    def test_nordvpn_connected_and_already_out_does_nothing(self):
        self.nord("Connected")
        calls, loaded = self.run_switch(loaded=False)
        self.assertEqual(calls, [])
        self.assertFalse(loaded)

    def test_nordvpn_disconnected_starts_the_job_again(self):
        self.nord("Disconnected")
        calls, loaded = self.run_switch(loaded=False)
        self.assertEqual(calls, ["enable system/msm.app-vpn", "bootstrap system %s" % self.plist])
        self.assertTrue(loaded)

    def test_transient_states_count_as_connected(self):
        # Connecting: step aside before NordVPN takes the routes. Disconnecting: wait until it has let them go.
        for st in ("Connecting", "Reasserting", "Disconnecting"):
            self.nord(st)
            calls, loaded = self.run_switch(loaded=True)
            self.assertEqual(calls, ["bootout system/msm.app-vpn"], st)
            calls, loaded = self.run_switch(loaded=False)
            self.assertEqual(calls, [], st)
            self.assertFalse(loaded, st)

    def test_invalid_counts_as_disconnected(self):
        self.nord("Invalid")
        calls, loaded = self.run_switch(loaded=False)
        self.assertIn("bootstrap system %s" % self.plist, calls)

    def test_other_vpn_connected_is_not_nordvpn(self):
        # The fake always lists Tailscale as Connected: that alone never pauses.
        calls, loaded = self.run_switch(loaded=True)
        self.assertEqual(calls, [])
        self.assertTrue(loaded)

    def test_nordvpn_and_flag_off_stays_off_and_disabled(self):
        open(self.flag, "w").close()
        self.nord("Connected")
        calls, loaded = self.run_switch(loaded=True)
        self.assertEqual(calls, ["disable system/msm.app-vpn", "bootout system/msm.app-vpn"])
        self.assertTrue(self.disabled())
        calls, loaded = self.run_switch(loaded=False)
        self.assertEqual(calls, [])
        self.assertFalse(loaded)
        self.assertTrue(self.disabled())

    def test_switched_on_while_paused_clears_disabled_but_does_not_start(self):
        open(os.path.join(self.d, "disabled"), "w").close()
        self.nord("Connected")
        calls, loaded = self.run_switch(loaded=False)
        self.assertEqual(calls, ["enable system/msm.app-vpn"])
        self.assertFalse(loaded)
        self.assertFalse(self.disabled())

    def test_nordvpn_disconnects_during_bootout_converges_to_on(self):
        self.nord("Connected")
        with open(os.path.join(self.d, "nord-after-bootout"), "w") as f:
            f.write("Disconnected\n")
        calls, loaded = self.run_switch(loaded=True)
        self.assertEqual(calls, ["bootout system/msm.app-vpn", "enable system/msm.app-vpn",
                                 "bootstrap system %s" % self.plist])
        self.assertTrue(loaded)

    def test_nordvpn_reconnecting_during_settle_does_not_start(self):
        # A passing Disconnected (first look), then Connecting again (the look after the settle): no flap.
        self.nord("Disconnected", "Connecting")
        calls, loaded = self.run_switch(loaded=False)
        self.assertEqual(calls, [])
        self.assertFalse(loaded)

    def test_scutil_failing_counts_as_disconnected(self):
        with open(os.path.join(self.d, "scutil"), "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        calls, loaded = self.run_switch(loaded=False)
        self.assertIn("bootstrap system %s" % self.plist, calls)


class Detection(unittest.TestCase):
    """The Python side (status, on, doctor, install) and the root script use the same pattern."""
    LIST = ('* (%s)   882246A0-F192-4A1E-A94E-244FA5CAD225 VPN (com.nordvpn.NordVPN) "NordVPN - NordLynx"'
            '             [VPN:com.nordvpn.NordVPN]')

    def matches(self, line):
        import re
        return re.search(vpn.NORD_RE, line, re.I) is not None

    def test_states(self):
        for st in vpn.NORD_ACTIVE:
            self.assertTrue(self.matches(self.LIST % st), st)
        for st in ("Disconnected", "Invalid"):
            self.assertFalse(self.matches(self.LIST % st), st)

    def test_other_protocols_and_vpns(self):
        self.assertTrue(self.matches('* (Connected)   ABC VPN (com.nordvpn.macos) "NordVPN IKEv2"'))
        self.assertTrue(self.matches('  (Connecting)  ABC IPSec "NordVPN - OpenVPN"'))
        self.assertFalse(self.matches('* (Connected)   3DE0 VPN (io.tailscale.ipn.macsys) "Tailscale"'))
        self.assertFalse(self.matches('* (Connected)   ABC VPN (com.example.vpn) "Work"'))


class Status(unittest.TestCase):
    """What `status`, `--line`, `--json` and `on` say, with the system around them faked (no network, no launchd)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        info = os.path.join(d, "installed.json")
        with open(info, "w") as f:
            json.dump({"apps": ["/Applications/ChatGPT.app"], "country": "US", "home_country": "CH",
                       "switch_uid": os.getuid()}, f)
        os.mkdir(os.path.join(d, "switch"))
        self.flag = os.path.join(d, "switch", "off")
        self.nord = False
        self.loaded = [True]   # what daemon_loaded answers, one value per call (the last stays)
        exits = {"normal": ("203.0.113.7", "CH"), "vpn": ("198.51.100.9", "US")}
        curl = mock.Mock(stdout="200")

        def loaded():
            return self.loaded.pop(0) if len(self.loaded) > 1 else self.loaded[0]

        patches = [
            mock.patch.object(vpn, "ROOT_PUBLIC", info), mock.patch.object(vpn, "FLAG", self.flag),
            mock.patch.object(vpn, "SWITCH_DIR", os.path.join(d, "switch")),
            mock.patch.object(vpn, "nordvpn_app_connected", lambda: self.nord),
            mock.patch.object(vpn, "daemon_loaded", loaded),
            mock.patch.object(vpn, "daemon_running", lambda: True),
            mock.patch.object(vpn, "ROOT_PROBE", info),
            mock.patch.object(vpn, "trace", lambda probe=False, **k: exits["vpn" if probe else "normal"]),
            mock.patch.object(vpn, "matching_processes", lambda apps: {a: 1 for a in apps}),
            mock.patch.object(vpn, "switch_installed", lambda info: True),
            mock.patch.object(vpn.subprocess, "run", lambda *a, **k: curl),
            mock.patch.object(vpn.time, "sleep", lambda s: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.exits = exits

    def line(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = vpn.cmd_status(["--line"])
        return out.getvalue().strip(), code

    def test_on(self):
        self.assertEqual(self.line(), ("On · ChatGPT exit in US", 0))

    def test_paused_while_nordvpn_is_connected(self):
        self.nord, self.loaded = True, [False]
        self.exits["normal"] = ("198.51.100.1", "US")   # the whole Mac exits through NordVPN: not a problem now
        self.assertEqual(self.line(), ("Paused · NordVPN app is connected, whole Mac on the VPN", 0))
        g = vpn.gather()
        self.assertEqual((g["state"], g["paused"], g["nordvpn_app"], g["switched_off"]), ("paused", True, True, False))

    def test_paused_waits_for_the_switch_to_follow(self):
        self.nord, self.loaded = True, [True, True, False]
        self.assertEqual(self.line(), ("Paused · NordVPN app is connected, whole Mac on the VPN", 0))

    def test_paused_but_still_running_is_a_problem(self):
        self.nord, self.loaded = True, [True]
        with mock.patch.object(vpn, "SWITCH_INTERVAL", 0), mock.patch.object(vpn, "SWITCH_SETTLE", 0):
            self.assertEqual(self.line(), ("Problem · still on while the NordVPN app is connected", 1))

    def test_off_while_nordvpn_is_connected(self):
        open(self.flag, "w").close()
        self.nord, self.loaded = True, [False]
        self.assertEqual(self.line(), ("Off · NordVPN app is connected, whole Mac on the VPN", 0))

    def test_off(self):
        open(self.flag, "w").close()
        self.loaded = [False]
        self.assertEqual(self.line(), ("Off · all apps on the normal line", 0))

    def test_other_vpn_still_warns(self):
        self.exits["normal"] = ("198.51.100.1", "US")
        line, code = self.line()
        self.assertTrue(line.startswith("Problem · the normal line also exits in US"), line)
        self.assertEqual(code, 1)

    def test_on_while_nordvpn_is_connected_says_when_it_starts(self):
        open(self.flag, "w").close()
        self.nord, self.loaded = True, [False]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = vpn.switch(off=False)
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(self.flag))
        self.assertEqual(out.getvalue().strip(),
                         "On: paused while the NordVPN app is connected; starts when it disconnects")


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
            self.assertEqual(sw["WatchPaths"], [vpn.SWITCH_DIR] + vpn.SWITCH_WATCH)
            self.assertEqual(sw["StartInterval"], vpn.SWITCH_INTERVAL)
            self.assertTrue(sw["RunAtLoad"])

    def test_installed_script_uses_fixed_paths(self):
        text = vpn.switch_script()
        self.assertIn("FLAG='%s'" % vpn.FLAG, text)
        self.assertIn("LAUNCHCTL='/bin/launchctl'", text)
        self.assertIn("SCUTIL='/usr/sbin/scutil'", text)
        self.assertIn("SETTLE=%d" % vpn.SWITCH_SETTLE, text)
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
