"""The nftables kill switch that native/lib/render.py writes (native installs).

Only the text is checked here; loading it needs root and nftables.
"""
import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def rules():
    spec = importlib.util.spec_from_file_location(
        "render", os.path.join(ROOT, "native", "lib", "render.py"))
    render = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(render)
    text = render.killswitch({"puid": 1000, "ports": {"QBIT_WEBUI_PORT": 8090}})
    chain = text.split("chain torrent_out {", 1)[1].split("}\n}", 1)[0]
    return [line.strip() for line in chain.splitlines()
            if line.strip() and not line.strip().startswith("#")]


class TestKillSwitch(unittest.TestCase):
    def test_encrypted_packets_of_the_kernels_wireguard_pass(self):
        """They leave through eth0 and still count as the app's: without this
        rule the apps have no internet when the host has kernel WireGuard."""
        self.assertIn("meta mark 51820 meta l4proto udp counter accept", rules())

    def test_only_these_ways_out(self):
        chain = [rule for rule in rules() if "accept" in rule or "drop" in rule]
        self.assertEqual(chain[-1], "counter drop")
        self.assertEqual([rule.split(" counter ")[0] for rule in chain if rule.endswith("accept")], [
            'oifname "lo"',
            'oifname "tun0"',
            "meta mark 51820 meta l4proto udp",
            "ct direction reply ct original proto-dst @webui_ports ct original ip saddr @lan_v4",
            "ct direction reply ct original proto-dst @webui_ports ct original ip6 saddr @lan_v6",
        ])


if __name__ == "__main__":
    unittest.main()
