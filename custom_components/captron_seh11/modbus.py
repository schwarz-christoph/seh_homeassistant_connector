"""Read the SEH button status table using Modbus TCP function 04."""

import re
import socket
import struct
from itertools import count

PORT = 502
UNIT = 1
STATUS_START = 110
REGISTERS_PER_BUTTON = 4
STATUS_SLOTS = 128
READ_SLOTS = 30


def read_buttons(host, mqtt_firmware):
    version = re.match(r"[vV]?(\d+)\.(\d+)\.(\d+)", mqtt_firmware)
    if version is None:
        raise ValueError("MQTT-Firmwareversion lässt sich nicht mit Modbus abgleichen.")

    with (
        socket.create_connection((host, PORT), timeout=1.5) as connection,
        connection.makefile("rb") as stream,
    ):
        transactions = count(1)

        def read(address, size):
            transaction = next(transactions)
            packet = struct.pack(">HHHBBHH", transaction, 0, 6, UNIT, 4, address, size)
            connection.sendall(packet)
            header = stream.read(7)
            if len(header) != 7:
                raise OSError("Unvollständige Modbus-Antwort.")
            response_transaction, protocol, length, unit = struct.unpack(">HHHB", header)
            if (response_transaction, protocol, unit) != (transaction, 0, UNIT):
                raise OSError("Ungültiger Modbus-Antwortkopf.")
            if not 3 <= length <= 253:
                raise OSError("Ungültige Modbus-Antwortlänge.")
            payload = stream.read(length - 1)
            if payload == b"\x84\x02":
                return None  # The requested range extends past the device's register table.
            if len(payload) != 2 + size * 2 or payload[:2] != bytes((4, size * 2)):
                raise OSError("Ungültige Modbus-Registerantwort.")
            return struct.unpack(f">{size}H", payload[2:])

        if read(0, 3) != tuple(map(int, version.groups())):
            raise ValueError("Die Modbus-Firmware stimmt nicht mit dem MQTT-Hub überein.")

        addresses = set()
        slot = 0
        while slot < STATUS_SLOTS:
            slots = min(READ_SLOTS, STATUS_SLOTS - slot)
            while True:
                values = read(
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
