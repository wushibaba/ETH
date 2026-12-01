#!/usr/bin/env python3
"""Live Modbus TCP acceptance checks for a ZHM22 test node."""
from __future__ import annotations

import argparse
import socket
import struct
import time

from zhm22_profile import POLL_BLOCKS


def exchange(host: str, port: int, unit: int, pdu: bytes, timeout: float = 2.0) -> bytes:
    tid = int(time.monotonic_ns()) & 0xFFFF
    request = struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit) + pdu
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(request)
        header = recv_exact(sock, 7)
        r_tid, protocol, length, r_unit = struct.unpack(">HHHB", header)
        if (r_tid, protocol, r_unit) != (tid, 0, unit) or not 2 <= length <= 254:
            raise AssertionError(f"MBAP mismatch tid={r_tid} proto={protocol} unit={r_unit} length={length}")
        return recv_exact(sock, length - 1)


def recv_exact(sock: socket.socket, count: int) -> bytes:
    payload = bytearray()
    while len(payload) < count:
        part = sock.recv(count - len(payload))
        if not part:
            raise ConnectionError("Modbus TCP peer closed before full response")
        payload.extend(part)
    return bytes(payload)


def expect_exception(host: str, port: int, unit: int, pdu: bytes, code: int) -> None:
    response = exchange(host, port, unit, pdu)
    if response != bytes((pdu[0] | 0x80, code)):
        raise AssertionError(f"expected exception FC{pdu[0]} code {code}, got {response.hex()}")


def read_words(host: str, port: int, unit: int, start: int, count: int) -> list[int]:
    response = exchange(host, port, unit, struct.pack(">BHH", 3, start, count))
    if len(response) != 2 + count * 2 or response[:2] != bytes((3, count * 2)):
        raise AssertionError(f"FC03 response invalid at 0x{start:04X}: {response.hex()}")
    return list(struct.unpack(f">{count}H", response[2:]))


def write_single(host: str, port: int, unit: int, address: int, value: int) -> None:
    pdu = struct.pack(">BHH", 6, address, value)
    if exchange(host, port, unit, pdu) != pdu:
        raise AssertionError(f"FC06 echo mismatch at 0x{address:04X}")
    if read_words(host, port, unit, address, 1) != [value]:
        raise AssertionError(f"FC06 readback mismatch at 0x{address:04X}")


def check_malformed(host: str, port: int, unit: int) -> None:
    with socket.create_connection((host, port), timeout=2) as sock:
        sock.settimeout(2)
        sock.sendall(struct.pack(">HHHB", 0xA55A, 0, 1, unit))
        try:
            response = sock.recv(1)
        except (ConnectionResetError, socket.timeout):
            return
        if response:
            raise AssertionError("malformed MBAP length was not closed")


def check_ignored_unit(host: str, port: int, unit: int) -> None:
    wrong_unit = unit + 1 if unit < 247 else unit - 1
    tid = 0xA55B
    frame = struct.pack(">HHHB", tid, 0, 6, wrong_unit) + struct.pack(">BHH", 3, 0x5000, 1)
    with socket.create_connection((host, port), timeout=2) as sock:
        sock.settimeout(0.5)
        sock.sendall(frame)
        try:
            response = sock.recv(1)
        except socket.timeout:
            return
        if response:
            raise AssertionError(f"server responded to mismatched Unit ID {wrong_unit}")


def expect_unreachable(host: str, port: int, unit: int, wrong_host: str, wrong_port: int, label: str) -> None:
    try:
        response = exchange(wrong_host, wrong_port, unit, struct.pack(">BHH", 3, 0x5000, 1), timeout=0.5)
    except (OSError, TimeoutError, ConnectionError):
        print(f"PASS invalid endpoint ({label}) gives no Modbus response")
        return
    raise AssertionError(f"unexpected Modbus response from invalid endpoint ({label}): {response.hex()}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="192.168.50.10")
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--unit", type=int, default=1)
    args = parser.parse_args()
    if not 1 <= args.unit <= 247:
        parser.error("Unit ID must be 1..247")

    original = read_words(args.host, args.port, args.unit, 0x5000, 3)
    try:
        for start, count in POLL_BLOCKS:
            values = read_words(args.host, args.port, args.unit, start, count)
            print(f"PASS FC03 0x{start:04X}..0x{start + count - 1:04X}: {len(values)} words")
        write_single(args.host, args.port, args.unit, 0x5000, 5700 if original[0] != 5700 else 5710)
        write_single(args.host, args.port, args.unit, 0x5001, 1 - original[1])
        write_single(args.host, args.port, args.unit, 0x5002, (original[2] + 1) % 3)
        expect_exception(args.host, args.port, args.unit, struct.pack(">BHH", 4, 0, 1), 1)
        expect_exception(args.host, args.port, args.unit, struct.pack(">BHH", 3, 0, 1), 2)
        expect_exception(args.host, args.port, args.unit, struct.pack(">BHH", 6, 0x2201, 1), 2)
        expect_exception(args.host, args.port, args.unit, struct.pack(">BHH", 6, 0x5000, 5399), 3)
        expect_exception(args.host, args.port, args.unit, struct.pack(">BHH", 6, 0x5002, 3), 3)
        check_ignored_unit(args.host, args.port, args.unit)
        check_malformed(args.host, args.port, args.unit)
        expect_unreachable(args.host, args.port, args.unit, args.host, args.port + 1, "wrong TCP port")
        if "." in args.host and all(part.isdigit() for part in args.host.split(".")):
            octets = args.host.split(".")
            octets[-1] = "254" if octets[-1] != "254" else "253"
            expect_unreachable(args.host, args.port, args.unit, ".".join(octets), args.port, "wrong IPv4 address")
        print("PASS FC06 readback, exception 01/02/03, Unit ID filter, and malformed MBAP close")
    finally:
        for address, value in zip((0x5000, 0x5001, 0x5002), original):
            write_single(args.host, args.port, args.unit, address, value)
        print("Restored original values at 0x5000..0x5002")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
