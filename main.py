"""Run the connector against a local MQTT broker."""

import argparse
import json
import logging
import os
import signal
from pathlib import Path
from queue import Empty, Queue
from threading import Event
from time import monotonic

from paho.mqtt import client as mqtt

from connector import Connector

LOG = logging.getLogger(__name__)


def run(args):
    broker = os.environ.get("MQTT_HOST")
    if not broker:
        raise ValueError("MQTT_HOST muss auf den MQTT-Broker zeigen.")
    tls = os.environ.get("MQTT_TLS", "false").lower() in {"true", "1"}
    port = int(os.environ.get("MQTT_PORT", "8883" if tls else "1883"))
    prefix = os.environ.get("HA_DISCOVERY_PREFIX", "homeassistant")
    if not prefix or any(char in prefix for char in "#+\0"):
        raise ValueError("HA_DISCOVERY_PREFIX muss ein gültiger MQTT-Topicprefix sein.")

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    if os.environ.get("MQTT_USERNAME"):
        client.username_pw_set(os.environ["MQTT_USERNAME"], os.environ.get("MQTT_PASSWORD"))
    if tls:
        client.tls_set(ca_certs=os.environ.get("MQTT_CA_CERT") or None)

    config = json.loads(args.config.read_text(encoding="utf-8"))
    bridge = Connector(client, config, args.state, prefix)
    client.will_set(f"{bridge.topic}/bridge", "offline", qos=1, retain=True)

    stop = Event()
    incoming = Queue()

    def on_connect(client, userdata, flags, reason, properties):
        if reason.is_failure:
            LOG.warning("MQTT-Verbindung abgelehnt: %s", reason)
            return
        result, _ = client.subscribe(
            [
                (f"{bridge.captron}/Pub/MAM", 0),
                (f"{bridge.captron}/Pub/Data/Smc", 0),
                (f"{bridge.topic}/set/#", 0),
                (f"{bridge.ha}/status", 0),
            ]
        )
        if result != mqtt.MQTT_ERR_SUCCESS:
            incoming.put(("error", f"MQTT-Abonnements konnten nicht angefragt werden: {result}"))

    def on_subscribe(client, userdata, mid, reasons, properties):
        if any(reason.is_failure for reason in reasons):
            incoming.put(("error", f"Broker hat ein MQTT-Abonnement abgelehnt: {reasons}"))
        else:
            incoming.put(("ready", None))

    def on_disconnect(client, userdata, flags, reason, properties):
        incoming.put(("disconnected", reason))

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_disconnect = on_disconnect
    client.on_connect_fail = lambda *_: LOG.warning("MQTT-Broker nicht erreichbar")
    client.on_message = lambda _client, _userdata, msg: incoming.put(("message", msg))

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    LOG.info("Verbinde Hub %s über Broker %s:%s", bridge.captron, broker, port)
    client.connect_async(broker, port, keepalive=30)
    client.loop_start()
    try:
        while not stop.is_set():
            try:
                event, payload = incoming.get(timeout=0.25)
            except Empty:
                bridge.tick(monotonic())
                continue
            if event == "ready":
                LOG.info("MQTT verbunden")
                bridge.ready()
            elif event == "disconnected":
                bridge.connected = False
                LOG.warning("MQTT-Verbindung beendet: %s", payload)
            elif event == "error":
                raise ValueError(payload)
            elif bridge.connected:
                bridge.receive(payload)
            bridge.tick(monotonic())
    finally:
        if client.is_connected():
            try:
                client.publish(
                    f"{bridge.topic}/bridge", "offline", qos=1, retain=True
                ).wait_for_publish(2)
            except RuntimeError as exc:
                LOG.warning("MQTT-Abmeldung konnte nicht bestätigt werden: %s", exc)
        client.disconnect()
        client.loop_stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    parser.add_argument("--state", type=Path, default=Path("data/state.json"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        run(args)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        LOG.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
