"""Tests of scripts/notify-vpn.sh: which VPN messages are sent, with which
duration, and when none is. They go through the real scripts/notify.sh to a
stub webhook. How Gluetun's hooks call it is tested in
tests/notify-in-images.sh."""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
from shells import no_busybox  # noqa: E402
from webhook_stub import WebhookStub  # noqa: E402

SCRIPT = os.path.join(ROOT, "scripts", "notify-vpn.sh")
A, B, C = "203.0.113.7", "198.51.100.4", "2001:db8::7"
FAKE_DATE = """#!/bin/sh
if [ "$*" = +%s ]; then echo "$FAKE_NOW"; else exec /bin/date "$@"; fi
"""


@unittest.skipUnless(shutil.which("curl") or shutil.which("wget"), "needs curl or wget")
class VpnCase(unittest.TestCase):
    shell = ("/bin/sh",)

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.state = os.path.join(self.tmp, "state")
        with open(os.path.join(self.tmp, "date"), "w", encoding="ascii") as fh:
            fh.write(FAKE_DATE)
        os.chmod(fh.name, 0o755)
        self.now, self.uptime = 1_800_000_000, 5000
        self.stub = WebhookStub(("200",))
        self.addCleanup(self.stub.close)

    def call(self, event, ip=A, run="1", events="vpn", place="", cause="", **env):
        args = ["--state", self.state, "--run", run, "--uptime", str(self.uptime),
                "--ip", ip, "--place", place]
        if cause:
            args += ["--cause", cause]
        before = len(self.stub.requests)
        proc = subprocess.run(
            [*self.shell, SCRIPT, *args, event], capture_output=True, text=True, timeout=30,
            env={"PATH": self.tmp + ":" + os.environ["PATH"], "FAKE_NOW": str(self.now),
                 "SCRIPT_NOTIFY_URL": self.stub.url, "NOTIFY_EVENTS": events, "no_proxy": "*", **env})
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.said = proc.stdout
        new = [p["embeds"][0] for p in self.stub.payloads()[before:]]
        self.assertLessEqual(len(new), 1)
        return (new[0]["title"], new[0]["description"]) if new else None

    def wait(self, seconds):
        self.now += seconds
        self.uptime += seconds


