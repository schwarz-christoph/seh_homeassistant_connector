"""Set up a CAPTRON hub on Home Assistant's MQTT broker."""

import re
from ipaddress import ip_address

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components import mqtt
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig

from .connector import valid_address

DOMAIN = "captron_seh11"


def parse_buttons(text):
    buttons = {}
    for line in text.splitlines():
        fields = line.split(maxsplit=1)
        if not fields:
            continue
        address = fields[0].upper()
        if not valid_address(address) or address in buttons:
            raise ValueError("invalid_address")
        buttons[address] = fields[1] if len(fields) == 2 else f"SMC {address}"
    return buttons


def discovery_host(user_input):
    value = user_input.get("modbus_host", "").strip()
    return str(ip_address(value)) if value else ""


class CaptronConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        if not mqtt.mqtt_config_entry_enabled(self.hass):
            return self.async_abort(reason="mqtt_required")
        mqtt_entry = self.hass.config_entries.async_entries(mqtt.DOMAIN)[0]
        if not mqtt_entry.options.get("discovery", True):
            return self.async_abort(reason="discovery_required")

        errors = {}
        if user_input is not None:
            data = {
                "device_id": user_input["device_id"].strip(),
                "product": user_input["product"].strip(),
            }
            for field, value in data.items():
                if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
                    errors[field] = "invalid_topic"
            try:
                data["buttons"] = parse_buttons(user_input.get("buttons", ""))
            except ValueError as exc:
                errors["buttons"] = str(exc)
            try:
                data["modbus_host"] = discovery_host(user_input)
            except ValueError:
                errors["modbus_host"] = "invalid_ip"
            if not errors:
                await self.async_set_unique_id(f"{data['product']}/{data['device_id']}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"CAPTRON {data['product']} {data['device_id']}",
                    data=data,
                )

        fields = vol.Schema(
            {
                vol.Required("device_id"): str,
                vol.Required("product", default="SEH11"): str,
                vol.Optional("modbus_host"): str,
                vol.Optional("buttons"): TextSelector(TextSelectorConfig(multiline=True)),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(fields, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is not None:
            try:
                host = discovery_host(user_input)
            except ValueError:
                errors["modbus_host"] = "invalid_ip"
            else:
                return self.async_update_reload_and_abort(entry, data_updates={"modbus_host": host})
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Optional("modbus_host"): str}),
                entry.data if user_input is None else user_input,
            ),
            errors=errors,
        )
