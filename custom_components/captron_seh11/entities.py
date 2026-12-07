"""Home Assistant entities backed by the shared CAPTRON protocol handler."""

import json
from typing import ClassVar

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.button import ButtonEntity
from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.text import TextEntity
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity import Entity, EntityCategory

from .connector import MAX_DISPLAY_LENGTH


class CaptronEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, runtime, key, config):
        self.runtime = runtime
        self.key = key
        self.config = config
        self._attr_unique_id = config["unique_id"]
        self._attr_name = config["name"]
        self._attr_device_info = runtime.device_info(config)
        if category := config.get("entity_category"):
            self._attr_entity_category = EntityCategory(category)
        self.state_topic = config.get("state_topic")
        self.availability_topics = {item["topic"] for item in config["availability"]}

    @property
    def available(self):
        return all(self.runtime.states.get(topic) == "online" for topic in self.availability_topics)

    @property
    def value(self):
        value = self.runtime.states.get(self.state_topic)
        return value.get(self.key) if isinstance(value, dict) else value

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.runtime.listeners.add(self.changed)
        self.async_on_remove(lambda: self.runtime.listeners.discard(self.changed))

    def changed(self, updates):
        if self.state_topic in updates or not self.availability_topics.isdisjoint(updates):
            self.async_write_ha_state()

    async def send(self, value):
        path = self.config["command_topic"].removeprefix(f"{self.runtime.bridge.topic}/set/")
        await self.runtime.run(self.runtime.bridge.control, path, value)


class CaptronBinarySensor(CaptronEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    def is_on(self):
        return self.value == "online" if self.value is not None else None


class CaptronSensor(CaptronEntity, SensorEntity):
    @property
    def native_value(self):
        return self.value


class CaptronButton(CaptronEntity, ButtonEntity):
    async def async_press(self):
        try:
            await self.send("PRESS")
        except OSError as exc:
            raise HomeAssistantError(str(exc)) from exc


class CaptronEvent(CaptronEntity, EventEntity):
    _attr_device_class = EventDeviceClass.BUTTON
    _attr_event_types: ClassVar[list[str]] = ["press"]

    def changed(self, updates):
        if self.state_topic in updates:
            self._trigger_event(json.loads(updates[self.state_topic])["event_type"])
        super().changed(updates)


class CaptronSelect(CaptronEntity, SelectEntity):
    @property
    def options(self):
        return self.config["options"]

    @property
    def current_option(self):
        return self.value

    async def async_select_option(self, option):
        await self.send(option)


class CaptronText(CaptronEntity, TextEntity):
    _attr_native_min = 0
    _attr_native_max = MAX_DISPLAY_LENGTH

    @property
    def native_value(self):
        return self.value

    async def async_set_value(self, value):
        try:
            await self.send(value)
        except ValueError as exc:
            raise ServiceValidationError(str(exc)) from exc


class CaptronSwitch(CaptronEntity, SwitchEntity):
    @property
    def is_on(self):
        return self.value

    async def async_turn_on(self, **kwargs):
        await self.send("ON")

    async def async_turn_off(self, **kwargs):
        await self.send("OFF")


PLATFORMS = {
    "binary_sensor": CaptronBinarySensor,
    "button": CaptronButton,
    "event": CaptronEvent,
    "select": CaptronSelect,
    "sensor": CaptronSensor,
    "switch": CaptronSwitch,
    "text": CaptronText,
}


def setup_platform(platform):
    async def async_setup_entry(hass, entry, async_add_entities):
        runtime = entry.runtime_data
        runtime.adders[platform] = async_add_entities
        runtime.add_entities(platform)

    return async_setup_entry
