"""Connect the CAPTRON protocol handler to Home Assistant and its MQTT client."""

import asyncio
import json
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
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import entity_sources
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .connector import Connector
from .entities import PLATFORMS

LOG = logging.getLogger(__name__)
DOMAIN = "captron_seh11"


def state_path(hass, entry):
    return Path(hass.config.path(".storage", f"captron_seh11.{entry.entry_id}"))


class Outbox(list):
    """Buffer writes while the protocol handler runs on the executor."""

    def publish(self, topic, payload=None, qos=0, retain=False):
        self.append((topic, payload, qos, retain))


class Runtime:
    def __init__(self, hass, entry, bridge, outbox):
        self.hass = hass
        self.entry = entry
        self.bridge = bridge
        self.outbox = outbox
        self.lock = asyncio.Lock()
        self.closed = False
        self.states = {}
        self.configs = {}
        self.devices = {}
        self.adders = {}
        self.added = set()
        self.listeners = set()

    @classmethod
    async def start(cls, hass, entry):
        if not await mqtt.async_wait_for_mqtt_client(hass):
            raise ConfigEntryNotReady("Home Assistant MQTT is not ready")
        mqtt_entry = hass.config_entries.async_entries(mqtt.DOMAIN)[0]
        prefix = mqtt_entry.options.get(mqtt.CONF_DISCOVERY_PREFIX, "homeassistant")
        outbox = Outbox()
        try:
            bridge = await hass.async_add_executor_job(
                Connector,
                outbox,
                dict(entry.data),
                state_path(hass, entry),
                prefix,
                dt_util.now,
            )
        except (OSError, ValueError, KeyError) as exc:
            raise ConfigEntryError(str(exc)) from exc

        runtime = cls(hass, entry, bridge, outbox)
        bridge.discover()
        for topic, payload, _, _ in outbox:
            if topic.endswith("/config"):
                runtime.configs[topic] = json.loads(payload)
        await runtime.migrate_mqtt(mqtt_entry)
        await runtime.flush()
        return runtime

    async def migrate_mqtt(self, mqtt_entry):
        registry = er.async_get(self.hass)
        legacy = {}
        for topic, config in self.configs.items():
            platform = self.entity_key(topic)[0]
            entity_id = registry.async_get_entity_id(platform, mqtt.DOMAIN, config["unique_id"])
            if entity_id is not None:
                entity = registry.async_get(entity_id)
                if entity.config_entry_id == mqtt_entry.entry_id:
                    legacy[topic] = entity_id
        if not legacy:
            return

        if not mqtt.is_connected(self.hass):
            raise ConfigEntryNotReady("Connect MQTT to migrate the existing CAPTRON devices")
        try:
            for topic in legacy:
                await mqtt.async_publish(self.hass, topic, '{"migrate_discovery":true}', 1, True)
            for topic in legacy:
                await mqtt.async_publish(self.hass, topic, "", 1, True)
            async with asyncio.timeout(12):
                while any(entity_id in entity_sources(self.hass) for entity_id in legacy.values()):
                    await asyncio.sleep(0.05)
        except (TimeoutError, HomeAssistantError) as exc:
            raise ConfigEntryNotReady("Waiting for the old MQTT entities to unload") from exc

        devices = dr.async_get(self.hass)
        # Home Assistant drops entities of the old owner when their device moves.
        for entity_id in legacy.values():
            registry.async_update_entity_platform(
                entity_id, DOMAIN, new_config_entry_id=self.entry.entry_id
            )
        identifiers = {self.configs[topic]["device"]["identifiers"][0] for topic in legacy}
        for identifier in identifiers:
            if device := devices.async_get_device_by_identifier(
                (mqtt.DOMAIN, identifier), mqtt_entry.entry_id
            ):
                devices.async_update_device(
                    device.id,
                    new_config_entry_id=self.entry.entry_id,
                    new_identifiers={(DOMAIN, identifier)},
                )

    async def connect(self):
        for topic in self.bridge.input_topics:
            self.entry.async_on_unload(
                await mqtt.async_subscribe(self.hass, topic, self.receive, encoding=None)
            )
        self.entry.async_on_unload(
            mqtt.async_subscribe_connection_status(self.hass, self.connection_changed)
        )
        self.entry.async_on_unload(
            async_track_time_interval(self.hass, self.tick, timedelta(milliseconds=500))
        )
        await self.connection_changed(mqtt.is_connected(self.hass))

    async def run(self, action, *args):
        async with self.lock:
            if self.closed or not self.bridge.connected:
                return
            await self.hass.async_add_executor_job(action, *args)
            await self.flush()

    def entity_key(self, topic):
        platform, _, key, _ = topic.removeprefix(f"{self.bridge.ha}/").split("/")
        return platform, key

    def device_info(self, config):
        device = config["device"]
        identifier = device["identifiers"][0]
        return dr.DeviceInfo(
            identifiers={(DOMAIN, identifier)},
            name=device["name"],
            manufacturer=device["manufacturer"],
            model=device["model"],
            **(
                {"via_device_id": self.devices[device["via_device"]]}
                if "via_device" in device
                else {}
            ),
            **({"sw_version": device["sw_version"]} if "sw_version" in device else {}),
        )

    def add_entities(self, platform):
        entities = []
        for topic, config in self.configs.items():
            kind, key = self.entity_key(topic)
            if kind == platform and topic not in self.added:
                entities.append(PLATFORMS[platform](self, key, config))
                self.added.add(topic)
        if entities:
            self.adders[platform](entities)

    async def flush(self):
        updated = {}
        platforms = set()
        try:
            for topic, payload, qos, retain in self.outbox:
                if topic.startswith(f"{self.bridge.ha}/") and topic.endswith("/config"):
                    config = json.loads(payload)
                    self.configs[topic] = config
                    identifier = config["device"]["identifiers"][0]
                    self.devices[identifier] = (
                        dr.async_get(self.hass)
                        .async_get_or_create_from_info(
                            config_entry_id=self.entry.entry_id,
                            device_info=self.device_info(config),
                        )
                        .id
                    )
                    platforms.add(self.entity_key(topic)[0])
                elif topic.startswith(f"{self.bridge.topic}/"):
                    value = json.loads(payload) if topic.endswith("/state") else payload
                    self.states[topic] = updated[topic] = value
                else:
                    try:
                        await mqtt.async_publish(self.hass, topic, payload, qos, retain)
                    except HomeAssistantError as exc:
                        LOG.warning("CAPTRON MQTT publish failed: %s", exc)
        finally:
            self.outbox.clear()
        for platform in platforms.intersection(self.adders):
            self.add_entities(platform)
        for listener in tuple(self.listeners):
            listener(updated)

    async def receive(self, message):
        await self.run(self.bridge.receive, message)

    async def tick(self, _now):
        if not self.lock.locked():
            await self.run(self.bridge.tick, monotonic())

    async def connection_changed(self, connected):
        async with self.lock:
            if self.closed:
                return
            self.bridge.connected = connected
            if connected:
                self.bridge.ready()
            else:
                self.bridge.state("bridge", "offline")
            await self.flush()

    async def stop(self):
        async with self.lock:
            self.closed = True
