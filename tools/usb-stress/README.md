# Portable Device 0 USB stress test

This is a latest/2.2-only, standalone MCU test-ROM personality with a Python
host for Windows or Linux. It is inspired by Linux `usbtest` and TinyUSB's
device-side source/sink protocol, not a port of the Linux kernel driver or a
claim of full Linux/Microsoft USBStress coverage.

The existing OCP recovery ROMs are unchanged. The stress image does not
provision OTP, authenticate/download firmware, or perform Core/runtime
handoff. It stays in the USB service loop. Only this lab image bypasses the
normal ROM boot flow; it must not be used as production firmware.

## Build

```bash
CALIPTRA_HW_REV=latest cargo xtask rom-build --platform fpga \
  --features test-lpcip-usb-stress
```

The full 128-KiB image, including its digest, is:

```text
target/riscv32imc-unknown-none-elf/release/latest-caliptra-mcu-rom-fpga-test-lpcip-usb-stress.bin
```

The stress feature is rejected on 2.1 and cannot be combined with the
enumeration or OCP-recovery personalities. For emulator testing, select the
same feature with `--platform emulator`.

## Host setup

Use Python 3.10 or newer:

```bash
python -m pip install -r tools/usb-stress/requirements.txt
```

On Windows, install WinUSB or libusbK for the intended Device 0 with Zadig.
The optional `port_cycle` test requires **libusbK**, including its native DLL
(installed by Zadig). Do not replace the hub, host-controller, or UART driver.
The FPGA
test identity is the existing lab `0424:0007`, not a production VID/PID
allocation. No Microsoft/MUTT or Gadget-Zero identity is impersonated.

The host checks the vendor interface, bulk descriptors, and the `CST1`
capability handshake before any bulk traffic. An ordinary OCP recovery
device is rejected. Do not run the recovery GUI or another USB client
concurrently. One application owns the interface; duplex testing uses two
threads in that same application.

```bash
python tools/usb-stress/usb_stress.py \
  --iterations 16 --duration 60 --report stress-results.json
```

Results are written even on transfer/test failure. Existing reports are not
overwritten. Default reports go into the ignored `results/` directory.
The capability block records the initial negotiated state; individual tests
explicitly select their source/sink or loopback mode.

The original seven groups remain the default. To include the new portable
queueing, cancellation, Chapter 9 subset, and Windows/libusbK port-cycle tests:

```bash
python tools/usb-stress/usb_stress.py \
  --tests control,bulk,loopback,halt,alternate,duplex,soak,chapter9,queued_bulk,queued_control,cancel,port_cycle \
  --iterations 2 --queue-depth 8 --duration 10 --report expanded-results.json
```

Omit `port_cycle` when using WinUSB or Linux. A requested unsupported operation
fails explicitly; it is not silently skipped. The asynchronous cases use
`libusb1` (`usb1`) rather than pretending synchronous worker threads are a
deep transfer queue. Queue depth is bounded to 2..64.

## HTG-940 automation

From WSL, build without touching hardware:

```bash
bash tools/usb-stress/test-htg940-usb-stress.sh
```

Build, repack, program, capture UART, and run a bounded Windows test:

```bash
bash tools/usb-stress/test-htg940-usb-stress.sh \
  --program --port COM8 --iterations 4 --duration 10
```

The wrapper uses the existing helper directory, forced-ULPI BIT/MMI and LTX,
and the Windows interpreter selected by `py -3`. `--helper-dir`,
`--console-dir`, `--python`, and `--output-bitstream` override those defaults.
It checks dependencies and COM-port availability before programming.
`--tests` and `--queue-depth` are forwarded to the host, so the expanded list
above can also be used with this wrapper.

Only the MCU ROM is patched into the base image; Core ROM, flash and OTP
contents are preserved. This test does not need FMC/runtime or SoC-manifest
images because it does not boot Core firmware. Programming is volatile JTAG,
not persistent configuration-flash programming.

The wrapper retains `.bit.json` repacking provenance, `.uart.log`,
`.host.log`, and `.results.json` beside the generated bitstream. It stops
only its own console/tester processes and does not reset or replay the
device after a test failure. The standalone image does not enter the normal
ROM watchdog/boot setup; normal recovery watchdog policy is unchanged.

To return to OCP recovery, rebuild and program the normal `htg940` or
`test-lpcip-usb-ocp-recovery` image using the existing
[bundle utilities](../fpga-bundle/commands.txt).

## Device contract

### Experimental HTG dual-MCU image

The colleague `htg940_dual_mcu_shared_usb` implementation adds a second MCU/MCI
but retains one USB hub/PHY. Do not use the single-core forced-ULPI BIT/MMI with
these secondary-ROM instructions.

- MCU0 uses the existing `test-lpcip-usb-stress` ROM, USB DEV0 and lab PID
  `0424:0007`. It alone initializes the shared hub, PHY and OCP path disable.