class Messages(VpnCase):
    def test_connected_then_back(self):
        self.assertEqual(self.call("up", place="Netherlands"),
                         ("VPN connected", f"Public IP {A} (Netherlands)"))
        embed = self.stub.payloads()[0]["embeds"][0]
        self.assertEqual((embed["color"], embed["timestamp"]),
                         (0x00ff00, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))))
        self.assertIsNone(self.call("down"))
        self.wait(180)
        self.assertEqual(self.call("up"), ("VPN back after 3 min", f"Public IP {A}"))

    def test_durations(self):
        for seconds, text in ((0, "0 s"), (59, "59 s"), (60, "1 min"), (89, "1 min"),
                              (3569, "59 min"), (3590, "1 h"), (7500, "2 h 5 min"),
                              (86400, "1 d"), (90000, "1 d 1 h")):
            with self.subTest(seconds=seconds):
                if os.path.exists(self.state):
                    os.unlink(self.state)
                self.call("up")
                self.call("down")
                self.wait(seconds)
                self.assertEqual(self.call("up")[0], f"VPN back after {text}")

    def test_the_first_down_counts(self):
        # Gluetun runs the down command after every failed attempt.
        self.call("up")
        for _ in range(5):
            self.call("down")
            self.wait(60)
        self.assertEqual(self.call("up")[0], "VPN back after 5 min")

    def test_never_connected_is_not_an_outage(self):
        self.call("down")
        self.assertFalse(os.path.exists(self.state))
        self.wait(600)
        self.assertEqual(self.call("up")[0], "VPN connected")

    def test_another_address_after_an_outage(self):
        self.call("up")
        self.call("down")
        self.wait(120)
        self.assertEqual(self.call("up", ip=C, place="Sweden"),
                         ("VPN back after 2 min", f"Public IP {C} (Sweden), was {A}"))

    def test_another_address_without_an_outage(self):
        self.call("up")
        for event in ("up", "ip"):
            self.assertIsNone(self.call(event))
            self.assertIsNone(self.call(event, ip=""))
        self.assertEqual(self.call("ip", ip=B), ("VPN public IP changed", f"Public IP {B}, was {A}"))
        self.assertEqual(self.stub.payloads()[-1]["embeds"][0]["color"], 0x0099ff)
        self.assertIsNone(self.call("ip", ip=B))

    def test_address_not_known(self):
        self.assertEqual(self.call("up", ip=""),
                         ("VPN connected", "Gluetun could not look up the public IP."))
        self.assertIsNone(self.call("ip", ip=A))    # known now, and none to compare with
        self.call("down")
        self.wait(60)
        self.call("up", ip="")
        self.call("down")
        self.wait(60)
        self.wait(3600)
        self.assertEqual(self.call("up", ip=B)[1], f"Public IP {B}")    # A was never sent

    def test_ip_event_while_down(self):
        self.call("up")
        self.call("down")
        self.assertIsNone(self.call("ip", ip=B))

    def test_only_when_wanted(self):
        for events in ("", "port", "port,download,service", "vpnx"):
            for event in ("up", "down", "ip"):
                self.assertIsNone(self.call(event, events=events))
                self.assertFalse(os.path.exists(self.state))
        self.assertEqual(self.call("up", events=" Port , VPN")[0], "VPN connected")

    def test_place_and_address_are_cleaned(self):
        self.assertEqual(self.call("up", ip="203.0.113.7; id", place="*x*\n[y](http://z)"),
                         ("VPN connected", "Gluetun could not look up the public IP."))
        os.unlink(self.state)
        self.assertEqual(self.call("up", place="*x*\n[y](http://z)")[1], f"Public IP {A} (xy(http://z))")


class RestartsAndClocks(VpnCase):
    def test_stopped_and_started(self):
        self.call("up")
        self.call("down", cause="stopped")
        self.wait(3 * 86400)
        self.assertEqual(self.call("up", run="2")[0], "VPN connected")

    def test_killed_and_started(self):
        self.call("up")
        self.wait(500)
        self.call("down", run="2")     # a failed attempt of the new run
        self.wait(500)
        self.assertEqual(self.call("up", run="2", ip=B), ("VPN connected", f"Public IP {B}, was {A}"))

    def test_restarted_during_an_outage(self):
        self.call("up")
        self.call("down")
        self.wait(1200)
        self.call("down", cause="stopped")
        self.call("down", run="2")
        self.wait(600)
        self.assertEqual(self.call("up", run="2")[0], "VPN back after 30 min")

    def test_clock_set(self):
        for step in (-7200, 86400 * 400):
            with self.subTest(step=step):
                self.call("up")
                self.call("down")
                self.wait(180)
                self.now += step
                self.assertEqual(self.call("up")[0], "VPN back after 3 min")
                os.unlink(self.state)

    def after_reboot(self, clock_step):
        self.call("up")
        self.call("down")
        with open(self.state, encoding="ascii") as fh:
            text = fh.read()
        with open(self.state, "w", encoding="ascii") as fh:
            boot = text.split("since_boot=")[1].split("\n")[0]
            fh.write(text.replace(boot, "another-boot"))
        self.now += clock_step
        self.uptime = 60
        return self.call("up", run="2")[0]

    def test_reboot_during_an_outage(self):
        self.assertEqual(self.after_reboot(1200), "VPN back after 20 min")

    def test_reboot_with_a_wrong_clock(self):
        for step in (-5000, 86400 * 365):
            with self.subTest(step=step):
                self.assertEqual(self.after_reboot(step), "VPN connected")
                os.unlink(self.state)

    def test_broken_state(self):
        for text in ("", "status=down\n", "status=down\nsince=x\nsince_uptime=$(id)\nsent=08\n",
                     "\0\xff\n===\nstatus=up=\nwindow=99999999999999999999\n"):
            with self.subTest(text=text):
                with open(self.state, "w", encoding="latin-1") as fh:
                    fh.write(text)
                self.assertEqual(self.call("up")[0], "VPN connected")


