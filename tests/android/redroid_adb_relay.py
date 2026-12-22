"""Relay host loopback ADB to guest loopback while the guest Ethernet is down."""

import argparse
import os
import select
import socket
from socketserver import BaseRequestHandler, ThreadingTCPServer


def relay(client, guest):
    peers = {client: guest, guest: client}
    while peers:
        readable, _, _ = select.select(peers, [], [])
        for source in readable:
            target = peers[source]
            data = source.recv(65536)
            if data:
                target.sendall(data)
            else:
                try:
                    target.shutdown(socket.SHUT_WR)
                except OSError:
                    # A reset invalidates both directions, including queued reads.
                    return
                del peers[source]


class AdbRelay(BaseRequestHandler):
    def handle(self):
        try:
            with socket.create_connection(("127.0.0.1", 5555), timeout=5) as guest:
                guest.settimeout(None)
                relay(self.request, guest)
        except OSError:
            # ADB can disconnect between cases or while the guest is stopping.
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("guest_pid", type=int)
    args = parser.parse_args()
    # Bind in the host network namespace. The listener remains there after
    # setns, while the handler's new connections use the guest namespace.
    with ThreadingTCPServer(("127.0.0.1", 0), AdbRelay) as server:
        server.daemon_threads = True
        with open(f"/proc/{args.guest_pid}/ns/net", "rb") as namespace:
            os.setns(namespace.fileno(), os.CLONE_NEWNET)
        print(server.server_address[1], flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
