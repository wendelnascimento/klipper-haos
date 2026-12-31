#!/usr/bin/env bash
# =============================================================================
# Run [khaos_screen] in the real Klipper of the image, without hardware.
#
#   tests/profile/check-screen.sh <image> <display-firmware-dir>
#
# Klipper's batch mode writes the messages for the mainboard to a file.
# decode_screen.py takes the screen commands out of it and draws them on the
# simulated screen of the unit tests. This proves that the module loads, that
# its frames fit the firmware's messages and that a page is drawn. It does NOT
# prove how the real screen shows them.
# =============================================================================
set -euo pipefail
export MSYS_NO_PATHCONV=1

IMAGE="${1:-klipper-haos:test}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
FW_DIR="${2:-${ROOT}/firmware/out/ender3-v3-se-display}"
PROFILES="${ROOT}/klipper/rootfs/usr/share/klipper-haos/profiles"

[[ -f "${FW_DIR}/klipper.dict" ]] || {
    echo "Missing ${FW_DIR}/klipper.dict - run tools/build-firmware.sh ender3-v3-se-display first" >&2
    exit 1
}
FW_DIR="$(cd "${FW_DIR}" && pwd)"

host_path() {
    if command -v cygpath > /dev/null 2>&1; then cygpath -w "$1"; else echo "$1"; fi
}

docker run --rm --entrypoint sh \
    -v "$(host_path "${PROFILES}"):/profiles:ro" \
    -v "$(host_path "${FW_DIR}"):/fw:ro" \
    -v "$(host_path "${ROOT}/tests"):/tests:ro" \
    "${IMAGE}" -c '
        set -e
        mkdir -p /config /tmp/gcodes
        cp -r /profiles /config/profiles
        printf "G28\n" > "/tmp/gcodes/Test part.gcode"
        cat > /config/printer.cfg <<EOF
[include /opt/mainsail-config/client.cfg]
[virtual_sdcard]
path: /tmp/gcodes
[include profiles/ender3-v3-se/printer.cfg]
[include profiles/ender3-v3-se/screen.cfg]
[mcu]
serial: /dev/null
EOF
        if [ -f /tests/profile/main-ender3-v3-se.cfg ]; then
            { echo; cat /tests/profile/main-ender3-v3-se.cfg; } >> /config/printer.cfg
        fi
        # Batch mode ends with its input: keep that open until the page is drawn
        mkfifo /tmp/input
        (sleep 6; echo M115) > /tmp/input &
        /opt/venv/klippy/bin/python /opt/klipper/klippy/klippy.py /config/printer.cfg \
            -i /tmp/input -o /tmp/output -d /fw/klipper.dict -l /tmp/klippy.log \
            || { tail -n 40 /tmp/klippy.log; exit 1; }
        if grep "khaos_screen: " /tmp/klippy.log; then exit 1; fi
        /opt/venv/klippy/bin/python /opt/klipper/klippy/parsedump.py \
            /fw/klipper.dict /tmp/output > /tmp/messages
        PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/tests/unit \
            /opt/venv/klippy/bin/python /tests/profile/decode_screen.py /tmp/messages'