class Flapping(VpnCase):
    def flap(self, down=20, up=100, ip=A):
        self.call("down")
        self.wait(down)
        message = self.call("up", ip=ip)
        self.wait(up)
        return message

    def test_three_an_hour(self):
        self.call("up")
        self.wait(100)
        self.assertEqual(self.flap()[0], "VPN back after 20 s")
        title, text = self.flap()
        self.assertEqual(title, "VPN back after 20 s")
        self.assertIn("That was message 3 within an hour. For the next 56 min, only outages "
                      "of 10 minutes or more are reported.", text)
        for n in range(20):
            self.assertIsNone(self.flap(ip=B if n % 2 else C))
            self.assertIn("No message", self.said)
        self.wait(1200)
        self.assertEqual(self.flap(), ("VPN back after 20 s",
                         f"Public IP {A}\nNot reported since the last message: 20 more."))
        self.assertEqual(self.flap()[1], f"Public IP {A}")
        self.assertIn("message 3", self.flap()[1])
        self.assertIsNone(self.flap())

    def test_a_long_outage_is_always_reported(self):
        self.call("up")
        for _ in range(4):
            self.flap()
        self.assertEqual(self.flap(down=600),
                         ("VPN back after 10 min",
                          f"Public IP {A}\nNot reported since the last message: 2 more."))
        self.assertIsNone(self.flap())

    def test_address_changes_count_too(self):
        got = [self.call("up")] + [self.call("ip", ip=B if n % 2 else C) for n in range(10)]
        self.assertEqual(sum(m is not None for m in got), 3)

    def test_clock_set_back_does_not_silence(self):
        self.call("up")
        for _ in range(3):
            self.flap()
        self.now -= 86400
        self.assertIsNotNone(self.flap())


class Failures(VpnCase):
    def test_state_cannot_be_written(self):
        proc = subprocess.run([*self.shell, SCRIPT, "--state", self.tmp + "/no/state", "--ip", A, "up"],
                              capture_output=True, text=True, timeout=30,
                              env={**os.environ, "NOTIFY_EVENTS": "vpn", "SCRIPT_NOTIFY_URL": self.stub.url})
        self.assertEqual(proc.returncode, 1)
        self.assertIn("cannot write", proc.stderr)
        self.assertEqual(self.stub.requests, [])

    def test_usage(self):
        for args in ([], ["sideways"], ["--ip"], ["up", "down"], ["--nope", "up"], ["--cause", "x", "down"]):
            proc = subprocess.run([*self.shell, SCRIPT, *args], capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 2, args)

    def test_a_hanging_webhook_holds_the_caller_for_two_seconds(self):
        self.stub.close()
        self.stub = WebhookStub(("hang",))
        self.addCleanup(self.stub.close)
        start = time.monotonic()
        # capture_output reads to the end, as Gluetun does.
        self.call("up")
        self.assertLess(time.monotonic() - start, 4)

    def test_state_is_small_and_private_enough(self):
        self.call("up")
        self.assertEqual(os.listdir(self.tmp).count("state"), 1)
        self.assertFalse([f for f in os.listdir(self.tmp) if f.startswith("state.")])
        self.assertFalse(os.stat(self.state).st_mode & stat.S_IWOTH)


class Shells(unittest.TestCase):
    @unittest.skipIf(no_busybox(), f"nothing here ran with busybox sh: {no_busybox()}")
    def test_busybox_is_among_them(self):
        self.assertIn("MessagesBusybox", globals())


if not no_busybox():
    # The same tests with busybox sh, the shell of the Gluetun image.
    for case in (Messages, RestartsAndClocks, Flapping, Failures):
        globals()[case.__name__ + "Busybox"] = type(case.__name__ + "Busybox", (case,),
                                                    {"shell": ("busybox", "sh")})
    del case        # or its tests would run once more under this name

if __name__ == "__main__":
    unittest.main()
