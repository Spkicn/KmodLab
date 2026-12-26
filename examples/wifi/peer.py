# SPDX-License-Identifier: GPL-2.0-only
"""Serve one download and optionally verify one upload on a private lab interface."""
import argparse
import ipaddress
import socket
from contextlib import ExitStack


def verify_upload(conn):
    expected = bytes(range(256)) * 4096
    data = bytearray()
    while len(data) < len(expected):
        chunk = conn.recv(min(65536, len(expected) - len(data)))
        if not chunk:
            break
        data.extend(chunk)
    if data != expected:
        conn.sendall(b"KML-NO\n")
        raise ValueError("Invalid upload.")
    conn.sendall(b"KML-OK\n")


def serve(address, timeout=120, bidirectional=False):
    ip = ipaddress.IPv4Address(address)
    if ip.packed[-1] in (0, 255) or not any(ip in ipaddress.ip_network(net) for net in
                                            ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Choose a private IPv4 host on the test /24.")
    subnet = ipaddress.ip_network(f"{ip}/24", strict=False)
    with ExitStack() as stack:
        listener = stack.enter_context(socket.socket())
        if bidirectional:
            receiver = stack.enter_context(socket.socket())
            receiver.settimeout(timeout)
            receiver.bind((str(ip), 39114))
            receiver.listen(1)
        listener.settimeout(timeout)
        listener.bind((str(ip), 39113))
        listener.listen(1)
        print("Waiting for one download on the lab interface.", flush=True)
        conn, origin = listener.accept()
        with conn:
            if ipaddress.IPv4Address(origin[0]) not in subnet:
                raise ValueError("Client outside the test /24.")
            conn.settimeout(20)
            conn.sendall(bytes(range(256)) * 4096)
        print("Sent 1048576 bytes.")
        if bidirectional:
            conn, client = receiver.accept()
            with conn:
                if client[0] != origin[0]:
                    raise ValueError("Upload client differs from the download client.")
                conn.settimeout(20)
                verify_upload(conn)
                print("Verified 1048576 uploaded bytes.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address", help="Local IPv4 address of the isolated test peer.")
    parser.add_argument("--bidirectional", action="store_true", help="Also verify one upload on port 39114.")
    args = parser.parse_args()
    serve(args.address, bidirectional=args.bidirectional)
