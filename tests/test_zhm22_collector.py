import tempfile
import unittest
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from tools import web_bridge


class Zhm22CollectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.fleet = web_bridge.Fleet.__new__(web_bridge.Fleet)
        self.fleet.store = web_bridge.FleetStore(Path(self.temp.name) / "test.db")
        self.fleet.thresholds = {"temperature": 35.0, "humidity": 85.0, "battery_voltage": 24.0}
        self.fleet.last_prune = 0

    def tearDown(self):
        self.fleet.store.db.close()
        self.temp.cleanup()

    def test_random_zhm22_profile_decodes_all_sections(self):
        device = web_bridge.Device("sim", "Sim", "simulated", "", profile="zhm22")
        sample = self.fleet.collect(device)
        profile = sample["zhm22"]
        self.assertEqual(sample["profile"], "zhm22")
        self.assertEqual(len(profile["modules"]), 8)
        self.assertEqual(len(profile["branches"]), 12)
        self.assertEqual(len(profile["settings"]), 3)

    def test_fault_bit_transitions_create_and_resolve_events(self):
        device = web_bridge.Device("sim", "Sim", "simulated", "", profile="zhm22")
        alarm = {"profile": "zhm22", "zhm22": {"alarms": {
            "dc_faults": {"name": "直流故障", "active": True,
                           "active_bits": [{"bit": 1, "name": "直流输出欠压"}]}}}}
        self.fleet.update_alarms(device, alarm)
        events = self.fleet.store.recent_events("sim")
        trigger = next(event for event in events if event["kind"] == "zhm22_dc_faults.1")
        self.assertEqual(trigger["active"], 1)
        self.fleet.update_alarms(device, {"profile": "zhm22", "zhm22": {"alarms": {}}})
        events = self.fleet.store.recent_events("sim")
        resolved = next(event for event in events if event["kind"] == "zhm22_dc_faults.1")
        self.assertEqual(resolved["active"], 0)

    def test_csv_export_flattens_module_branch_alarm_and_setting_values(self):
        device = web_bridge.Device("sim", "Sim", "simulated", "", profile="zhm22")
        sample = self.fleet.collect(device)
        self.fleet.store.profile_sample("sim", "zhm22", sample, 100.0)
        headers, rows = self.fleet.store.export_rows("telemetry", "sim", 99.0, 101.0)
        self.assertIn("module_1_output_voltage", headers)
        self.assertIn("branch_12_energy", headers)
        self.assertIn("dc_bus_voltage", headers)
        self.assertIn("setting_mode", headers)
        self.assertEqual(rows[0][2], "zhm22")

    def test_acknowledge_only_marks_active_events(self):
        self.fleet.store.event("sim", "warning", "old", "Old event", "resolved", False)
        self.fleet.store.event("sim", "critical", "active", "Active event", "fault", True)
        self.assertEqual(self.fleet.store.acknowledge("sim"), 1)
        events = {event["kind"]: event for event in self.fleet.store.recent_events("sim")}
        self.assertEqual(events["old"]["acknowledged"], 0)
        self.assertEqual(events["active"]["acknowledged"], 1)

    def test_zhm22_real_collector_reads_exact_five_fc03_blocks(self):
        device = web_bridge.Device("board", "Board", "real", "192.168.50.10", 8081, 1, profile="zhm22")
        values = {0x1100: [8] + [5500, 100, 2200, 2200, 300, 310, 320] * 8,
                  0x1200: [4] * 8, 0x1400: [0] * 14, 0x2200: [0] * 59, 0x5000: [5600, 0, 0]}
        with patch.object(web_bridge, "read_words", side_effect=lambda dev, fc, start, count: values[start]) as read:
            sample = self.fleet.collect(device)
        self.assertEqual([call.args[2:] for call in read.call_args_list], list(web_bridge.POLL_BLOCKS))
        self.assertEqual(sample["zhm22"]["modules"][0]["fields"][0]["value"], 550.0)

    def test_fc06_only_accepts_three_defined_settings_and_reads_back(self):
        device = web_bridge.Device("board", "Board", "real", "192.168.50.10", 8081, 1, profile="zhm22")
        setting = {0x5000: 5700}
        blocks = {0x1100: [8] + [5500, 100, 2200, 2200, 300, 310, 320] * 8,
                  0x1200: [4] * 8, 0x1400: [0] * 14, 0x2200: [0] * 59, 0x5000: [5700, 0, 0]}

        def fake_read(dev, fc, start, count):
            if start == 0x5000:
                return [setting[0x5000]] if count == 1 else [setting[0x5000], 0, 0]
            return blocks[start]

        with patch.object(web_bridge, "transact", side_effect=lambda dev, pdu, timeout=1.0: pdu), patch.object(web_bridge, "read_words", side_effect=fake_read):
            result = self.fleet.write(device, 0x5000, [5700], False)
        self.assertTrue(result["confirmed"])
        self.assertTrue(result["telemetry_refreshed"])
        with self.assertRaisesRegex(ValueError, "仅允许 FC06"):
            self.fleet.write(device, 0x2201, [5500], False)
        with self.assertRaisesRegex(ValueError, "FC06 单寄存器"):
            self.fleet.write(device, 0x5000, [5600, 5700], True)


if __name__ == "__main__":
    unittest.main()
