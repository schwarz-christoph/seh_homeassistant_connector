import socketserver
import struct
import unittest
from threading import Thread
from unittest.mock import patch

from custom_components.captron_seh11 import modbus


class StatusServer(socketserver.StreamRequestHandler):
    def handle(self):
        while header := self.rfile.read(7):
            transaction, protocol, length, unit = struct.unpack(">HHHB", header)
            request = self.rfile.read(length - 1)
            function, start, size = struct.unpack(">BHH", request[:5])
            self.server.requests.append((function, start, size))
            if function == 16:
                self.server.writes[start] = struct.unpack(f">{size}H", request[6:])
                pdu = request[:5]
            elif function == 6:
                self.server.writes[start] = (size,)
                pdu = request
            else:
                pdu = self.read(function, start, size)
            self.wfile.write(struct.pack(">HHHB", transaction, protocol, len(pdu) + 1, unit) + pdu)

    def read(self, function, start, size):
        if function == 4 and start == 0 and size == 3:
            values = (0, 3, 11)
        elif function == 4 and 110 <= start < 122 and start + size <= 122:
            offset = start - 110
            values = (0x1000, 24, 1, 0, 0x1001, 33, 1, 0, 0xFFFE, 0, 0, 0)[offset : offset + size]
        elif function == 3 and start == 1020 and size == 1:
            values = (next(self.server.apply_results, 0),)
        else:
            return bytes((function | 0x80, 2))
        return bytes((function, size * 2)) + struct.pack(f">{size}H", *values)


class ModbusTests(unittest.TestCase):
    def setUp(self):
        server = socketserver.TCPServer(("127.0.0.1", 0), StatusServer)
        server.requests = []
        server.writes = {}
        server.apply_results = iter(())
        thread = Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.enterContext(patch.object(modbus, "PORT", server.server_address[1]))
        self.enterContext(patch.object(modbus, "sleep"))
        self.server = server

    def test_discovers_buttons_on_a_short_table_with_read_only_requests(self):
        discovered = modbus.read_buttons("127.0.0.1", "V0.3.11-1-calf_seh11")
        self.assertEqual(discovered, {"1000", "1001"})
        with self.assertRaisesRegex(ValueError, "Firmware"):
            modbus.read_buttons("127.0.0.1", "V0.3.7")
        self.assertFalse(self.server.writes)
        self.assertTrue(all(function == 4 for function, _, _ in self.server.requests))

    def test_writes_display_and_polling_to_the_documented_registers(self):
        modbus.write_command(
            "127.0.0.1",
            "V0.3.11",
            "1001",
            "SET_PARAMETER",
            "PRE_BUTTON_MODE",
            "ENABLED/123/COLOFF/FLASH_RING/",
        )
        self.assertEqual(self.server.writes[1000], (4097, 1, 1, 1, 123, 0, 1, 0, 0, 0, 0))
        self.assertEqual(self.server.writes[1020], (1,))
        self.assertEqual(self.server.requests[-1], (3, 1020, 1))

        modbus.write_command("127.0.0.1", "V0.3.11", "HUB", "SET_PARAMETER", "", "1000/1001")
        self.assertEqual(self.server.writes[1000], (0, 1, 0))
        self.assertEqual(self.server.writes[1100], (2, 4096, 4097))

    def test_waits_until_hub_clears_apply_register(self):
        self.server.apply_results = iter((1, 1, 0))
        modbus.write_command(
            "127.0.0.1", "V0.3.11", "1001", "SET_STATUS", "SPECIAL_COMMANDS", "PRE_PRESSED_STATE"
        )
        self.assertEqual(self.server.requests[-3:], [(3, 1020, 1)] * 3)

    def test_writes_ring_effects_and_rotation_independently(self):
        for effect, register in (
            ("CIRCLE_ANIMATED_CLOCK", 85),
            ("ANIMATED_ARROW_RIGHT", 97),
            ("FLASH_ARROW_DOWN_RIGHT", 109),
        ):
            with self.subTest(effect=effect):
                modbus.write_command(
                    "127.0.0.1",
                    "V0.3.11",
                    "1001",
                    "SET_PARAMETER",
                    "PRE_BUTTON_MODE",
                    f"ENABLED/123/COLRED/{effect}/",
                )
                self.assertEqual(self.server.writes[1000][6], register)

        self.server.writes.clear()
        modbus.write_command(
            "127.0.0.1",
            "V0.3.11",
            "1001",
            "SET_PARAMETER",
            "BUTTON_ROTATE",
            "BUTTON_ROTATION_UPSIDEDOWN",
        )
        self.assertEqual(self.server.writes[1000][:3], (4097, 1, 3))
        self.assertEqual(self.server.writes[1000][1012 - 1000], 1)
        self.assertEqual(self.server.writes[1020], (1,))
