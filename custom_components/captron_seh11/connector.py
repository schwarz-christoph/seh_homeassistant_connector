"""Translate between the CAPTRON smartLED SDK and Home Assistant MQTT."""

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from ipaddress import ip_address
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic

from .effects import RING_EFFECTS, ROTATIONS
from .modbus import STATUS_SLOTS, read_buttons, write_command

LOG = logging.getLogger(__name__)
MAX_POLLING = 6
PROBE_INTERVAL = 15
DISCOVERY_INTERVAL = 60
HUB_TIMEOUT = 45
LEARN_TIMEOUT = 90
DISPLAY_WIDTH = 4
MAX_DISPLAY_LENGTH = 64
SCROLL_INTERVAL = 1
SCROLL_GAP = DISPLAY_WIDTH - 1

COLORS = {
    "Aus": "COLOFF",
    "Rot": "COLRED",
    "Grün": "COLGREEN",
    "Blau": "COLBLUE",
    "Gelb": "COLYELLOW",
    "Magenta": "COLMAGENTA",
    "Cyan": "COLCYAN",
    "Weiß": "COLWHITE",
}
EFFECTS = {label: token for label, (token, _) in RING_EFFECTS.items()}
DISPLAY_CHARS = frozenset("0123456789ABCEFGHIJLOPSTUY_bcdhilnoru")


def valid_address(address):
    return (
        isinstance(address, str)
        and bool(re.fullmatch(r"[0-9A-F]{4}", address))
        and address not in {"0000", "FFFE", "FFFF"}
    )


def display_fields(value):
    """Return the quantity and the encoded 7-segment text, respectively."""
    if len(value) > DISPLAY_WIDTH:
        raise ValueError("Das Display unterstützt maximal vier Zeichen.")
    if re.fullmatch(r"[1-9][0-9]{0,3}", value):
        return value, ""
    return "", encode_display(value).ljust(DISPLAY_WIDTH, "@")


def encode_display(value):
    if len(value) > MAX_DISPLAY_LENGTH:
        raise ValueError(f"Der Displaytext darf maximal {MAX_DISPLAY_LENGTH} Zeichen lang sein.")
    text = ""
    for char in value:
        if char in " @":
            text += "@"
        elif char in "-=":
            text += "="
        elif char in DISPLAY_CHARS:
            text += char
        elif len(char.swapcase()) == 1 and char.isascii() and char.swapcase() in DISPLAY_CHARS:
            text += char.swapcase()
        else:
            raise ValueError(f"Das Display kann {char!r} nicht darstellen.")
    return text


@dataclass(frozen=True)
class Button:
    name: str
    color: str = "Aus"
    effect: str = "Dauerlicht"
    display: str = ""
    locked: bool = False
    configured: bool = True
    rotation: str | None = None
    reset_after_press: bool = True
    show_time: bool = False
    enabled: bool = True

    @property
    def scrolling(self):
        return self.enabled and not self.show_time and len(self.display) > DISPLAY_WIDTH

    def payload(self, clock_display=None, scroll_offset=0):
        if not self.enabled:
            return "DISABLED//COLOFF/SOLID_RING/@@@@"
        display = self.display if clock_display is None else clock_display
        if len(display) > DISPLAY_WIDTH:
            encoded = encode_display(display)
            wraparound = encoded + "@" * SCROLL_GAP + encoded[:SCROLL_GAP]
            quantity, text = "", wraparound[scroll_offset : scroll_offset + DISPLAY_WIDTH]
        else:
            quantity, text = display_fields(display)
        return "/".join(
            (
                "DISABLED" if self.locked else "ENABLED",
                quantity,
                COLORS[self.color],
                EFFECTS[self.effect],
                text,
            )
        )


