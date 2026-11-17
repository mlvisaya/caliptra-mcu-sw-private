#!/usr/bin/env bash
# Licensed under the Apache-2.0 license
set -euo pipefail
repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
package=""
program=false
while (( $# )); do
    case "$1" in
        --package-dir)
            (( $# >= 2 )) || { echo "ERROR: --package-dir requires a path" >&2; exit 2; }
            package="$2"; shift 2 ;;
        --program) program=true; shift ;;
        *) echo "Usage: $0 --package-dir EXTRACTED_PACKAGE [--program]" >&2; exit 2 ;;
    esac
done
[[ -n "$package" ]] || { echo "ERROR: --package-dir required" >&2; exit 2; }
package="$(realpath -- "$package")"
cd "$repo"
export CALIPTRA_HW_REV=latest CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-4}"
cargo xtask rom-build --platform fpga --features test-lpcip-usb-stress
cargo xtask rom-build --platform fpga --features test-lpcip-usb-stress-mcu1
out="$repo/target/htg940-dual-usb-stress"
mkdir -p "$out"
cp target/riscv32imc-unknown-none-elf/release/latest-caliptra-mcu-rom-fpga-test-lpcip-usb-stress.bin "$out/mcu0_rom.bin"
cp target/riscv32imc-unknown-none-elf/release/latest-caliptra-mcu-rom-fpga-test-lpcip-usb-stress-mcu1.bin "$out/mcu1_rom.bin"
python3 "$package/tools/htg940_update_roms.py" --bit "$package/fpga/base/htg940_dual_mcu_core_compat.bit" \
    --mmi "$package/fpga/htg940_board_top.mmi" --mcu-rom "$out/mcu0_rom.bin" \
    --mcu1-rom "$out/mcu1_rom.bin" --out "$package/dual-stress-dry-run.bit" --dry-run
[[ "$program" == true ]] || exit 0
python="$(wslpath -u "$(py.exe -3 -c 'import sys; print(sys.executable)' | tr -d '\r')")"
"$python" -c 'import serial, usb.core, libusb_package, usb1; s=serial.Serial("COM8",115200,timeout=1); s.close()'
prefix="$package/dual-usb-stress-$(date -u +%Y%m%d-%H%M%S)"
"$python" "$(wslpath -w "$package/tools/htg940_update_roms.py")" \
    --bit "$(wslpath -w "$package/fpga/base/htg940_dual_mcu_core_compat.bit")" \
    --mmi "$(wslpath -w "$package/fpga/htg940_board_top.mmi")" \
    --mcu-rom "$(wslpath -w "$out/mcu0_rom.bin")" --mcu1-rom "$(wslpath -w "$out/mcu1_rom.bin")" \
    --updatemem 'C:\AMDDesignTools\2025.2\Vivado\bin\updatemem.bat' --out "$(wslpath -w "$prefix.bit")"
helper="$(dirname -- "$package")"
bash "$helper/program-htg940.sh" "$prefix.bit" "$package/fpga/htg940_usb_dual_ila.ltx" '*'
"$python" "$(wslpath -w "$repo/tools/usb-stress/run_htg940_dual_stress.py")" \
    --console-dir "$(wslpath -w "$package/host")" --log-prefix "$(wslpath -w "$prefix")"
