"""Verify the guest ADB relay preserves byte streams and half-closes."""

from contextlib import ExitStack
from pathlib import Path
import socket
import sys
from threading import Thread
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parent / "android"))
try:
    from redroid_adb_relay import relay
finally:
    sys.path.pop(0)


class AdbRelayTests(unittest.TestCase):
    def test_two_directions_and_half_close(self):
        with ExitStack() as stack:
            client, host_end = map(stack.enter_context, socket.socketpair())
            guest_end, guest = map(stack.enter_context, socket.socketpair())
            for endpoint in (client, guest):
                endpoint.settimeout(3)
            thread = Thread(target=relay, args=(host_end, guest_end), daemon=True)
            thread.start()
            client.sendall(b"request")
            client.shutdown(socket.SHUT_WR)
            self.assertEqual(guest.recv(7, socket.MSG_WAITALL), b"request")
            self.assertEqual(guest.recv(1), b"")
            guest.sendall(b"response")
            guest.shutdown(socket.SHUT_WR)
            self.assertEqual(client.recv(8, socket.MSG_WAITALL), b"response")
            self.assertEqual(client.recv(1), b"")
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
