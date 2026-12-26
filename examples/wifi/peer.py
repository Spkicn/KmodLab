# SPDX-License-Identifier: GPL-2.0-only
"""Serve one deterministic download on a private lab interface, then exit."""
import argparse
import ipaddress
import socket


def serve(address, timeout=120):
    ip = ipaddress.IPv4Address(address)
    if ip.packed[-1] in (0, 255) or not any(ip in ipaddress.ip_network(net) for net in
                                            ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Choose a private IPv4 host on the test /24.")
    subnet = ipaddress.ip_network(f"{ip}/24", strict=False)
    with socket.socket() as listener:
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address", help="Local IPv4 address of the isolated test peer.")
    serve(parser.parse_args().address)