- MCU1 uses `test-lpcip-usb-stress-mcu1`, linked at reset vector `0xB0060000`
  with MCI1 at `0xA9000000` and private SRAM at `0xA9C00000`. Its USB CSR and
  packet SRAM windows are `0xA4400000` and `0xA4500000`. Lab PID is `0424:0008`.
  This is a test identity, not a production VID/PID allocation.
- MCU1 waits up to 3,600,000,000 cycles for MCU0's hub ENABLE/DCON, then uses
  only its device CSR/SRAM. It does not initialize or disconnect the common PHY
  or touch shared recovery CSRs. Both use polling, not USB interrupt routing.
- Neither ROM boots Core firmware, downloads recovery payloads or provisions OTP.
  The base bitstream's Core ROM, OTP and firmware flash are preserved.

Extract the supplied colleague package into a new Windows-accessible folder.
The dual script accepts a package root containing `fpga/base`, the matching
`fpga/htg940_board_top.mmi`, `fpga/htg940_usb_dual_ila.ltx`, `tools` and `host`.
The existing Windows `program-htg940.sh` helper must be in its parent directory.
Check the handoff's checksums/provenance before use.

```bash
# Build both 128-KiB ROMs and validate both MMI instances; do not program:
bash tools/usb-stress/test-htg940-dual-usb-stress.sh --package-dir /mnt/c/path/package
# Patch only both MCU ROMs, volatile JTAG program, reset once via COM8 and test:
bash tools/usb-stress/test-htg940-dual-usb-stress.sh --package-dir /mnt/c/path/package --program
```

Final ROMs are staged at `target/htg940-dual-usb-stress/mcu0_rom.bin` and
`mcu1_rom.bin`. BIT/provenance, one UART log and separate host/JSON reports
remain in the package folder. Device 1 needs its own Windows WinUSB/libusbK
driver installation for PID `0008`; replacing Device 0's driver does not
install it automatically. Never replace the hub or COM8 driver.

`run_htg940_dual_stress.py` runs two independent host processes concurrently
with one owned UART console. Its default 11 groups omit `port_cycle`, avoiding
an intentional connection change while measuring shared-USB traffic. It
requires explicit per-device passing reports and never resets/retries a failed
device. A pass establishes only the requested workload; supplied RTL timing
closure, authenticated recovery, and USB compliance remain separate.
Use its `--no-restart` option to test already-running ROMs while merely
monitoring UART. Dual discovery allows 60 seconds for Windows to publish both
interfaces after a new device identity appears.

On the supplied November 16 dual-MCU implementation, both devices passed all
11 default groups concurrently at HS/512-byte packets, queue depth eight and
two iterations. Each passed 36 cancellation checks and 16 queued EP0 transfers.
A separate simultaneous 90-second loopback soak passed: MCU0 transferred
122,487,808 bytes in each direction and MCU1 122,382,848 bytes in each direction,
about 2.596 and 2.594 MiB/s aggregate IN+OUT respectively. These are Python-host
measurements, not line-rate claims. The first run's secondary discovery timed
out before Windows exposed that interface; a subsequent read-only probe
confirmed both CST1 devices and the passing runs did not reset the board.

One vendor interface uses alternate 0 with no data endpoints and alternate
1 with bulk OUT `0x01` and IN `0x81`. EP0 remains 64 bytes. Bulk maximum
packet size is 64 at full speed and 512 at high speed. The controller uses
its high-speed descriptor layout at either negotiated speed.

The first 1536 bytes of Device 0 packet SRAM contain the descriptor table,
EP0 buffers, and one 512-byte buffer in each bulk direction. The driver
supports backpressure: an enabled endpoint with no buffer NAKs rather than
being disabled. Loopback holds the next OUT packet until the previous IN
reply completes. It does not promise line-rate throughput.

| EP0 request               | Meaning                                                           |
| ------------------------- | ----------------------------------------------------------------- |
| `0x40/0x5b`             | Write up to 1024 bytes of persistent control-test data            |
| `0xc0/0x5c`             | Read back the last completed control write                        |
| `0xc0/0x5d`             | Read 16-byte `CST1` capabilities                                |
| `0x40/0x5e`, wValue 0/1 | Select source/sink or loopback and reset counters                 |
| `0xc0/0x5f`             | Read OUT bytes, IN bytes, OUT packets, IN packets as four LE u32s |

Capability layout is `<4sBBBBHHI`: magic, version, mode, alternate, speed
(1=FS, 2=HS), packet size, control maximum, and feature bits.
Counters wrap modulo 2^32; the host compares byte accounting modulo 2^32.

Source/sink mode discards OUT data and supplies zero-filled IN packets.
Source reads are rounded to packet boundaries to avoid mistaking an
intentional infinite source for a short-message protocol. Loopback mode
echoes data exactly, including short packets; host messages larger than one
packet are explicitly chunked so a synchronous writer cannot deadlock the
finite device buffer.

