import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch

from custom_components.captron_seh11.connector import (
    HUB_TIMEOUT,
    MAX_DISPLAY_LENGTH,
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

    def commands(self):
        return [
            json.loads(call.args[1])
            for call in self.client.publish.call_args_list
            if call.args[0].endswith("/Set/Data/Smc")
        ]

    def test_display_quantity_text_and_clear(self):
        self.assertEqual(display_fields("42"), ("42", ""))
        self.assertEqual(display_fields("GO"), ("", "GO@@"))
        self.assertEqual(display_fields(""), ("", "@@@@"))
        with self.assertRaises(ValueError):
            display_fields("a/NEW")

    def test_long_display_scrolls_in_fixed_width_and_wraps(self):
        now = monotonic()
        with patch(
            "custom_components.captron_seh11.connector.monotonic", return_value=now
        ) as clock:
            self.bridge.control("1009/display", "01234")
            self.assertEqual(self.commands()[0]["Payload"], "ENABLED//COLOFF/SOLID_RING/0123")
            self.client.reset_mock()
            self.bridge.tick(now + 0.5)
            self.assertFalse(self.commands())

            frames = ("1234", "234@", "34@@", "4@@@", "@@@0", "@@01", "@012", "0123")
            for step, frame in enumerate(frames, start=1):
                self.client.reset_mock()
                clock.return_value = now + step
                self.bridge.tick(clock.return_value)
                self.assertEqual(
                    self.commands()[0]["Payload"], f"ENABLED//COLOFF/SOLID_RING/{frame}"
                )

        restarted = Connector(self.client, self.config, self.state_path)
        self.assertEqual(restarted.buttons["1009"].display, "01234")

    def test_scrolling_respects_clock_power_and_reset(self):
        self.bridge.control("1009/display", "HALLO TEST")
        for field in ("show_time", "enabled"):
            paused = "ON" if field == "show_time" else "OFF"
            self.bridge.control(f"1009/{field}", paused)
            self.client.reset_mock()
            self.bridge.refresh_scroll()
            self.assertFalse(self.commands())

            resumed = "OFF" if field == "show_time" else "ON"
            self.bridge.control(f"1009/{field}", resumed)
            self.assertEqual(self.commands()[0]["Payload"], "ENABLED//COLOFF/SOLID_RING/HALL")

        self.bridge.control("1009/reset", "PRESS")
        self.client.reset_mock()
        self.bridge.refresh_scroll()
        self.assertFalse(self.commands())
        self.assertEqual(self.bridge.buttons["1009"].display, "")

    def test_invalid_long_text_does_not_change_display(self):
        for value in ("HALLO/TEST", "1" * (MAX_DISPLAY_LENGTH + 1)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.bridge.control("1009/display", value)
        self.client.publish.assert_not_called()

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

    def test_rotation_persists_without_changing_ring_or_display(self):
        self.bridge.control("1009/display", "123")
        self.bridge.control("1009/effect", "Umlaufender Ring")
        self.client.reset_mock()
        self.bridge.control("1009/rotation", "180° (Kopfstehend)")
        commands = [
            json.loads(call.args[1])
            for call in self.client.publish.call_args_list
            if call.args[0].endswith("/Set/Data/Smc")
        ]
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0]["Address"], "1009")
        self.assertEqual(commands[0]["Offset"], "BUTTON_ROTATE")
        self.assertEqual(commands[0]["Payload"], "BUTTON_ROTATION_UPSIDEDOWN")

        restarted = Connector(self.client, self.config, self.state_path)
        self.assertEqual(restarted.buttons["1009"].rotation, "180° (Kopfstehend)")
        self.assertEqual(restarted.buttons["1009"].effect, "Umlaufender Ring")
        self.assertEqual(restarted.buttons["1009"].display, "123")

    def test_press_emits_event_and_waits_for_manual_reset_when_configured(self):
        self.bridge.control("1009/reset_after_press", "OFF")
        self.client.reset_mock()
        press = {"Address": "1009", "CommandType": "SET_STATUS", "Payload": "POST_PRESSED_STATE"}
        event = f"{self.bridge.topic}/1009/press"
        state = f"{self.bridge.topic}/1009/state"
        self.bridge.press(press)
        self.assertFalse(self.commands())
        self.client.publish.assert_any_call(event, '{"event_type":"press"}')
        self.assertIn(
            "Wartet auf Reset",
            [
                json.loads(call.args[1])["press_status"]
                for call in self.client.publish.call_args_list
                if call.args[0] == state
            ],
        )

        self.client.reset_mock()
        self.bridge.press(press)
        self.client.publish.assert_not_called()

        self.bridge.clock = Mock(return_value=datetime(2026, 12, 7, 7, 4))
        self.bridge.control("1009/show_time", "ON")
        self.assertNotIn("PRE_PRESSED_STATE", [cmd["Payload"] for cmd in self.commands()])

        with (
            patch.object(self.bridge, "command", return_value=False),
            self.assertRaisesRegex(OSError, "Zurücksetzen nicht bestätigt"),
        ):
            self.bridge.control("1009/reset", "PRESS")
        self.client.reset_mock()
        self.bridge.press(press)
        self.client.publish.assert_not_called()

        self.bridge.control("1009/reset", "PRESS")
        self.assertEqual(self.commands()[-1]["Payload"], "PRE_PRESSED_STATE")
        self.assertEqual(
            json.loads(self.client.publish.call_args.args[1])["press_status"], "Bereit"
        )
        self.client.reset_mock()
        self.bridge.press(press)
        self.client.publish.assert_any_call(event, '{"event_type":"press"}')
        restarted = Connector(self.client, self.config, self.state_path)
        self.assertFalse(restarted.buttons["1009"].reset_after_press)

    def test_clock_updates_once_per_minute_and_restores_manual_display(self):
        self.bridge.control("1009/display", "123")
        self.bridge.control("1009/color", "Blau")
        self.bridge.clock = clock = Mock(return_value=datetime(2026, 12, 7, 7, 4))
        self.client.reset_mock()
        self.bridge.control("1009/show_time", "ON")
        self.assertIn(
            "ENABLED//COLBLUE/SOLID_RING/0704", [cmd["Payload"] for cmd in self.commands()]
        )
        self.assertEqual(self.bridge.buttons["1009"].display, "123")

        self.client.reset_mock()
        now = monotonic()
        self.bridge.tick(now)
        self.assertFalse(self.commands())

        clock.return_value = datetime(2026, 12, 7, 7, 5)
        self.bridge.tick(now + 6)
        self.assertIn(
            "ENABLED//COLBLUE/SOLID_RING/0705", [cmd["Payload"] for cmd in self.commands()]
        )
        restarted = Connector(self.client, self.config, self.state_path)
        self.assertTrue(restarted.buttons["1009"].show_time)

        self.client.reset_mock()
        self.bridge.control("1009/show_time", "OFF")
        self.assertIn(
            "ENABLED/123/COLBLUE/SOLID_RING/", [cmd["Payload"] for cmd in self.commands()]
        )

    def test_manual_and_automatic_reset_clear_display_and_ring(self):
        press = {"Address": "1009", "CommandType": "SET_STATUS", "Payload": "POST_PRESSED_STATE"}
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                self.bridge.control("1009/reset_after_press", "ON" if automatic else "OFF")
                self.bridge.control("1009/display", "123")
                self.bridge.control("1009/color", "Blau")
                self.bridge.control("1009/show_time", "ON")
                self.client.reset_mock()

                self.bridge.press(press)
                if not automatic:
                    self.assertFalse(self.commands())
                    self.bridge.control("1009/reset", "PRESS")

                mode = "DISABLED" if automatic else "ENABLED"
                self.assertEqual(
                    [(cmd["Offset"], cmd["Payload"]) for cmd in self.commands()],
                    [
                        ("PRE_BUTTON_MODE", f"{mode}//COLOFF/SOLID_RING/@@@@"),
                        ("POST_BUTTON_MODE", f"{mode}//COLOFF/SOLID_RING/@@@@"),
                        ("SPECIAL_COMMANDS", "PRE_PRESSED_STATE"),
                    ],
                )
                button = self.bridge.buttons["1009"]
                self.assertEqual(
                    (button.display, button.color, button.show_time), ("", "Aus", False)
                )
                self.assertEqual(button.enabled, not automatic)
                self.assertNotIn("1009", self.bridge.awaiting_reset)
                self.client.publish.assert_any_call(
                    f"{self.bridge.topic}/1009/press", '{"event_type":"press"}'
                )

        restarted = Connector(self.client, self.config, self.state_path)
        button = restarted.buttons["1009"]
        self.assertEqual((button.display, button.color, button.show_time), ("", "Aus", False))
        self.assertFalse(button.enabled)
        self.client.reset_mock()
        restarted.press(press)
        self.client.publish.assert_not_called()

    def test_inactive_button_stays_dark_and_suppresses_press_events(self):
        self.bridge.control("1009/display", "123")
        self.bridge.control("1009/color", "Blau")
        self.bridge.control("1009/effect", "Blinken")
        self.client.reset_mock()
        self.bridge.control("1009/enabled", "OFF")
        dark = "DISABLED//COLOFF/SOLID_RING/@@@@"
        self.assertEqual(
            [(cmd["Offset"], cmd["Payload"]) for cmd in self.commands()],
            [
                ("PRE_BUTTON_MODE", dark),
                ("POST_BUTTON_MODE", dark),
                ("SPECIAL_COMMANDS", "PRE_PRESSED_STATE"),
            ],
        )

        self.client.reset_mock()
        self.bridge.press(
            {"Address": "1009", "CommandType": "SET_STATUS", "Payload": "POST_PRESSED_STATE"}
        )
        self.client.publish.assert_not_called()
        self.bridge.control("1009/identify", "PRESS")
        self.bridge.control("1009/show_time", "ON")
        self.bridge.refresh_clocks()
        self.assertFalse(self.commands())
        self.assertEqual(self.bridge.buttons["1009"].display, "123")

        self.client.reset_mock()
        clock = Mock(return_value=datetime(2026, 12, 7, 7, 4))
        restarted = Connector(self.client, self.config, self.state_path, clock=clock)
        self.assertFalse(restarted.buttons["1009"].enabled)
        restarted.mam({"SoftwareVersion": "V0.3.7"})
        self.assertIn(dark, [cmd["Payload"] for cmd in self.commands()])

        self.client.reset_mock()
        restarted.control("1009/enabled", "ON")
        self.assertIn(
            "ENABLED//COLBLUE/FLASH_RING/0704", [cmd["Payload"] for cmd in self.commands()]
        )
        restarted.control("1009/show_time", "OFF")
        self.assertIn(
            "ENABLED/123/COLBLUE/FLASH_RING/", [cmd["Payload"] for cmd in self.commands()]
        )

    def test_failed_power_change_restores_previous_output(self):
        self.bridge.control("1009/display", "123")
        with patch.object(
            self.bridge, "command", side_effect=[True, False, True, True, True]
        ) as command:
            self.bridge.control("1009/enabled", "OFF")
        self.assertTrue(self.bridge.buttons["1009"].enabled)
        self.assertEqual(
            command.call_args_list[-3].args[2:],
            ("PRE_BUTTON_MODE", "ENABLED/123/COLOFF/SOLID_RING/"),
        )

    def test_learning_restores_inactive_display_before_broadcasting_pre_state(self):
        self.bridge.control("1009/enabled", "OFF")
        self.client.reset_mock()
        self.bridge.learn()
        commands = [(cmd["Address"], cmd["Offset"], cmd["Payload"]) for cmd in self.commands()]
        dark = ("1009", "PRE_BUTTON_MODE", "DISABLED//COLOFF/SOLID_RING/@@@@")
        pre = ("ALL_SENSORS", "SPECIAL_COMMANDS", "PRE_PRESSED_STATE")
        self.assertLess(commands.index(dark), commands.index(pre))

    @patch("custom_components.captron_seh11.connector.write_command")
    def test_discovered_buttons_are_persisted_and_individually_controllable(self, write):
        config = {**self.config, "modbus_host": "127.0.0.1"}
        bridge = Connector(self.client, config, self.state_path)
        bridge.ready()
        bridge.mam({"Version": "V0.3.11-1-calf_seh11"})
        self.client.reset_mock()
        write.reset_mock()
        with patch(
            "custom_components.captron_seh11.connector.read_buttons",
            return_value={f"{address:04X}" for address in range(0x1000, 0x1008)},
        ):
            bridge.tick(monotonic())
        self.assertIn("1007", bridge.buttons)
        self.assertFalse(bridge.buttons["1007"].configured)
        commands = [call.args[2:] for call in write.call_args_list]
        self.assertEqual(
            [payload for address, _, _, payload in commands if address == "HUB"],
            ["1000/1001/1002/1003/1004/1005/1006/1007/1009"],
        )
        self.assertFalse(any(offset == "PRE_BUTTON_MODE" for _, _, offset, _ in commands))
        self.assertTrue(
            any(
                call.args[0] == f"homeassistant/event/{bridge.hub_id}_1007/press/config"
                for call in self.client.publish.call_args_list
            )
        )

        restarted = Connector(self.client, config, self.state_path)
        restarted.mam({"Version": "V0.3.11-1-calf_seh11"})
        write.reset_mock()
        restarted.control("1007/display", "123")
        commands = [call.args[2:] for call in write.call_args_list]
        self.assertEqual(
            commands,
            [
                ("1007", "SET_PARAMETER", "PRE_BUTTON_MODE", "ENABLED/123/COLOFF/SOLID_RING/"),
                ("1007", "SET_PARAMETER", "POST_BUTTON_MODE", "ENABLED/123/COLOFF/SOLID_RING/"),
                ("1007", "SET_STATUS", "SPECIAL_COMMANDS", "PRE_PRESSED_STATE"),
            ],
        )
        write.side_effect = OSError("not connected")
        with self.assertLogs("custom_components.captron_seh11.connector", level="WARNING"):
            restarted.control("1007/display", "42")
        self.assertEqual(restarted.buttons["1007"].display, "123")
