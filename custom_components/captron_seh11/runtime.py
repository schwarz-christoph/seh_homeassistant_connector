"""Connect the shared protocol handler to Home Assistant's MQTT client."""

import asyncio
import logging
from datetime import timedelta
from pathlib import Path
from time import monotonic

from homeassistant.components import mqtt
from homeassistant.exceptions import (
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers.event import async_track_time_interval

from .connector import Connector

LOG = logging.getLogger(__name__)


def state_path(hass, entry):
    return Path(hass.config.path(".storage", f"captron_seh11.{entry.entry_id}"))


class Outbox(list):
    """Buffer writes while the protocol handler runs on the executor."""

    def publish(self, topic, payload=None, qos=0, retain=False):
        self.append((topic, payload, qos, retain))


class Runtime:
    def __init__(self, hass, bridge, outbox):
        self.hass = hass
        self.bridge = bridge
        self.outbox = outbox
        self.lock = asyncio.Lock()
        self.closed = False

    @classmethod
    async def start(cls, hass, entry):
        if not await mqtt.async_wait_for_mqtt_client(hass):
            raise ConfigEntryNotReady("Home Assistant MQTT is not ready")
        mqtt_entry = hass.config_entries.async_entries(mqtt.DOMAIN)[0]
        if not mqtt_entry.options.get("discovery", True):
            raise ConfigEntryError("Enable discovery in Home Assistant MQTT")
        prefix = mqtt_entry.options.get(mqtt.CONF_DISCOVERY_PREFIX, "homeassistant")
        outbox = Outbox()
        try:
            bridge = await hass.async_add_executor_job(
                Connector,
                outbox,
                dict(entry.data),
                state_path(hass, entry),
                prefix,
            )
        except (OSError, ValueError, KeyError) as exc:
            raise ConfigEntryError(str(exc)) from exc

        runtime = cls(hass, bridge, outbox)
        for topic in bridge.input_topics:
            entry.async_on_unload(
                await mqtt.async_subscribe(hass, topic, runtime.receive, encoding=None)
            )
        entry.async_on_unload(
            mqtt.async_subscribe_connection_status(hass, runtime.connection_changed)
        )
        entry.async_on_unload(async_track_time_interval(hass, runtime.tick, timedelta(seconds=1)))
        await runtime.connection_changed(mqtt.is_connected(hass))
        return runtime

    async def run(self, action, *args):
        async with self.lock:
            if self.closed or not self.bridge.connected:
                return
            await self.hass.async_add_executor_job(action, *args)
            await self.flush()

    async def flush(self):
        try:
            for topic, payload, qos, retain in self.outbox:
                await mqtt.async_publish(self.hass, topic, payload, qos, retain)
        except HomeAssistantError as exc:
            LOG.warning("CAPTRON MQTT publish failed: %s", exc)
        finally:
            self.outbox.clear()

    async def receive(self, message):
        await self.run(self.bridge.receive, message)

    async def tick(self, _now):
        await self.run(self.bridge.tick, monotonic())

    async def connection_changed(self, connected):
        async with self.lock:
            if self.closed:
                return
            self.bridge.connected = connected
            if connected:
                self.bridge.ready()
                await self.flush()

    async def stop(self):
        async with self.lock:
            self.closed = True
            if self.bridge.connected:
                self.bridge.state("bridge", "offline")
                await self.flush()


async def remove_entry(hass, entry):
    path = state_path(hass, entry)
    if await mqtt.async_wait_for_mqtt_client(hass) and mqtt.is_connected(hass):
        mqtt_entry = hass.config_entries.async_entries(mqtt.DOMAIN)[0]
        prefix = mqtt_entry.options.get(mqtt.CONF_DISCOVERY_PREFIX, "homeassistant")
        outbox = Outbox()
        try:
            bridge = await hass.async_add_executor_job(
                Connector,
                outbox,
                dict(entry.data),
                path,
                prefix,
            )
            bridge.discover()
            for topic, _, _, _ in outbox:
                if topic.endswith("/config"):
                    await mqtt.async_publish(hass, topic, "", qos=1, retain=True)
        except (HomeAssistantError, OSError, ValueError, KeyError) as exc:
            LOG.warning("CAPTRON MQTT cleanup failed: %s", exc)
    await hass.async_add_executor_job(lambda: path.unlink(missing_ok=True))
