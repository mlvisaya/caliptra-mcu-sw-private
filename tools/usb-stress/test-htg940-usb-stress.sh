#!/usr/bin/env bash
# Licensed under the Apache-2.0 license
set -euo pipefail
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd -- "$script_dir/../.." && pwd)"
helper='/mnt/c/Users/marcovisaya/OneDrive - Microsoft/Desktop/htg940/marco'
console_dir=""
python=""
output=""
program=false
duration=10
iterations=4
sizes="1,63,64,65,511,512,513,4096,65536"
tests="control,bulk,loopback,halt,alternate,duplex,soak"
queue_depth=8
port=COM8
usage() {
    echo "Usage: $0 [--program] [--helper-dir PATH] [--console-dir PATH] [--python PATH]"
    echo "          [--output-bitstream PATH] [--port COM8] [--duration N] [--iterations N]"
    echo "          [--sizes LIST] [--tests LIST] [--queue-depth N]"
    echo "Default: build the standalone stress ROM only; --program patches only MCU ROM and runs HTG tests."
}
while (( $# )); do
    case "$1" in
        --program) program=true; shift ;;
        --helper-dir|--console-dir|--python|--output-bitstream|--port|--duration|--iterations|--sizes|--tests|--queue-depth)
            (( $# >= 2 )) || { echo "ERROR: $1 requires a value" >&2; exit 2; }
            case "$1" in
                --helper-dir) helper="$2" ;; --console-dir) console_dir="$2" ;;
                --python) python="$2" ;; --output-bitstream) output="$2" ;;
                --port) port="$2" ;; --duration) duration="$2" ;; --iterations) iterations="$2" ;;
                --sizes) sizes="$2" ;; --tests) tests="$2" ;; --queue-depth) queue_depth="$2" ;;
            esac
            shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "ERROR: Unknown argument $1" >&2; exit 2 ;;
    esac
done
[[ "$port" =~ ^COM[0-9]+$ && "$duration" =~ ^[1-9][0-9]*$ && "$iterations" =~ ^[1-9][0-9]*$ &&
   "$queue_depth" =~ ^([2-9]|[1-5][0-9]|6[0-4])$ ]] ||
    { echo "ERROR: Invalid port/duration/iterations" >&2; exit 2; }
cd "$repo"
export CALIPTRA_HW_REV=latest CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-4}"
cargo xtask rom-build --platform fpga --features test-lpcip-usb-stress
rom="$repo/target/riscv32imc-unknown-none-elf/release/latest-caliptra-mcu-rom-fpga-test-lpcip-usb-stress.bin"
[[ -s "$rom" ]] || { echo "ERROR: Missing stress ROM $rom" >&2; exit 1; }
echo "Stress ROM: $rom"
if [[ "$program" == false ]]; then exit 0; fi
helper="$(realpath -- "$helper")"
console_dir="${console_dir:-$helper/htg940-fpga-test-bundle-working/usb-recovery-python}"
if [[ -z "$python" ]]; then
    windows_python="$(py.exe -3 -c 'import sys; print(sys.executable)' | tr -d '\r')"
    python="$(wslpath -u "$windows_python")"
fi
base="$helper/htg940_board_top_forced_ulpi.bit"
mmi="$helper/htg940_board_top_forced_ulpi.mmi"
probes="$helper/htg940_usb_dual_ila_forced_ulpi.ltx"
updater="$helper/htg940_update_roms.py"
updatemem='/mnt/c/AMDDesignTools/2025.2/Vivado/bin/updatemem.bat'
for input in "$python" "$base" "$mmi" "$probes" "$updater" "$updatemem" "$helper/program-htg940.sh"; do
    [[ -s "$input" ]] || { echo "ERROR: Missing input $input" >&2; exit 1; }
done
"$python" -c 'import sys, serial, usb.core, libusb_package; s = serial.Serial(sys.argv[1], 115200, timeout=1); s.close(); print("USB stress preflight passed: " + sys.argv[1])' "$port"
output="${output:-$helper/htg940-usb-stress-$(date -u +%Y%m%d-%H%M%S).bit}"
output="$(realpath -m -- "$output")"
python3 "$updater" --bit "$base" --mmi "$mmi" --mcu-rom "$rom" --out "$output" --dry-run
"$python" "$(wslpath -w "$updater")" --bit "$(wslpath -w "$base")" \
    --mmi "$(wslpath -w "$mmi")" --mcu-rom "$(wslpath -w "$rom")" \
    --updatemem "$(wslpath -w "$updatemem")" --out "$(wslpath -w "$output")"
bash "$helper/program-htg940.sh" "$output" "$probes" '*'
"$python" "$(wslpath -w "$script_dir/run_htg940_stress.py")" \
    --console-dir "$(wslpath -w "$console_dir")" --port "$port" \
    --log-prefix "$(wslpath -w "${output%.bit}")" --duration "$duration" \
    --iterations "$iterations" --sizes "$sizes" --tests "$tests" --queue-depth "$queue_depth"
