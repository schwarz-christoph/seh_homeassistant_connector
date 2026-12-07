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
            function, start, size = struct.unpack(">BHH", self.rfile.read(length - 1))
            self.server.requests.append((function, start, size))
            if function == 4 and start == 0 and size == 3:
                values = (0, 3, 11)
            elif function == 4 and 110 <= start < 122 and start + size <= 122:
                offset = start - 110
                values = (0x1000, 24, 1, 0, 0x1001, 33, 1, 0, 0xFFFE, 0, 0, 0)[
                    offset : offset + size
                ]
            else:
                values = None
            if values is None:
                pdu = b"\x84\x02"
            else:
                pdu = bytes((4, size * 2)) + struct.pack(f">{size}H", *values)
            self.wfile.write(struct.pack(">HHHB", transaction, protocol, len(pdu) + 1, unit) + pdu)


class ModbusTests(unittest.TestCase):
    def test_discovers_buttons_on_a_short_table_with_read_only_requests(self):
        with socketserver.TCPServer(("127.0.0.1", 0), StatusServer) as server:
            server.requests = []
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                with patch.object(modbus, "PORT", server.server_address[1]):
                    discovered = modbus.read_buttons("127.0.0.1", "V0.3.11-1-calf_seh11")
                    self.assertEqual(discovered, {"1000", "1001"})
                    with self.assertRaisesRegex(ValueError, "Firmware"):
                        modbus.read_buttons("127.0.0.1", "V0.3.7")
                self.assertTrue(all(function == 4 for function, _, _ in server.requests))
            finally:
                server.shutdown()
                thread.join()
