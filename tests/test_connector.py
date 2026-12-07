import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch

from custom_components.captron_seh11.connector import (
    HUB_TIMEOUT,
    Connector,
    display_fields,
)


class ConnectorTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state_path = Path(directory.name) / "state.json"
        self.config = {"device_id": "TestHub", "buttons": {"1009": "Flur"}}
        self.client = Mock()
        self.bridge = Connector(self.client, self.config, self.state_path)
        self.bridge.ready()
        self.bridge.mam({"SoftwareVersion": "V0.3.7"})
        self.client.reset_mock()

    def test_display_quantity_text_and_clear(self):
        self.assertEqual(display_fields("42"), ("42", ""))
        self.assertEqual(display_fields("GO"), ("", "GO@@"))
        self.assertEqual(display_fields(""), ("", "@@@@"))
        with self.assertRaises(ValueError):
            display_fields("a/NEW")

    def test_pending_address_survives_timeout_and_restart(self):
        self.bridge.learn()
        self.assertEqual(self.bridge.pending, "100A")
        self.bridge.tick(self.bridge.deadline)
        self.assertIsNone(self.bridge.phase)

        restarted = Connector(self.client, self.config, self.state_path)
        restarted.ready()
        restarted.mam({"SoftwareVersion": "V0.3.7"})
        self.assertEqual(restarted.pending, "100A")
        restarted.verify()
        press = {"CommandType": "SET_STATUS", "Payload": "POST_PRESSED_STATE"}
        restarted.press({**press, "Address": "1009"})
        self.assertEqual(restarted.pending, "100A")
        restarted.press({**press, "Address": "100A"})
        self.assertIsNone(restarted.pending)
        self.assertIn("100A", json.loads(self.state_path.read_text())["buttons"])

    def test_detected_hub_reconnect_restores_settings_and_polling(self):
        self.bridge.control("1009/color", "Grün")
        self.client.reset_mock()
        self.bridge.tick(monotonic() + HUB_TIMEOUT)
        self.client.publish.assert_any_call(
            f"{self.bridge.topic}/hub",
            "offline",
            qos=1,
            retain=True,
        )
        self.bridge.mam({"SoftwareVersion": "V0.3.7"})
        commands = [
            json.loads(call.args[1])
            for call in self.client.publish.call_args_list
            if call.args[0].endswith("/Set/Data/Smc")
        ]
        self.assertIn(("HUB", "1009"), [(cmd["Address"], cmd["Payload"]) for cmd in commands])
        self.assertIn("ENABLED//COLGREEN/SOLID_RING/@@@@", [cmd["Payload"] for cmd in commands])

    def test_seh11_mam_version_marks_hub_online(self):
        self.bridge.ready()
        self.client.reset_mock()
        self.bridge.receive(
            SimpleNamespace(
                topic=f"{self.bridge.captron}/Pub/MAM",
                retain=False,
                payload=json.dumps(
                    {
                        "Content": "/Pub/MAM",
                        "Model": "SEH11",
                        "Version": "V0.3.11-1-calf_seh11",
                    }
                ).encode(),
            )
        )
        self.assertEqual(self.bridge.firmware, "V0.3.11-1-calf_seh11")
        self.client.publish.assert_any_call(
            f"{self.bridge.topic}/hub",
            "online",
            qos=1,
            retain=True,
        )

    def test_discovered_buttons_are_persisted_and_individually_controllable(self):
        config = {**self.config, "modbus_host": "127.0.0.1"}
        bridge = Connector(self.client, config, self.state_path)
        bridge.ready()
        bridge.mam({"Version": "V0.3.11-1-calf_seh11"})
        self.client.reset_mock()
        with patch(
            "custom_components.captron_seh11.connector.read_buttons",
            return_value={f"{address:04X}" for address in range(0x1000, 0x1008)},
        ):
            bridge.tick(monotonic())
        self.assertIn("1007", bridge.buttons)
        self.assertFalse(bridge.buttons["1007"].configured)
        commands = [
            json.loads(call.args[1])
            for call in self.client.publish.call_args_list
            if call.args[0].endswith("/Set/Data/Smc")
        ]
        self.assertEqual(
            [cmd["Payload"] for cmd in commands if cmd["Address"] == "HUB"],
            ["1000/1001/1002/1003/1004/1005"],
        )
        self.assertFalse(any(cmd["Offset"] == "PRE_BUTTON_MODE" for cmd in commands))
        self.assertTrue(
            any(
                call.args[0] == f"homeassistant/event/{bridge.hub_id}_1007/press/config"
                for call in self.client.publish.call_args_list
            )
        )

        restarted = Connector(self.client, config, self.state_path)
        restarted.mam({"Version": "V0.3.11-1-calf_seh11"})
        self.client.reset_mock()
        restarted.control("1007/color", "Grün")
        commands = [
            json.loads(call.args[1])
            for call in self.client.publish.call_args_list
            if call.args[0].endswith("/Set/Data/Smc")
        ]
        self.assertEqual({cmd["Address"] for cmd in commands}, {"1007"})
        self.assertIn("ENABLED//COLGREEN/SOLID_RING/@@@@", [cmd["Payload"] for cmd in commands])
