"""Exercise the connector process with an isolated Mosquitto and a simulated SEH11."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from uuid import uuid4

from paho.mqtt import client as mqtt


@unittest.skipUnless(os.environ.get("MQTT_TEST_PORT"), "Kein lokaler MQTT-Testbroker angegeben")
class MQTTTests(unittest.TestCase):
    def test_press_controls_and_learning(self):
        token = f"Test{uuid4().hex[:8]}"
        hub = f"captron.com/SEH11/nd/{token}"
        bridge = f"captron_ha/SEH11/{token}"
        discovery = f"captron_{token}"
        command = f"{hub}/Set/Data/Smc"
        messages = Queue()
        subscribed = Event()
        port = int(os.environ["MQTT_TEST_PORT"])

        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        client.on_connect = lambda c, *_: c.subscribe(
            [
                (f"{hub}/#", 0),
                (f"{bridge}/#", 0),
                (f"{discovery}/#", 0),
            ]
        )
        client.on_subscribe = lambda *_: subscribed.set()

        def on_message(client, userdata, message):
            if message.topic == f"{hub}/Get/MAM":
                client.publish(f"{hub}/Pub/MAM", '{"SoftwareVersion":"V0.3.7"}')
            messages.put(message)

        client.on_message = on_message
        client.connect("127.0.0.1", port)
        client.loop_start()
        self.addCleanup(client.loop_stop)
        self.addCleanup(client.disconnect)
        self.assertTrue(subscribed.wait(4))

        def expect(topic, match=lambda _: True):
            deadline = monotonic() + 6
            while monotonic() < deadline:
                try:
                    message = messages.get(timeout=max(0, deadline - monotonic()))
                except Empty:
                    break
                if message.topic == topic and match(message.payload.decode()):
                    return message.payload.decode()
            self.fail(f"Erwartete Nachricht auf {topic} fehlt.")

        def touch(address):
            client.publish(
                f"{hub}/Pub/Data/Smc",
                json.dumps(
                    {
                        "Address": address,
                        "CommandType": "SET_STATUS",
                        "Payload": "POST_PRESSED_STATE",
                    }
                ),
            )

        with TemporaryDirectory() as directory:
            directory = Path(directory)
            config = directory / "config.json"
            config.write_text(json.dumps({"device_id": token, "buttons": {"1000": "Flur"}}))
            state = directory / "state.json"
            with subprocess.Popen(
                [sys.executable, "main.py", "--config", str(config), "--state", str(state)],
                env={
                    **os.environ,
                    "MQTT_HOST": "127.0.0.1",
                    "MQTT_PORT": str(port),
                    "HA_DISCOVERY_PREFIX": discovery,
                    "MQTT_USERNAME": "",
                    "MQTT_TLS": "false",
                },
            ) as process:
                try:
                    first_event_config = (
                        f"{discovery}/event/captron_SEH11_{token}_1000/press/config"
                    )
                    event_config = json.loads(expect(first_event_config))
                    self.assertEqual(event_config["state_topic"], f"{bridge}/1000/press")
                    expect(command, lambda data: json.loads(data)["Address"] == "HUB")
                    expect(f"{bridge}/hub", lambda value: value == "online")
                    for _ in range(2):
                        touch("1000")
                        expect(
                            command, lambda data: json.loads(data)["Payload"] == "PRE_PRESSED_STATE"
                        )
                        expect(f"{bridge}/1000/state", lambda data: not json.loads(data)["enabled"])
                        expect(
                            f"{bridge}/1000/press",
                            lambda data: json.loads(data)["event_type"] == "press",
                        )
                        client.publish(f"{bridge}/set/1000/enabled", "ON")
                        expect(f"{bridge}/1000/state", lambda data: json.loads(data)["enabled"])

                    client.publish(f"{bridge}/set/1000/color", "Grün")
                    expect(command, lambda data: "COLGREEN" in json.loads(data)["Payload"])
                    expect(f"{bridge}/1000/state", lambda data: json.loads(data)["color"] == "Grün")

                    client.publish(f"{bridge}/set/learn", "PRESS")
                    assignment = json.loads(
                        expect(
                            command,
                            lambda data: json.loads(data)["Offset"] == "ADDRESS_TO_BE_ASSIGNED",
                        )
                    )
                    self.assertEqual(
                        (assignment["Address"], assignment["Payload"]), ("ALL_SENSORS", "1001")
                    )
                    touch("1001")
                    expect(f"{bridge}/learning", lambda value: "berühren" in value)
                    self.assertEqual(json.loads(state.read_text())["pending"], "1001")

                    client.publish(f"{bridge}/set/verify", "PRESS")
                    expect(command, lambda data: json.loads(data)["Payload"] == "1000/1001")
                    touch("1001")
                    expect(f"{discovery}/event/captron_SEH11_{token}_1001/press/config")
                    self.assertIsNone(json.loads(state.read_text())["pending"])

                    touch("1001")
                    expect(f"{bridge}/1001/press")
                finally:
                    process.terminate()
                    process.wait(timeout=4)
            self.assertEqual(process.returncode, 0)
            expect(f"{bridge}/bridge", lambda value: value == "offline")
