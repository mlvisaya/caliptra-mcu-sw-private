#!/usr/bin/env python3
# Licensed under the Apache-2.0 license
"""Portable tests for the CST1 standalone Device 0 USB stress ROM."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import random
import struct
import sys
import threading
import time
from typing import Callable, Protocol, TypeVar, TYPE_CHECKING

if TYPE_CHECKING:
    from usb.core import Device
    from usb_stress_advanced import Completion, Request

OUT = 0x01
IN = 0x81
TESTS = ("control", "bulk", "loopback", "halt", "alternate", "duplex", "soak")
ADVANCED_TESTS = ("chapter9", "queued_bulk", "queued_control", "cancel", "port_cycle")
SUPPORTED_TESTS = TESTS + ADVANCED_TESTS
T = TypeVar("T")


class StressError(RuntimeError):
    pass


class PipeHalted(StressError):
    pass


@dataclass(frozen=True)
class Capabilities:
    version: int
    mode: int
    alternate: int
    speed: int
    packet_size: int
    control_max: int
    features: int

    @classmethod
    def decode(cls, raw: bytes) -> Capabilities:
        if len(raw) != 16:
            raise StressError(f"Malformed CST1 capability length: {len(raw)}")
        magic, version, mode, alternate, speed, packet, control, features = struct.unpack(
            "<4sBBBBHHI", raw
        )
        if magic != b"CST1" or version != 1:
            raise StressError("Device is not the CST1 stress ROM; no bulk tests will be sent")
        if mode not in (0, 1) or alternate not in (0, 1):
            raise StressError("Invalid stress mode/alternate setting")
        if speed not in (1, 2) or packet != (64 if speed == 1 else 512):
            raise StressError(f"Invalid speed/packet size: {speed}/{packet}")
        if control != 1024 or features & 0x0f != 0x0f:
            raise StressError("Device lacks the required CST1 test features")
        return cls(version, mode, alternate, speed, packet, control, features)


class Transport(Protocol):
    def control_read(self, request: int, length: int) -> bytes: ...
    def control_write(self, request: int, data: bytes = b"", value: int = 0) -> None: ...
    def bulk_read(self, length: int) -> bytes: ...
    def bulk_write(self, data: bytes) -> int: ...
    def set_alternate(self, alternate: int) -> None: ...
    def halt(self, endpoint: int) -> None: ...
    def clear_halt(self, endpoint: int) -> None: ...
    def halted(self, endpoint: int) -> bool: ...
    def standard_read(self, request_type: int, request: int, value: int,
                      index: int, length: int) -> bytes: ...
    def queued(self, requests: list[Request], cancel: bool = False,
               prime: bytes | None = None) -> list[Completion]: ...
    def port_cycle(self) -> None: ...


class PyUsbTransport:
    def __init__(self, device: Device, timeout_ms: int):
        import usb.core
        import usb.util

        self.device = device
        self.timeout_ms = timeout_ms
        self.usb_core = usb.core
        self.usb_util = usb.util

    @classmethod
    def open(cls, vendor: int, product: int, discovery_timeout: float, timeout_ms: int) -> PyUsbTransport:
        import usb.core
        import usb.util

        deadline = time.monotonic() + discovery_timeout
        last_error = "device not present"
        while time.monotonic() < deadline:
            if sys.platform == "win32":
                import libusb_package
                devices = list(libusb_package.find(find_all=True, idVendor=vendor, idProduct=product))
            else:
                devices = list(usb.core.find(find_all=True, idVendor=vendor, idProduct=product))
            if len(devices) > 1:
                raise StressError("Multiple devices match VID/PID; disconnect the unrelated test device")
            if not devices:
                time.sleep(0.1)
                continue
            device = devices[0]
            try:
                try:
                    configuration = device.get_active_configuration()
                except usb.core.USBError as error:
                    if getattr(error, "backend_error_code", None) != -5:
                        raise
                    device.set_configuration(1)
                    configuration = device.get_active_configuration()
                if configuration.bConfigurationValue != 1:
                    raise StressError("Stress ROM must use configuration 1")
                usb.util.claim_interface(device, 0)
                device.ctrl_transfer(0x80, 6, 0x0100, 0, 18, timeout=timeout_ms)
                transport = cls(device, timeout_ms)
                caps = Capabilities.decode(transport.control_read(0x5d, 16))
                interface = configuration[(0, 1)]
                endpoints = {ep.bEndpointAddress: ep for ep in interface}
                if interface.bInterfaceClass != 0xff or set(endpoints) != {OUT, IN}:
                    raise StressError("Unexpected stress interface/endpoint descriptors")
                for endpoint in endpoints.values():
                    if endpoint.bmAttributes & 3 != 2 or endpoint.wMaxPacketSize != caps.packet_size:
                        raise StressError("Bulk descriptor does not match negotiated CST1 capabilities")
                transport.set_alternate(1)
                return transport
            except StressError:
                usb.util.dispose_resources(device)
                raise
            except (usb.core.USBError, NotImplementedError) as error:
                last_error = str(error)
                usb.util.dispose_resources(device)
                time.sleep(0.1)
        raise StressError(f"USB discovery/claim timed out: {last_error}")

    def _call(self, operation: Callable[[], T]) -> T:
        try:
            return operation()
        except self.usb_core.USBError as error:
            if getattr(error, "backend_error_code", None) == -9 or error.errno == 32:
                raise PipeHalted(str(error)) from error
            raise StressError(f"USB transfer failed: {error}") from error
        except NotImplementedError as error:
            raise StressError(f"USB backend does not support the operation: {error}") from error
        except ValueError as error:
            raise StressError(f"USB backend rejected the operation: {error}") from error

    def control_read(self, request: int, length: int) -> bytes:
        return bytes(self._call(lambda: self.device.ctrl_transfer(
            0xc0, request, 0, 0, length, timeout=self.timeout_ms
        )))

    def control_write(self, request: int, data: bytes = b"", value: int = 0) -> None:
        actual = self._call(lambda: self.device.ctrl_transfer(
            0x40, request, value, 0, data, timeout=self.timeout_ms
        ))
        if actual != len(data):
            raise StressError(f"Short control write: {actual}/{len(data)}")

    def bulk_read(self, length: int) -> bytes:
        return bytes(self._call(lambda: self.device.read(IN, length, timeout=self.timeout_ms)))

    def bulk_write(self, data: bytes) -> int:
        return self._call(lambda: self.device.write(OUT, data, timeout=self.timeout_ms))

    def set_alternate(self, alternate: int) -> None:
        self._call(lambda: self.device.set_interface_altsetting(interface=0, alternate_setting=alternate))

    def halt(self, endpoint: int) -> None:
        self._call(lambda: self.device.ctrl_transfer(
            2, 3, 0, endpoint, b"", timeout=self.timeout_ms
        ))

    def clear_halt(self, endpoint: int) -> None:
        self._call(lambda: self.device.clear_halt(endpoint))

    def halted(self, endpoint: int) -> bool:
        raw = bytes(self._call(lambda: self.device.ctrl_transfer(
            0x82, 0, 0, endpoint, 2, timeout=self.timeout_ms
        )))
        if len(raw) != 2 or raw[1] != 0 or raw[0] not in (0, 1):
            raise StressError(f"Invalid endpoint status: {raw.hex()}")
        return bool(raw[0])

    def close(self) -> None:
        self._call(lambda: self.usb_util.dispose_resources(self.device))

    def standard_read(self, request_type: int, request: int, value: int,
                      index: int, length: int) -> bytes:
        try:
            return bytes(self._call(lambda: self.device.ctrl_transfer(
                request_type, request, value, index, length, timeout=self.timeout_ms
            )))
        except StressError as error:
            raise type(error)(
                f"Standard IN {request_type:#x}/{request:#x}, value={value:#x}, "
                f"index={index:#x}, length={length}: {error}"
            ) from error

    def queued(self, requests: list[Request], cancel: bool = False,
               prime: bytes | None = None) -> list[Completion]:
        from usb_stress_advanced import AdvancedError, AsyncDevice
        import usb1

        vendor, product = self.device.idVendor, self.device.idProduct
        self.close()
        try:
            with AsyncDevice(vendor, product, self.timeout_ms) as asynchronous:
                return asynchronous.run(requests, cancel, prime)
        except (AdvancedError, usb1.USBError, OSError) as error:
            raise StressError(f"Async USB operation failed: {error}") from error

    def port_cycle(self) -> None:
        from usb_stress_advanced import AdvancedError, port_cycle

        vendor, product = self.device.idVendor, self.device.idProduct
        self.close()
        try:
            port_cycle(vendor, product)
        except (AdvancedError, OSError) as error:
            raise StressError(f"Native libusbK port cycle failed: {error}") from error
        replacement = type(self).open(vendor, product, 15, self.timeout_ms)
        self.device = replacement.device


def pattern(seed: int, length: int) -> bytes:
    return random.Random(seed).randbytes(length)


def check_data(actual: bytes, expected: bytes, context: str) -> None:
    if actual != expected:
        mismatch = next((i for i, (a, b) in enumerate(zip(actual, expected)) if a != b),
                        min(len(actual), len(expected)))
        raise StressError(f"{context}: mismatch at offset {mismatch}; length {len(actual)}/{len(expected)}")


class Suite:
    def __init__(self, transport: Transport, iterations: int, sizes: list[int], seed: int,
                 duration: float, queue_depth: int = 8):
        self.transport = transport
        self.iterations = iterations
        self.sizes = sizes
        self.seed = seed
        self.duration = duration
        self.queue_depth = queue_depth
        self.caps = Capabilities.decode(transport.control_read(0x5d, 16))

    def mode(self, mode: int) -> None:
        self.transport.set_alternate(0)
        self.transport.control_write(0x5e, value=mode)
        self.transport.set_alternate(1)
        self.caps = Capabilities.decode(self.transport.control_read(0x5d, 16))
        if self.caps.mode != mode or self.caps.alternate != 1:
            raise StressError("Device did not commit the requested mode/alternate setting")

    def write(self, data: bytes) -> None:
        actual = self.transport.bulk_write(data)
        if actual != len(data):
            raise StressError(f"Short bulk OUT write: {actual}/{len(data)}")

    def stats(self) -> tuple[int, int, int, int]:
        raw = self.transport.control_read(0x5f, 16)
        if len(raw) != 16:
            raise StressError("Malformed device counters")
        return struct.unpack("<IIII", raw)

    def counters(self, out_bytes: int, in_bytes: int) -> dict[str, int]:
        actual_out, actual_in, out_packets, in_packets = self.stats()
        if (actual_out, actual_in) != (out_bytes & 0xffffffff, in_bytes & 0xffffffff):
            raise StressError(f"Device byte counters disagree: OUT/IN={actual_out}/{actual_in}, "
                              f"expected {out_bytes & 0xffffffff}/{in_bytes & 0xffffffff}")
        return dict(out_bytes=out_bytes, in_bytes=in_bytes,
                    device_out_packets=out_packets, device_in_packets=in_packets)

    def control(self) -> dict[str, int]:
        for iteration in range(self.iterations):
            for length in (0, 1, 63, 64, 65, 255, 512, 1024):
                data = pattern(self.seed + iteration + length, length)
                self.transport.control_write(0x5b, data)
                check_data(self.transport.control_read(0x5c, length), data, "control read-back")
                if 0 < length < self.caps.control_max:
                    check_data(self.transport.control_read(0x5c, length + 1), data,
                               "control short/ZLP termination")
        return {"iterations": self.iterations}

    def bulk(self) -> dict[str, int]:
        self.mode(0)
        out_bytes = in_bytes = 0
        packet = self.caps.packet_size
        for iteration in range(self.iterations):
            for size in self.sizes:
                data = pattern(self.seed + iteration + size, size)
                self.write(data)
                out_bytes += size
                length = ((size + packet - 1) // packet) * packet
                check_data(self.transport.bulk_read(length), bytes(length), "bulk source")
                in_bytes += length
        return self.counters(out_bytes, in_bytes)

    def loopback(self) -> dict[str, int]:
        self.mode(1)
        total = 0
        for iteration in range(self.iterations):
            for size in self.sizes:
                data = pattern(self.seed + iteration + size, size)
                for offset in range(0, size, self.caps.packet_size):
                    chunk = data[offset:offset + self.caps.packet_size]
                    self.write(chunk)
                    check_data(self.transport.bulk_read(len(chunk)), chunk, f"loopback {size}@{offset}")
                    total += len(chunk)
        return self.counters(total, total)

    def halt(self) -> dict[str, int]:
        self.mode(0)
        packet = self.caps.packet_size
        for endpoint in (OUT, IN):
            self.transport.halt(endpoint)
            if not self.transport.halted(endpoint):
                raise StressError(f"Endpoint {endpoint:#x} did not enter HALT")
            try:
                if endpoint == IN:
                    self.transport.bulk_read(packet)
                else:
                    self.transport.bulk_write(bytes(packet))
            except PipeHalted:
                pass
            else:
                raise StressError(f"Endpoint {endpoint:#x} did not STALL traffic")
            self.transport.clear_halt(endpoint)
            if self.transport.halted(endpoint):
                raise StressError(f"Endpoint {endpoint:#x} remained halted")
            if endpoint == IN:
                check_data(self.transport.bulk_read(packet), bytes(packet), "clear IN halt")
            else:
                self.write(pattern(self.seed, packet))
        self.transport.clear_halt(IN)
        check_data(self.transport.bulk_read(packet), bytes(packet), "clear non-halted IN")
        return {"endpoints_tested": 2}

    def alternate(self) -> dict[str, int]:
        self.mode(0)
        for _ in range(self.iterations):
            self.transport.set_alternate(0)
            if Capabilities.decode(self.transport.control_read(0x5d, 16)).alternate != 0:
                raise StressError("Alternate zero was not committed")
            self.transport.set_alternate(1)
            if Capabilities.decode(self.transport.control_read(0x5d, 16)).alternate != 1:
                raise StressError("Alternate one was not committed")
            self.write(bytes(self.caps.packet_size))
            check_data(self.transport.bulk_read(self.caps.packet_size),
                       bytes(self.caps.packet_size), "traffic after alternate change")
        return {"cycles": self.iterations}

    def duplex(self) -> dict[str, int]:
        self.mode(0)
        stop = threading.Event()
        length = self.caps.packet_size * 4

        def worker(input_direction: bool) -> int:
            total = 0
            try:
                for iteration in range(self.iterations):
                    if stop.is_set():
                        break
                    if input_direction:
                        check_data(self.transport.bulk_read(length), bytes(length), "concurrent bulk IN")
                    else:
                        self.write(pattern(self.seed + iteration, length))
                    total += length
            except StressError:
                stop.set()
                raise
            return total

        with ThreadPoolExecutor(max_workers=2) as pool:
            writer = pool.submit(worker, False)
            reader = pool.submit(worker, True)
            try:
                out_bytes, in_bytes = writer.result(), reader.result()
            finally:
                stop.set()
        return self.counters(out_bytes, in_bytes)

    def soak(self) -> dict[str, int | float]:
        self.mode(1)
        start = time.monotonic()
        total = iterations = 0
        while time.monotonic() - start < self.duration:
            data = pattern(self.seed + iterations, self.caps.packet_size)
            self.write(data)
            check_data(self.transport.bulk_read(len(data)), data, "soak loopback")
            total += len(data)
            iterations += 1
        if iterations == 0:
            raise StressError("Soak did not execute any transfers")
        elapsed = time.monotonic() - start
        return dict(self.counters(total, total), iterations=iterations, elapsed_seconds=elapsed,
                    aggregate_mib_per_second=2 * total / elapsed / (1024 * 1024))

    def chapter9(self) -> dict[str, int]:
        checks = 0

        def read(request_type: int, request: int, value: int, index: int, length: int) -> bytes:
            nonlocal checks
            checks += 1
            return self.transport.standard_read(request_type, request, value, index, length)

        for _ in range(self.iterations):
            device = read(0x80, 6, 0x100, 0, 18)
            if len(device) != 18 or device[:2] != b"\x12\x01" or device[7] != 64 or device[17] != 1:
                raise StressError("Invalid device descriptor")
            for length in (1, 8, 18, 64):
                check_data(read(0x80, 6, 0x100, 0, length), device[:length],
                           "truncated device descriptor")
            header = read(0x80, 6, 0x200, 0, 9)
            tree = read(0x80, 6, 0x200, 0, 255)
            if (len(header) != 9 or header[:2] != b"\x09\x02"
                    or len(tree) != 41 or int.from_bytes(header[2:4], "little") != len(tree)
                    or tree[:9] != header or tree[4:6] != b"\x01\x01"
                    or tree[9:18] != bytes([9, 4, 0, 0, 0, 255, 0, 0, 1])
                    or tree[18:27] != bytes([9, 4, 0, 1, 2, 255, 0, 0, 1])):
                raise StressError("Invalid configuration/alternate descriptor tree")
            for offset, endpoint in ((27, OUT), (34, IN)):
                expected = bytes([7, 5, endpoint, 2]) + struct.pack("<H", self.caps.packet_size) + b"\0"
                check_data(tree[offset:offset + 7], expected, "bulk endpoint descriptor")
            check_data(read(0x80, 8, 0, 0, 1), b"\x01", "GET_CONFIGURATION")
            status = read(0x80, 0, 0, 0, 2)
            check_data(status, bytes([int(bool(header[7] & 0x40)), 0]), "device GET_STATUS")
            for recipient, index in ((0x81, 0), (0x82, 0), (0x82, 0x80)):
                check_data(read(recipient, 0, 0, index, 2), b"\0\0", "GET_STATUS")
            languages = read(0x80, 6, 0x300, 0, 255)
            check_data(languages, b"\x04\x03\x09\x04", "language descriptor")
            text = read(0x80, 6, 0x301, 0x409, 255)
            expected_text = "Caliptra USB stress".encode("utf-16-le")
            check_data(text, bytes([len(expected_text) + 2, 3]) + expected_text, "interface string")
            if self.caps.speed == 2:
                qualifier = read(0x80, 6, 0x600, 0, 10)
                check_data(qualifier, b"\x0a\x06\x00\x02\x00\x00\x00\x40\x01\x00", "device qualifier")
                other = read(0x80, 6, 0x700, 0, 255)
                expected_other = bytearray(tree)
                expected_other[1] = 7
                for offset in (31, 38):
                    expected_other[offset:offset + 2] = struct.pack("<H", 64)
                check_data(other, bytes(expected_other), "other-speed configuration")
            for alternate in (0, 1):
                self.transport.set_alternate(alternate)
                check_data(read(0x81, 10, 0, 0, 1), bytes([alternate]), "GET_INTERFACE")
            invalid_reads = ((0x80, 6, 0xff00, 0, 8), (0x80, 6, 0x101, 0, 18),
                             (0x80, 6, 0x363, 0x409, 8))
            for arguments in invalid_reads:
                try:
                    read(*arguments)
                except PipeHalted:
                    pass
                else:
                    raise StressError(f"Invalid standard request did not STALL: {arguments}")
                check_data(read(0x80, 8, 0, 0, 1), b"\x01", "EP0 recovery after STALL")
        self.loopback()
        return {"iterations": self.iterations, "standard_read_attempts": checks}

    def queued_bulk(self) -> dict[str, int]:
        from usb_stress_advanced import Request
        self.mode(0)
        out_bytes = in_bytes = 0
        for iteration in range(self.iterations):
            for size in self.sizes:
                read_length = ((size + self.caps.packet_size - 1) // self.caps.packet_size) * self.caps.packet_size
                requests = []
                for index in range(self.queue_depth):
                    requests.extend((Request(OUT, pattern(self.seed + iteration + index, size)),
                                     Request(IN, read_length)))
                results = self.transport.queued(requests)
                self._completed(requests, results)
                out_bytes += size * self.queue_depth
                in_bytes += read_length * self.queue_depth
        return dict(self.counters(out_bytes, in_bytes), queue_depth_per_direction=self.queue_depth)

    @staticmethod
    def _completed(requests: list[Request], results: list[Completion]) -> None:
        import usb1
        if len(results) != len(requests):
            raise StressError("Async completion count does not match submissions")
        for request, result in zip(requests, results):
            length = request.payload if isinstance(request.payload, int) else len(request.payload)
            if result.status != usb1.TRANSFER_COMPLETED or result.actual_length != length:
                raise StressError(f"Async transfer status/length: {result.status}/{result.actual_length}, "
                                  f"expected COMPLETED/{length}")
            if request.endpoint == IN and request.control_request is None:
                check_data(result.data, bytes(length), "queued bulk source")

    def queued_control(self) -> dict[str, int]:
        from usb_stress_advanced import Request
        self.mode(0)
        data = pattern(self.seed, self.caps.control_max)
        self.transport.control_write(0x5b, data)
        lengths = (1, 63, 64, 65, 512, 1024)
        total = 0
        for _ in range(self.iterations):
            requests = [Request(IN, lengths[index % len(lengths)], 0x5c)
                        for index in range(self.queue_depth)]
            results = self.transport.queued(requests)
            self._completed(requests, results)
            for result in results:
                check_data(result.data, data[:result.actual_length], "queued control read-back")
                total += result.actual_length
        return {"transfers": self.iterations * self.queue_depth, "in_bytes": total,
                "queue_depth": self.queue_depth}

    def cancel(self) -> dict[str, int]:
        from usb_stress_advanced import Request
        import usb1
        cancelled = 0
        for _ in range(self.iterations):
            for endpoint in (IN, OUT):
                for depth in (1, self.queue_depth):
                    self.mode(1)
                    packet = pattern(self.seed, self.caps.packet_size)
                    requests = [Request(endpoint, self.caps.packet_size if endpoint == IN else packet)
                                for _ in range(depth)]
                    # Prime after the async handle selects alternate 1 and resets its pipes.
                    results = self.transport.queued(requests, cancel=True,
                                                    prime=packet if endpoint == OUT else None)
                    if len(results) != depth or any(
                            result.status != usb1.TRANSFER_CANCELLED or result.actual_length != 0
                            for result in results):
                        raise StressError("NAK-blocked transfers did not complete as CANCELLED/zero bytes")
                    cancelled += depth
                    if endpoint == OUT:
                        self.counters(len(packet), 0)
                    else:
                        self.counters(0, 0)
                    self.mode(1)
                    self.write(packet)
                    check_data(self.transport.bulk_read(len(packet)), packet, "loopback after cancellation")
        return {"cancelled_transfers": cancelled, "queue_depth": self.queue_depth,
                "directions_tested": 2}

    def port_cycle(self) -> dict[str, int | str]:
        for iteration in range(self.iterations):
            self.mode(1)
            marker = pattern(self.seed + iteration, 25)
            self.transport.control_write(0x5b, marker)
            check_data(self.transport.control_read(0x5c, len(marker)), marker, "pre-cycle marker")
            self.transport.port_cycle()
            caps = Capabilities.decode(self.transport.control_read(0x5d, 16))
            if caps.mode != 0 or caps.speed != self.caps.speed:
                raise StressError("Port cycle did not restore the source/sink session and negotiated speed")
            # Drivers can restore alternate 1, but SET_CONFIGURATION does not clear this storage.
            check_data(self.transport.control_read(0x5c, len(marker)), b"", "reset-only stored marker")
            self.transport.control_write(0x5b, marker)
            check_data(self.transport.control_read(0x5c, len(marker)), marker, "post-cycle control")
            self.mode(1)
            packet = pattern(self.seed + iteration, self.caps.packet_size)
            self.write(packet)
            check_data(self.transport.bulk_read(len(packet)), packet, "post-cycle loopback")
            self.counters(len(packet), len(packet))
        return {"cycles": self.iterations, "mechanism": "native UsbK_ResetDevice port cycle",
                "isolated_bus_reset": "not tested"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vendor-id", type=lambda text: int(text, 0), default=0x0424)
    parser.add_argument("--product-id", type=lambda text: int(text, 0), default=0x0007)
    parser.add_argument("--iterations", type=int, default=16)
    parser.add_argument("--sizes", default="1,63,64,65,511,512,513,4096,65536")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--duration", type=float, default=10)
    parser.add_argument("--timeout-ms", type=int, default=5000)
    parser.add_argument("--discovery-timeout", type=float, default=15)
    parser.add_argument("--tests", default=",".join(TESTS),
                        help="Comma-separated cases: " + ",".join(SUPPORTED_TESTS))
    parser.add_argument("--queue-depth", type=int, default=8,
                        help="Outstanding requests per bulk direction or EP0 queue (2..64)")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    try:
        sizes = [int(value) for value in args.sizes.split(",")]
    except ValueError:
        parser.error("--sizes must contain comma-separated integers")
    tests = args.tests.split(",")
    if not tests or any(test not in SUPPORTED_TESTS for test in tests) or len(set(tests)) != len(tests):
        parser.error("--tests must contain unique supported test names: " + ",".join(SUPPORTED_TESTS))
    if not 2 <= args.queue_depth <= 64:
        parser.error("--queue-depth must be between 2 and 64")
    if not sizes or any(size < 1 or size > 1024 * 1024 for size in sizes):
        parser.error("--sizes entries must be between 1 and 1048576")
    if (args.iterations < 1 or not math.isfinite(args.duration) or args.duration <= 0
            or args.timeout_ms < 1 or not math.isfinite(args.discovery_timeout)
            or args.discovery_timeout <= 0):
        parser.error("iterations and all timeout/duration values must be positive")
    if not 0 <= args.vendor_id <= 0xffff or not 0 <= args.product_id <= 0xffff:
        parser.error("USB IDs must be 16-bit values")
    now = datetime.now(timezone.utc)
    report_path = args.report or Path(__file__).parent / "results" / f"{now:%Y%m%d-%H%M%S-%f}.json"
    if report_path.exists():
        parser.error(f"Report already exists: {report_path}")
    report: dict = {
        "schema_version": 1, "started_utc": now.isoformat(),
        "parameters": dict(vendor_id=args.vendor_id, product_id=args.product_id,
                           iterations=args.iterations, sizes=sizes, seed=args.seed, duration=args.duration,
                           queue_depth=args.queue_depth),
        "tests": [], "overall": "FAIL",
        "unsupported_coverage": ["Linux kernel scatter-gather/pre-mapped DMA",
                                 "isolated device bus reset (port cycle is separate)",
                                 "selective unlink within a running queue",
                                 "raw Chapter 9 requests intercepted/rewritten by the OS driver",
                                 "interrupt/isochronous and suspend/remote wakeup"],
    }
    transport = None
    result = 1
    try:
        transport = PyUsbTransport.open(args.vendor_id, args.product_id,
                                        args.discovery_timeout, args.timeout_ms)
        suite = Suite(transport, args.iterations, sizes, args.seed, args.duration, args.queue_depth)
        report["capabilities"] = asdict(suite.caps)
        print(f"CST1 device: {'HS' if suite.caps.speed == 2 else 'FS'}, packet={suite.caps.packet_size}")
        for index, name in enumerate(tests):
            started = time.monotonic()
            try:
                details = getattr(suite, name)()
            except (StressError, ImportError) as error:
                report["tests"].append(dict(name=name, status="FAIL",
                                            elapsed_seconds=time.monotonic() - started, error=str(error)))
                report["tests"].extend(dict(name=remaining, status="NOT_RUN") for remaining in tests[index + 1:])
                raise
            report["tests"].append(dict(name=name, status="PASS",
                                        elapsed_seconds=time.monotonic() - started, details=details))
            print(f"PASS {name}: {details}", flush=True)
        report["overall"] = "PASS"
        result = 0
    except (StressError, ImportError) as error:
        report["error"] = str(error)
        print(f"USB_STRESS_FAILED: {error}", file=sys.stderr)
    except KeyboardInterrupt:
        report["error"] = "interrupted"
        result = 130
    finally:
        if transport is not None:
            try:
                transport.close()
            except StressError as error:
                report["overall"] = "FAIL"
                report["cleanup_error"] = str(error)
                print(f"USB cleanup failed: {error}", file=sys.stderr)
                result = 1
        try:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            with report_path.open("x", encoding="utf-8") as output:
                json.dump(report, output, indent=2)
                output.write("\n")
        except OSError as error:
            print(f"Could not write result report: {error}", file=sys.stderr)
            result = 1
        else:
            print(f"Report: {report_path}")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