class Connector:
    def __init__(
        self, client, config, state_path, discovery_prefix="homeassistant", clock=datetime.now
    ):
        product, device_id = config.get("product", "SEH11"), config["device_id"]
        for token in (product, device_id):
            if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
                raise ValueError("product und device_id müssen gültige MQTT-Topicsegmente sein.")
        self.client = client
        self.product = product
        self.hub_id = f"captron_{product}_{device_id}"
        self.name = config.get("name", f"CAPTRON {product} {device_id}")
        self.captron = f"captron.com/{product}/nd/{device_id}"
        self.topic = f"captron_ha/{product}/{device_id}"
        self.clock = clock
        self.input_topics = (
            f"{self.captron}/Pub/MAM",
            f"{self.captron}/Pub/Data/Smc",
            f"{self.topic}/set/#",
        )
        self.ha = discovery_prefix
        self.state_path = state_path
        self.modbus_host = config.get("modbus_host")
        if self.modbus_host:
            self.modbus_host = str(ip_address(self.modbus_host))
        self.buttons = {}
        self.awaiting_reset = set()
        self.applied_clock = {}
        self.scroll_offsets = {}
        self.last_scroll_address = None
        self.next_scroll = 0
        self.pending = None
        self.phase = None
        self.deadline = 0
        self.connected = False
        self.last_seen = None
        self.next_probe = 0
        self.next_discovery = 0
        self.next_clock_refresh = 0
        self.firmware = None

        if state_path.exists():
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if data["hub_id"] != self.hub_id:
                raise ValueError("Die gespeicherten Taster gehören zu einem anderen Hub.")
            self.buttons = {
                address: Button(**button) for address, button in data["buttons"].items()
            }
            self.pending = data["pending"]
        for address, name in config.get("buttons", {}).items():
            address = address.upper()
            self.buttons[address] = replace(self.buttons.get(address, Button(name)), name=name)
        if self.pending is not None and (
            not valid_address(self.pending) or self.pending in self.buttons
        ):
            raise ValueError("Die reservierte Anlernadresse ist ungültig oder bereits vergeben.")
        for address, button in self.buttons.items():
            if (
                not valid_address(address)
                or not isinstance(button.name, str)
                or not button.name.strip()
            ):
                raise ValueError(f"Ungültiger Tastereintrag für {address!r}.")
            button.payload()
        self.save(self.buttons, self.pending)

    def save(self, buttons, pending):
        data = {
            "hub_id": self.hub_id,
            "pending": pending,
            "buttons": {address: asdict(button) for address, button in buttons.items()},
        }
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=self.state_path.parent,
            delete=False,
        ) as file:
            temporary_path = Path(file.name)
            try:
                json.dump(data, file, ensure_ascii=False, indent=2)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
                file.close()
                temporary_path.replace(self.state_path)
            finally:
                temporary_path.unlink(missing_ok=True)
        self.buttons, self.pending = buttons, pending

    def state(self, path, value):
        self.client.publish(f"{self.topic}/{path}", value, qos=1, retain=True)

    def command(self, address, command_type, offset, payload):
        if self.modbus_host:
            try:
                write_command(
                    self.modbus_host, self.firmware, address, command_type, offset, payload
                )
            except (OSError, ValueError) as exc:
                LOG.warning("SMC %s: Modbus-Befehl %s fehlgeschlagen: %s", address, offset, exc)
                return False
            return True
        message = {
            "Content": "/Set/Data/Smc",
            "Address": address,
            "CommandType": command_type,
            "Offset": offset,
            "Payload": payload,
        }
        self.client.publish(f"{self.captron}/Set/Data/Smc", json.dumps(message))
        return True

    def pre(self, address):
        if not self.command(address, "SET_STATUS", "SPECIAL_COMMANDS", "PRE_PRESSED_STATE"):
            return False
        changed = (
            self.awaiting_reset.copy()
            if address == "ALL_SENSORS"
            else self.awaiting_reset & {address}
        )
        self.awaiting_reset.difference_update(changed)
        for reset_address in changed:
            self.button_state(reset_address)
        return True

    def apply_button(self, address, button, clock_display=None, *, rearm=False, scroll_offset=0):
        if button.enabled and button.show_time and clock_display is None:
            clock_display = self.clock().strftime("%H%M")
        if button.configured:
            payload = button.payload(clock_display, scroll_offset)
            for offset in ("PRE_BUTTON_MODE", "POST_BUTTON_MODE"):
                if not self.command(address, "SET_PARAMETER", offset, payload):
                    return False
        if (rearm or not button.enabled or address not in self.awaiting_reset) and not self.pre(
            address
        ):
            return False
        if clock_display is None:
            self.applied_clock.pop(address, None)
        else:
            self.applied_clock[address] = clock_display
        if button.scrolling:
            self.scroll_offsets[address] = scroll_offset
            self.next_scroll = monotonic() + SCROLL_INTERVAL
        else:
            self.scroll_offsets.pop(address, None)
        return True

    def reset_button(self, address, *, deactivate=False):
        current = self.buttons[address]
        cleared = replace(
            current,
            color="Aus",
            display="",
            show_time=False,
            configured=True,
            enabled=current.enabled and not deactivate,
        )

        try:
            if self.apply_button(address, cleared, rearm=True):
                if cleared != current:
                    self.save({**self.buttons, address: cleared}, None)
                self.button_state(address)
                return True
        except OSError:
            self.apply_button(address, current)
            raise

        self.apply_button(address, current)
        return False

    def refresh_clocks(self):
        clock_display = self.clock().strftime("%H%M")
        for address, button in self.buttons.items():
            if (
                button.enabled
                and button.show_time
                and self.applied_clock.get(address) != clock_display
            ):
                self.apply_button(address, button, clock_display)

    def refresh_scroll(self):
        addresses = [address for address, button in self.buttons.items() if button.scrolling]
        if not addresses:
            return
        index = 0
        if self.last_scroll_address in addresses:
            index = (addresses.index(self.last_scroll_address) + 1) % len(addresses)
        address = self.last_scroll_address = addresses[index]
        button = self.buttons[address]
        offset = (self.scroll_offsets.get(address, -1) + 1) % (len(button.display) + SCROLL_GAP)
        started = monotonic()
        self.apply_button(address, button, scroll_offset=offset)
        self.next_scroll = started + SCROLL_INTERVAL

    def polling(self):
        limit = STATUS_SLOTS if self.modbus_host else MAX_POLLING
        addresses = sorted(self.buttons)[:limit]
        if self.phase == "verify":
            addresses = [*addresses[: limit - 1], self.pending]
        # With an empty registry, leave any polling configured by another client alone.
        if addresses or self.pending is not None:
            return self.command("HUB", "SET_PARAMETER", "", "/".join(addresses) or "0000")
        return True

    def apply_all(self):
        for address, button in self.buttons.items():
            if button.rotation is not None:
                self.rotate(address, button.rotation)
            self.apply_button(address, button)
        self.polling()

    def rotate(self, address, rotation):
        return self.command(address, "SET_PARAMETER", "BUTTON_ROTATE", ROTATIONS[rotation][0])

    def entity(self, kind, key, name, address=None, needs_hub=True, **options):
        device_id = self.hub_id if address is None else f"{self.hub_id}_{address}"
        device = {
            "identifiers": [device_id],
            "manufacturer": "CAPTRON",
            "model": self.product,
            "name": self.name,
        }
        if address is None and self.firmware:
            device["sw_version"] = self.firmware
        if address is not None:
            device.update(model="SMC", name=self.buttons[address].name, via_device=self.hub_id)
        availability = [{"topic": f"{self.topic}/bridge"}]
        if needs_hub:
            availability.append({"topic": f"{self.topic}/hub"})
        config = {
            "name": name,
            "unique_id": f"{device_id}_{key}",
            "device": device,
            "availability": availability,
            "availability_mode": "all",
            **options,
        }
        self.client.publish(
            f"{self.ha}/{kind}/{device_id}/{key}/config",
            json.dumps(config),
            qos=1,
            retain=True,
        )

    def discover_hub(self):
        self.entity(
            "binary_sensor",
            "connection",
            "Verbindung",
            needs_hub=False,
            entity_category="diagnostic",
            device_class="connectivity",
            state_topic=f"{self.topic}/hub",
            payload_on="online",
            payload_off="offline",
        )
        self.entity(
            "sensor",
            "firmware",
            "Firmware",
            entity_category="diagnostic",
            state_topic=f"{self.topic}/firmware",
        )
        self.entity(
            "sensor",
            "learning",
            "Anlernstatus",
            needs_hub=False,
            entity_category="diagnostic",
            state_topic=f"{self.topic}/learning",
        )
        self.entity(
            "sensor",
            "discovery",
            "Tastererkennung",
            needs_hub=False,
            entity_category="diagnostic",
            state_topic=f"{self.topic}/discovery",
        )
        for key, name in (
            ("learn", "Anlernen starten"),
            ("verify", "Testdruck vorbereiten"),
        ):
            self.entity(
                "button",
                key,
                name,
                entity_category="config",
                command_topic=f"{self.topic}/set/{key}",
            )

    def discover_button(self, address):
        path = f"{self.topic}/{address}"
        state_topic = f"{path}/state"
        self.entity(
            "event",
            "press",
            "Berührung",
            address,
            state_topic=f"{path}/press",
            event_types=["press"],
            device_class="button",
        )
        for field, name, options in (
            ("color", "Ringfarbe", COLORS),
            ("effect", "Ringeffekt", EFFECTS),
            ("rotation", "Drehung", ROTATIONS),
        ):
            self.entity(
                "select",
                field,
                name,
                address,
                options=list(options),
                command_topic=f"{self.topic}/set/{address}/{field}",
                state_topic=state_topic,
                value_template="{{ value_json." + field + " }}",
                **({"entity_category": "config"} if field == "rotation" else {}),
            )
        self.entity(
            "text",
            "display",
            "Display",
            address,
            min=0,
            max=MAX_DISPLAY_LENGTH,
            state_topic=state_topic,
            command_topic=f"{self.topic}/set/{address}/display",
            value_template="{{ value_json.display }}",
        )
        for field, name in (
            ("enabled", "Taster aktiv"),
            ("locked", "Berührungssperre"),
            ("reset_after_press", "Nach Berührung zurücksetzen"),
            ("show_time", "Uhrzeit anzeigen"),
        ):
            self.entity(
                "switch",
                field,
                name,
                address,
                state_topic=state_topic,
                command_topic=f"{self.topic}/set/{address}/{field}",
                value_template="{{ 'ON' if value_json." + field + " else 'OFF' }}",
                **(
                    {"entity_category": "config"}
                    if field in {"reset_after_press", "show_time"}
                    else {}
                ),
            )
        self.entity(
            "button",
            "reset",
            "Taster zurücksetzen",
            address,
            entity_category="config",
            command_topic=f"{self.topic}/set/{address}/reset",
        )
        self.entity(
            "sensor",
            "press_status",
            "Berührungsstatus",
            address,
            entity_category="diagnostic",
            state_topic=state_topic,
            value_template="{{ value_json.press_status }}",
        )
        self.entity(
            "button",
            "identify",
            "Adresse anzeigen",
            address,
            entity_category="diagnostic",
            command_topic=f"{self.topic}/set/{address}/identify",
        )
        self.button_state(address)

    def button_state(self, address):
        button = self.buttons[address]
        if not button.enabled:
            press_status = "Aus"
        elif button.locked:
            press_status = "Gesperrt"
        elif address in self.awaiting_reset:
            press_status = "Wartet auf Reset"
        else:
            press_status = "Bereit"
        self.state(f"{address}/state", json.dumps({**asdict(button), "press_status": press_status}))

    def discover(self):
        self.discover_hub()
        for address in self.buttons:
            self.discover_button(address)

    def ready(self):
        self.connected = True
        self.phase = None
        self.last_seen = None
        self.next_probe = 0
        self.next_discovery = 0
        self.state("hub", "offline")
        self.state("bridge", "online")
        self.discover()
        self.learning_status()
        self.state(
            "discovery",
            "Warte auf Hub" if self.modbus_host else "IP-Adresse in der Integration eintragen",
        )

    def tick(self, now):
        if not self.connected:
            return
        if self.last_seen is not None and now - self.last_seen >= HUB_TIMEOUT:
            self.last_seen = None
            self.phase = None
            self.state("hub", "offline")
            self.learning_status()
        if self.phase is not None and now >= self.deadline:
            self.phase = None
            self.apply_all()
            self.learning_status()
        if now >= self.next_probe:
            self.client.publish(f"{self.captron}/Get/MAM")
            self.next_probe = now + PROBE_INTERVAL
        if self.last_seen is not None and self.pending is None and now >= self.next_clock_refresh:
            self.next_clock_refresh = now + 5
            self.refresh_clocks()
        if self.last_seen is not None and self.pending is None and now >= self.next_scroll:
            self.refresh_scroll()
        if (
            self.modbus_host
            and self.last_seen is not None
            and self.pending is None
            and now >= self.next_discovery
        ):
            self.next_discovery = now + DISCOVERY_INTERVAL
            self.scan_buttons()

    def scan_buttons(self):
        try:
            addresses = read_buttons(self.modbus_host, self.firmware)
        except (OSError, ValueError) as exc:
            LOG.warning("SMC-Status für %s konnte nicht gelesen werden: %s", self.modbus_host, exc)
            self.state("discovery", "SMC-Status nicht lesbar · IP und Port 502 prüfen")
            return
        new = sorted(addresses.difference(self.buttons))
        if new:
            buttons = {address: Button(f"SMC {address}", configured=False) for address in new}
            try:
                self.save({**self.buttons, **buttons}, None)
            except OSError as exc:
                LOG.warning("Erkannte Taster konnten nicht gespeichert werden: %s", exc)
                self.state("discovery", "Erkannte Taster konnten nicht gespeichert werden")
                return
            for address in new:
                self.pre(address)
                self.discover_button(address)
            self.polling()
        self.state("discovery", f"{len(addresses)} SMC im Hub-Status gefunden")

    def mam(self, message):
        firmware = message.get("SoftwareVersion")
        if not isinstance(firmware, str) or not firmware.strip():
            firmware = message.get("Version")
        if not isinstance(firmware, str) or not firmware.strip():
            return
        was_offline = self.last_seen is None
        self.last_seen = monotonic()
        if firmware != self.firmware:
            self.firmware = firmware
            self.discover_hub()
        self.state("firmware", firmware)
        if was_offline:
            LOG.info("Hub %s antwortet mit Firmware %s", self.captron, firmware)
            self.next_discovery = 0
            self.apply_all()
            self.state("hub", "online")

    def learning_status(self):
        status = "Bereit"
        if self.pending is not None:
            status = f"{self.pending} reserviert. Testdruck vorbereiten oder Anlernen wiederholen."
        if self.phase == "assign":
            status = f"Neuen Taster für {self.pending} berühren. Danach Testdruck vorbereiten."
        if self.phase == "verify":
            status = f"Taster {self.pending} erneut berühren."
        self.state("learning", status)

    def learn(self):
        if self.phase is not None:
            return
        if self.pending is None:
            addresses = [int(address, 16) for address in self.buttons]
            next_address = max([0x0FFF, *addresses]) + 1
            if next_address >= 0xFFFE:
                self.state("learning", "Keine weitere fortlaufende SMC-Adresse verfügbar.")
                return
            self.save(self.buttons, f"{next_address:04X}")

        self.phase = "assign"
        self.deadline = monotonic() + LEARN_TIMEOUT
        if not (
            self.polling()
            and self.command(
                "ALL_SENSORS",
                "SET_PARAMETER",
                "PRE_BUTTON_MODE",
                "ENABLED//COLCYAN/CIRCLE_ANIMATED_CLOCK/@@@@",
            )
            # Restore inactive presets before switching all buttons to PRE.
            and all(
                self.apply_button(address, button)
                for address, button in self.buttons.items()
                if not button.enabled
            )
            and self.pre("ALL_SENSORS")
            and self.command("ALL_SENSORS", "SET_STATUS", "ADDRESS_TO_BE_ASSIGNED", self.pending)
        ):
            self.phase = None
            self.apply_all()
            self.state("learning", "Anlernbefehl fehlgeschlagen · Verbindung zum Hub prüfen")
            return
        self.learning_status()

    def verify(self):
        if self.pending is None:
            return
        self.phase = "verify"
        self.deadline = monotonic() + LEARN_TIMEOUT
        if not (
            self.apply_button(self.pending, Button(f"SMC {self.pending}", color="Cyan"))
            and self.polling()
        ):
            self.phase = None
            self.state("learning", "Testdruck konnte nicht vorbereitet werden")
            return
        self.learning_status()

    def press(self, message):
        address = message.get("Address")
        if (
            not isinstance(address, str)
            or message.get("CommandType") != "SET_STATUS"
            or message.get("Payload") != "POST_PRESSED_STATE"
        ):
            return
        address = address.upper()
        if self.phase == "verify" and address == self.pending:
            self.save({**self.buttons, address: Button(f"SMC {address}")}, None)
            self.phase = None
            self.apply_all()
            self.discover_button(address)
            self.state("learning", f"SMC {address} hinzugefügt.")
        elif (
            self.pending is None
            and (button := self.buttons.get(address)) is not None
            and button.enabled
            and not button.locked
            and address not in self.awaiting_reset
        ):
            if button.reset_after_press:
                try:
                    self.reset_button(address, deactivate=True)
                except OSError as exc:
                    LOG.warning(
                        "SMC %s: Anzeige konnte nicht zurückgesetzt werden: %s", address, exc
                    )
            else:
                self.awaiting_reset.add(address)
                self.button_state(address)
            self.client.publish(f"{self.topic}/{address}/press", '{"event_type":"press"}')
        elif self.pending is None and valid_address(address) and address not in self.buttons:
            LOG.info(
                "Tastendruck von SMC %s empfangen. Adresse in der Konfiguration hinterlegen.",
                address,
            )

    def control(self, path, value):
        if self.last_seen is None:
            return
        if path == "learn" and value == "PRESS":
            self.learn()
            return
        if path == "verify" and value == "PRESS":
            self.verify()
            return
        address, _, field = path.partition("/")
        current = self.buttons.get(address)
        if current is None or self.pending is not None:
            return
        if field == "identify" and value == "PRESS":
            if current.enabled:
                self.command(address, "SET_STATUS", "SPECIAL_COMMANDS", "SHOW_CURRENT_ADDRESS")
            return
        if field == "reset" and value == "PRESS":
            if not self.reset_button(address):
                raise OSError("Der SEH11 hat das Zurücksetzen nicht bestätigt.")
            return
        if field == "reset_after_press" and value in {"ON", "OFF"}:
            button = replace(current, reset_after_press=value == "ON")
            if (
                not button.reset_after_press
                or address not in self.awaiting_reset
                or self.pre(address)
            ):
                self.save({**self.buttons, address: button}, None)
            self.button_state(address)
            return
        if field == "rotation" and value in ROTATIONS:
            if self.rotate(address, value):
                button = replace(current, rotation=value)
                self.save({**self.buttons, address: button}, None)
            self.button_state(address)
            return

        changes = {}
        if field == "color" and value in COLORS:
            changes["color"] = value
        elif field == "effect" and value in EFFECTS:
            changes["effect"] = value
        elif field == "display":
            encode_display(value)
            changes["display"] = value
        elif field in {"enabled", "locked", "show_time"} and value in {"ON", "OFF"}:
            changes[field] = value == "ON"
        else:
            return
        button = replace(current, configured=True, **changes)
        try:
            if (not current.enabled and field != "enabled") or self.apply_button(address, button):
                self.save({**self.buttons, address: button}, None)
            elif field == "enabled":
                self.apply_button(address, current)
        except OSError:
            if field == "enabled":
                self.apply_button(address, current)
            raise
        self.button_state(address)

    def receive(self, message):
        topic = message.topic
        if topic == f"{self.ha}/status" and message.payload == b"online":
            self.discover()
            return
        if message.retain:
            return
        try:
            if topic == f"{self.captron}/Pub/MAM":
                data = json.loads(message.payload)
                if isinstance(data, dict):
                    self.mam(data)
            elif topic == f"{self.captron}/Pub/Data/Smc" and self.last_seen is not None:
                data = json.loads(message.payload)
                if isinstance(data, dict):
                    self.press(data)
            elif topic.startswith(f"{self.topic}/set/"):
                path = topic.removeprefix(f"{self.topic}/set/")
                self.control(path, message.payload.decode())
        except (ValueError, OSError) as exc:
            LOG.warning("MQTT-Nachricht auf %s konnte nicht verarbeitet werden: %s", topic, exc)
