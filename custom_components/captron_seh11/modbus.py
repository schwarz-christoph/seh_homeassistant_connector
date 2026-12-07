"""Read SMC status and apply SMC commands over Modbus TCP."""

import re
import socket
import struct
from contextlib import contextmanager
from itertools import count
from time import monotonic, sleep

from .effects import RING_EFFECTS, ROTATIONS

PORT = 502
UNIT = 1
STATUS_START = 110
REGISTERS_PER_BUTTON = 4
STATUS_SLOTS = 128
READ_SLOTS = 30
APPLY_REGISTER = 1020
APPLY_POLL_INTERVAL = 0.025
APPLY_TIMEOUT = 0.6

MODES = {"DISABLED": 0, "ENABLED": 1}
COLORS = {
    "COLOFF": 0,
    "COLRED": 1,
    "COLGREEN": 2,
    "COLBLUE": 3,
    "COLYELLOW": 4,
    "COLMAGENTA": 5,
    "COLCYAN": 6,
    "COLWHITE": 7,
}
EFFECTS = {token: register for token, register in RING_EFFECTS.values()}
ROTATION_VALUES = {token: register for token, register in ROTATIONS.values()}
SPECIAL_COMMANDS = {"PRE_PRESSED_STATE": 0, "SHOW_CURRENT_ADDRESS": 4}


@contextmanager
def _exchange(host):
    with (
        socket.create_connection((host, PORT), timeout=1.5) as connection,
        connection.makefile("rb") as stream,
    ):
        transactions = count(1)

        def request(pdu):
            transaction = next(transactions)
            connection.sendall(struct.pack(">HHHB", transaction, 0, len(pdu) + 1, UNIT) + pdu)
            header = stream.read(7)
            if len(header) != 7:
                raise OSError("Unvollständige Modbus-Antwort.")
            response_transaction, protocol, length, unit = struct.unpack(">HHHB", header)
            if (response_transaction, protocol, unit) != (transaction, 0, UNIT):
                raise OSError("Ungültiger Modbus-Antwortkopf.")
            if not 3 <= length <= 254:
                raise OSError("Ungültige Modbus-Antwortlänge.")
            return stream.read(length - 1)

        yield request


def _read(request, function, address, size):
    payload = request(struct.pack(">BHH", function, address, size))
    if payload == bytes((function | 0x80, 2)):
        return None  # The requested range extends past the device's register table.
    if len(payload) != 2 + size * 2 or payload[:2] != bytes((function, size * 2)):
        raise OSError("Ungültige Modbus-Registerantwort.")
    return struct.unpack(f">{size}H", payload[2:])


def _check_firmware(request, mqtt_firmware):
    version = re.match(r"[vV]?(\d+)\.(\d+)\.(\d+)", mqtt_firmware)
    if version is None or _read(request, 4, 0, 3) != tuple(map(int, version.groups())):
        raise ValueError("Die Modbus-Firmware stimmt nicht mit dem MQTT-Hub überein.")


def read_buttons(host, mqtt_firmware):
    with _exchange(host) as request:
        _check_firmware(request, mqtt_firmware)
        addresses = set()
        slot = 0
        while slot < STATUS_SLOTS:
            slots = min(READ_SLOTS, STATUS_SLOTS - slot)
            while True:
                values = _read(
                    request,
                    4,
                    STATUS_START + slot * REGISTERS_PER_BUTTON,
                    slots * REGISTERS_PER_BUTTON,
                )
                if values is not None or slots == 1:
                    break
                slots //= 2
            if values is None:
                if slot == 0:
                    raise ValueError("Der Hub stellt keine SMC-Statusregister bereit.")
                break
            for index in range(0, len(values), REGISTERS_PER_BUTTON):
                address, _, press_state, _ = values[index : index + REGISTERS_PER_BUTTON]
                if 0 < address < 0xFFFE and press_state in {0, 1, 3}:
                    addresses.add(f"{address:04X}")
            slot += slots
    return addresses


def _write(request, start, values):
    for offset in range(0, len(values), 123):
        chunk = values[offset : offset + 123]
        data = struct.pack(f">{len(chunk)}H", *chunk)
        pdu = struct.pack(">BHHB", 16, start + offset, len(chunk), len(data)) + data
        if request(pdu) != pdu[:5]:
            raise OSError("Der Hub hat die Modbus-Register nicht bestätigt.")


def write_command(host, firmware, address, command_type, offset, payload):
    if address == "HUB":
        channels = [] if payload == "0000" else [int(value, 16) for value in payload.split("/")]
        if len(channels) > STATUS_SLOTS:
            raise ValueError("Zu viele SMC-Polling-Adressen.")
        blocks = [(1000, [0, 1, 0]), (1100, [len(channels), *channels])]
    else:
        target = 0xFFFF if address == "ALL_SENSORS" else int(address, 16)
        if command_type == "SET_PARAMETER" and offset in {"PRE_BUTTON_MODE", "POST_BUTTON_MODE"}:
            mode, quantity, color, effect, display = payload.split("/")
            registers = [
                target,
                1,
                1 if offset == "PRE_BUTTON_MODE" else 2,
                MODES[mode],
                int(quantity or "0"),
                COLORS[color],
                EFFECTS[effect],
                *map(ord, display.ljust(4, "\0")),
            ]
        elif command_type == "SET_STATUS" and offset == "SPECIAL_COMMANDS":
            registers = [target, 2, 4, *([0] * 8), SPECIAL_COMMANDS[payload]]
        elif command_type == "SET_PARAMETER" and offset == "BUTTON_ROTATE":
            registers = [target, 1, 3, *([0] * 9), ROTATION_VALUES[payload]]
        elif command_type == "SET_STATUS" and offset == "ADDRESS_TO_BE_ASSIGNED":
            registers = [target, 2, 5, *([0] * 10), int(payload, 16)]
        else:
            raise ValueError(f"Unbekannter SMC-Befehl: {command_type}/{offset}.")
        blocks = [(1000, registers)]

    with _exchange(host) as request:
        _check_firmware(request, firmware)
        for start, registers in blocks:
            _write(request, start, registers)
        apply = struct.pack(">BHH", 6, APPLY_REGISTER, 1)
        if request(apply) != apply:
            raise OSError("Der Hub hat den Modbus-Apply-Befehl nicht bestätigt.")
        deadline = monotonic() + APPLY_TIMEOUT
        while (status := _read(request, 3, APPLY_REGISTER, 1)) != (0,):
            if status is None or monotonic() >= deadline:
                raise OSError("Der Hub hat den Modbus-Apply-Befehl noch nicht verarbeitet.")
            sleep(APPLY_POLL_INTERVAL)