HALT/clear-halt and alternate-setting requests are supported. Clear-halt on
a non-halted endpoint resets DATA0 without discarding an armed transfer.
Control writes commit only after their status stage; multi-packet control
transfers retain the data toggle and handle short-response ZLP termination.

## Implemented host tests

- `control`: zero-length, short and multi-packet write/read-back, including
  short-response/ZLP termination.
- `bulk`: varying-size OUT sink and packet-aligned zero-source IN traffic.
- `loopback`: seeded data integrity across packet and buffer boundaries.
- `halt`: actual STALL verification, clear-halt, and non-halted toggle reset.
- `alternate`: alternate 0/1 transitions followed by valid bulk traffic.
- `duplex`: one concurrent reader and writer, with exact byte accounting.
- `soak`: duration-bounded loopback with data checking and throughput totals.
- `chapter9`: a configured-state subset covering truncated device descriptors,
  configuration/alternate/endpoint descriptors, status, configuration and
  interface queries, strings, high-speed qualifier/other-speed descriptors,
  invalid descriptor STALLs, and subsequent EP0/bulk recovery. This is not a
  full compliance suite. Windows can intercept standard requests or rewrite
  their interface index; invalid-interface/endpoint requests are not claimed
  as device-side negative coverage.
- `queued_bulk`: fixed/varying-size source/sink batches with `--queue-depth`
  outstanding requests **per direction** before event dispatch; checks every
  completion status/length, zero-source data and device byte counters.
- `queued_control`: queued EP0 read-back of known seeded data at control packet
  boundaries. These are multiple host requests; EP0 still serializes on wire.
- `cancel`: deliberately NAK-blocked single and queued IN/OUT requests, then
  actual asynchronous cancellation. Every request must report CANCELLED with
  zero transferred bytes; a timeout or already-completed request fails. OUT
  blocking uses the device's occupied loopback buffer. Device counters are
  checked, then alternate/mode reinitialization flushes pending echo data
  before validating new loopback traffic. This is whole-queue cancellation,
  not selective unlink or a test of preserving traffic without pipe reset.
- `port_cycle`: native Windows `UsbK_ResetDevice`, not PyUSB `reset()`.
  Verifies a seeded control marker is cleared by firmware session reset,
  source/sink mode and speed recover, and new control/loopback traffic works.
  Windows may restore alternate 1 during re-enumeration. Port cycling is
  distinct from isolated bus reset, VBUS power cycling, MCU reboot, or
  Device Manager disable/enable.

`--tests`, `--sizes`, `--iterations`, `--duration`, and `--seed` select
workloads. The first failure stops the suite; remaining tests are `NOT_RUN`.
Unsupported requested test names fail instead of silently passing.

Not implemented: selective unlink within a running queue, Linux kernel
scatter-gather/pre-mapped DMA, ISO/interrupt stress, suspend/remote wakeup,
and isolated bus-reset testing. Reports explicitly list these limits.
Async handles are released only after completion/cancellation callbacks are
drained. Each batch selects alternate 1 when taking ownership, so throughput
includes handle/pipe setup and is not a persistent-queue performance benchmark.
Stock Linux `usbtest` use also requires a suitable driver ID/capability
binding; adding our VID/PID through generic control-only matching is not a
promise of full kernel-test compatibility.

## Local validation

```bash
CALIPTRA_HW_REV=latest cargo test -p caliptra-mcu-usb-common \
  --features test-stress --lib
CALIPTRA_HW_REV=latest cargo test -p caliptra-mcu-tests-integration \
  --lib usb::usb_stress_tests
python3 -m unittest discover -s tools/usb-stress/tests -v
python3 -m unittest discover -s tools/fpga-bundle/tests -v
```

The ROM-level emulator test executes the actual firmware at full and high
speed, including short loopback, multi-packet control, halt/toggle handling
and alternate settings. Python fault-injection tests verify corruption,
short writes, counter discrepancies, and expected-STALL classification.

## HTG-940 validation

The standalone stress ROM passed all seven host test groups on HTG-940
through Windows WinUSB at high speed with 512-byte bulk packets. A separate
90-second, data-checked loopback soak transferred 129,617,920 bytes in each
direction (253,160 packets per direction), with 2.747 MiB/s aggregate IN+OUT
throughput. This is a measured Python-host result, not a line-rate claim or
full Linux `usbtest`/Microsoft MUTT qualification.

The expanded 12-group suite also passed on HTG-940 with Windows/libusbK,
high speed, two iterations and queue depth eight: 16 queued EP0 completions,
36 cancelled IN/OUT transfers, and two native port cycles with verified
post-cycle data integrity. The Chapter 9 negative cases exposed a stress-only
SETUP-hold release bug; the corrected MCU ROM also passes the full-/high-speed
emulator STALL-recovery regression. No OCP personality behavior was changed.

Programming this image leaves the board in stress mode, not OCP recovery
mode. Reprogram the recovery image before running the OCP recovery tools.
