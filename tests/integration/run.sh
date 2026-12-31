#!/usr/bin/env bash
# =============================================================================
# Container integration tests for the Klipper HAOS app (no printer needed).
#
#   tests/integration/run.sh [image]          (default image: klipper-haos:test)
#
# Starts the app on a Docker network that mirrors the Home Assistant internal
# network (172.30.32.0/23) together with a fake Supervisor ingress proxy at
# 172.30.32.2, then checks start-up order, ingress, authentication, uploads,
# WebSockets, persistence, crash-loop protection and graceful shutdown.
#
# Environment: KEEP=1 leaves the containers running for manual inspection.
# =============================================================================
set -euo pipefail
export MSYS_NO_PATHCONV=1 # Git Bash on Windows: do not mangle /paths

IMAGE="${1:-klipper-haos:test}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NET=khaos-test-net
APP=khaos-app
PROXY=khaos-ingress
INGRESS_PORT="${INGRESS_PORT:-18123}"
DIRECT_PORT="${DIRECT_PORT:-17125}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/khaos-it.XXXXXX")"
INGRESS="http://127.0.0.1:${INGRESS_PORT}/api/hassio_ingress/testtoken"
DIRECT="http://127.0.0.1:${DIRECT_PORT}"
# Native Windows curl (Git Bash) cannot write to /dev/null once path
# conversion is disabled; use NUL there.
if command -v cygpath > /dev/null 2>&1; then DEVNULL=NUL; else DEVNULL=/dev/null; fi

passed=0
failed=0
pass() { echo "  PASS  $*"; passed=$((passed + 1)); }
fail() { echo "  FAIL  $*"; failed=$((failed + 1)); }
check() { # check <description> <command...>
    local desc="$1"; shift
    if "$@" > /dev/null 2>&1; then pass "${desc}"; else fail "${desc}"; fi
}

host_path() { # Docker on Windows needs native paths for bind mounts
    if command -v cygpath > /dev/null 2>&1; then cygpath -w "$1"; else echo "$1"; fi
}

cleanup() {
    if [[ "${KEEP:-0}" == "1" ]]; then
        echo "KEEP=1: leaving ${APP} and ${PROXY} running (work dir ${WORK})"
        return
    fi
    docker rm -f "${APP}" "${PROXY}" > /dev/null 2>&1 || true
    docker network rm "${NET}" > /dev/null 2>&1 || true
    docker run --rm -v "$(host_path "${WORK}"):/w" alpine:3.23 rm -rf /w/data /w/config > /dev/null 2>&1 || true
    rm -rf "${WORK}"
}
trap cleanup EXIT

write_options() { # write_options [trusted_networks] [export_api_key] [spoolman] [extra JSON members]
    cat > "${WORK}/data/options.json" <<EOF
{"log_level": "info", "trusted_networks": ${1:-[]}, "cors_domains": [], "export_api_key": ${2:-true}, "spoolman": ${3:-false}${4:+, $4}}
EOF
}

start_app() {
    docker run -d --name "${APP}" --network "${NET}" --ip 172.30.33.10 \
        --tmpfs /tmp \
        -v "$(host_path "${WORK}/data"):/data" \
        -v "$(host_path "${WORK}/config"):/config" \
        -p "127.0.0.1:${DIRECT_PORT}:7125" \
        "${IMAGE}" > /dev/null
}

log_has() { # log_has <pattern>
    # Not "docker logs | grep -q": grep stops reading at the first match, and
    # with pipefail the broken pipe of docker logs then counts as "not found".
    grep -q "$1" <<< "$(docker logs "${APP}" 2>&1)"
}
wait_for() { # wait_for <seconds> <command...>
    local timeout="$1"; shift
    local end=$((SECONDS + timeout))
    while (( SECONDS < end )); do
        if "$@" > /dev/null 2>&1; then return 0; fi
        sleep 1
    done
    return 1
}

# Environment of the running klippy process. The pattern is anchored, so it
# matches klippy itself and not the shell whose command line contains it.
klippy_env() {
    # shellcheck disable=SC2016 # expanded by the shell inside the container
    docker exec "${APP}" sh -c \
        'tr "\000" "\n" < "/proc/$(pgrep -f "^/opt/venv/klippy/bin/python /opt/klipper/klippy/klippy.py" | head -1)/environ"'
}
klippy_has_numpy_path() { klippy_env | grep -qx 'PYTHONPATH=/opt/numpy'; }
klippy_has_no_pythonpath() { local env; env="$(klippy_env)" && ! grep -q '^PYTHONPATH=' <<< "${env}"; }
# Klipper's own shaper calibration code, run with the given PYTHONPATH.
shaper_loads_numpy() { # shaper_loads_numpy <PYTHONPATH value>
    docker exec "${APP}" env PYTHONPATH="$1" /opt/venv/klippy/bin/python -c \
        'import sys; sys.path.insert(0, "/opt/klipper/klippy"); from extras import shaper_calibrate; shaper_calibrate.ShaperCalibrate(None)'
}
shaper_reports_numpy_missing() {
    local out
    out="$(docker exec "${APP}" /opt/venv/klippy/bin/python -c \
        'import sys; sys.path.insert(0, "/opt/klipper/klippy"); from extras import shaper_calibrate; shaper_calibrate.ShaperCalibrate(None)' 2>&1)" \
        && return 1
    grep -qF "Failed to import \`numpy\` module" <<< "${out}"
}

klippy_state() {
    curl -sf "${INGRESS}/server/info" | grep -o '"klippy_state": *"[a-z]*"' | grep -o '[a-z]*"$' | tr -d '"'
}

echo "== Setup (image ${IMAGE})"
mkdir -p "${WORK}/data" "${WORK}/config"
write_options
docker rm -f "${APP}" "${PROXY}" > /dev/null 2>&1 || true
docker network rm "${NET}" > /dev/null 2>&1 || true
docker network create --subnet 172.30.32.0/23 "${NET}" > /dev/null
start_app
docker run -d --name "${PROXY}" --network "${NET}" --ip 172.30.32.2 \
    -v "$(host_path "${HERE}/fake-ingress.conf"):/etc/nginx/conf.d/default.conf:ro" \
    -p "127.0.0.1:${INGRESS_PORT}:80" nginx:1.29-alpine > /dev/null

echo "== Start-up"
if wait_for 90 curl -sf "${INGRESS}/server/info"; then
    pass "Moonraker answers through ingress"
else
    fail "Moonraker answers through ingress"
    docker logs "${APP}" 2>&1 | tail -50
    exit 1
fi
check "Klipper connected to Moonraker (state reported)" wait_for 60 bash -c "[[ -n \"\$(curl -sf '${INGRESS}/server/info' | grep -o 'klippy_connected\": *true')\" ]]"
logs="$(docker logs "${APP}" 2>&1)"
order="$(grep -o -E 'service (init-khaos|klipper|moonraker|nginx) successfully started' <<< "${logs}" | awk '{print $2}' | tr '\n' ' ')"
if [[ "${order}" == "init-khaos klipper moonraker nginx " ]]; then
    pass "services started in order: ${order}"
else
    fail "service start order: '${order}'"
fi
health_is() { [[ "$(docker inspect -f '{{.State.Health.Status}}' "${APP}")" == "$1" ]]; }
check "container reports healthy (Docker HEALTHCHECK)" wait_for 90 health_is healthy
check "starter printer.cfg was seeded" test -f "${WORK}/config/printer.cfg"
check "moonraker.conf was seeded" test -f "${WORK}/config/moonraker.conf"
check "generated Klipper include exists" test -f "${WORK}/config/klipper-haos/generated.cfg"
check "Ender 3 V3 SE profile was installed" test -f "${WORK}/config/profiles/ender3-v3-se/printer.cfg"
check "optional display.cfg installed, not included by default" bash -c "test -f '${WORK}/config/profiles/ender3-v3-se/display.cfg' && ! grep -q 'display.cfg' '${WORK}/config/printer.cfg'"
check "optional screen.cfg installed, not included by default" bash -c "test -f '${WORK}/config/profiles/ender3-v3-se/screen.cfg' && ! grep -q 'screen.cfg' '${WORK}/config/printer.cfg'"
check "optional adxl.cfg installed, not included by default" bash -c "test -f '${WORK}/config/profiles/ender3-v3-se/adxl.cfg' && ! grep -q 'adxl.cfg' '${WORK}/config/printer.cfg'"
check "numpy is not on Klipper's import path by default" klippy_has_no_pythonpath
check "without numpy, Klipper's shaper calibration says numpy is missing" shaper_reports_numpy_missing
check "no [mcu adxl] without the option 'adxl_serial_device'" bash -c "! grep -q 'mcu adxl' '${WORK}/config/klipper-haos/generated.cfg'"
check "display modules bundled in Klipper" docker exec "${APP}" sh -c 'cd /opt/klipper/klippy/extras && test -f e3v3se_display.py && test -f TJC3224.py && test -f printerInterface.py && test -f serial_bridge.py'
check "Klipper HAOS screen module bundled in Klipper" docker exec "${APP}" sh -c 'cd /opt/klipper/klippy/extras/khaos_screen && test -f __init__.py && test -f draw.py && test -f model.py && test -f ui.py'
check "display survives klippy:notify_mcu_error (msg, details)" docker exec -i "${APP}" \
    /opt/venv/klippy/bin/python - < "${HERE}/check_display_mcu_error.py"
check "Klipper reports the missing serial device" bash -c "curl -sf '${INGRESS}/printer/info' | grep -q \"Option 'serial' in section 'mcu' must be specified\""
check "no compiler in the runtime image" bash -c "! docker exec ${APP} sh -c 'command -v gcc'"

echo "== Ingress"
index="$(curl -sf "${INGRESS}/")"
if grep -q 'src="/api/hassio_ingress/testtoken/assets/' <<< "${index}"; then
    pass "Mainsail index uses the ingress base path"
else
    fail "Mainsail index uses the ingress base path"
fi
if grep -q '__KHAOS_BASE__' <<< "${index}"; then
    fail "placeholder base path left in ingress index"
else
    pass "no placeholder base path left in ingress index"
fi
asset="$(grep -o 'src="/api/hassio_ingress/testtoken/assets/[^"]*"' <<< "${index}" | head -1 | cut -d'"' -f2)"
asset_body="$(curl -sf "http://127.0.0.1:${INGRESS_PORT}${asset}" || true)"
# The backticks are literal: Mainsail's bundle uses a template string.
# shellcheck disable=SC2016
if [[ -n "${asset_body}" ]] && ! grep -q '__KHAOS_BASE__' <<< "${asset_body}" \
    && grep -q 'path:`/api/hassio_ingress/testtoken`' <<< "${asset_body}"; then
    pass "main bundle loads and points the WebSocket at the ingress path"
else
    fail "main bundle loads and points the WebSocket at the ingress path"
fi
check "deep link falls back to index.html" curl -sf "${INGRESS}/config"
ws_status() { # ws_status <url> [origin]
    local origin_args=()
    [[ -n "${2:-}" ]] && origin_args=(-H "Origin: $2")
    curl -s -o "${DEVNULL}" -w '%{http_code}' --http1.1 \
        -H 'Connection: Upgrade' -H 'Upgrade: websocket' \
        -H 'Sec-WebSocket-Version: 13' -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' \
        "${origin_args[@]}" --max-time 3 "$1" || true
}
status=$(ws_status "${INGRESS}/websocket")
if [[ "${status}" == "101" ]]; then pass "WebSocket upgrade through ingress (101)"; else fail "WebSocket upgrade through ingress (got ${status})"; fi
# Browsers send the Home Assistant origin, which differs from the Host that
# reaches the app behind the Supervisor proxy.
status=$(ws_status "${INGRESS}/websocket" "http://homeassistant.local:8123")
if [[ "${status}" == "101" ]]; then pass "browser-style WebSocket (HA Origin) through ingress (101)"; else fail "browser-style WebSocket through ingress (got ${status})"; fi
http_code() { curl -s -o "${DEVNULL}" -w '%{http_code}' "$@" || true; }
code=$(http_code "${INGRESS}/spoolman/")
if [[ "${code}" == "503" ]] && curl -s "${INGRESS}/spoolman/" | grep -q "'spoolman' option"; then
    pass "Spoolman off by default: /spoolman/ explains how to enable it (503)"
else
    fail "Spoolman off by default: /spoolman/ returned ${code}"
fi
check "Spoolman not running when the option is off" bash -c "! docker exec ${APP} pgrep -f spoolman_run.py"
check "filament-macro Spoolman hooks are no-ops when the option is off" bash -c "grep -q '_KHAOS_SPOOLMAN_EJECT' '${WORK}/config/klipper-haos/generated.cfg' && ! grep -q 'action_call_remote_method' '${WORK}/config/klipper-haos/generated.cfg'"
check "ingress port rejects other source addresses (403)" bash -c "[[ \$(docker exec ${APP} curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8099/) == 403 ]]"

echo "== Authentication on the direct port"
code=$(curl -s -o "${DEVNULL}" -w '%{http_code}' "${DIRECT}/server/info")
if [[ "${code}" == "401" ]]; then pass "direct port requires authentication (401)"; else fail "direct port without credentials returned ${code}"; fi
code=$(curl -s -o "${DEVNULL}" -w '%{http_code}' -H 'X-Real-IP: 172.30.32.2' -H 'X-Forwarded-For: 172.30.32.2' "${DIRECT}/server/info")
if [[ "${code}" == "401" ]]; then pass "spoofed X-Real-IP/X-Forwarded-For is ignored (401)"; else fail "spoofed proxy headers returned ${code}"; fi
check "Mainsail is served on the direct port" bash -c "curl -sf '${DIRECT}/' | grep -q 'src=\"/assets/'"
if wait_for 60 test -s "${WORK}/config/moonraker.apikey"; then
    pass "API key exported when export_api_key is on"
    # The file is root-owned with mode 600, so read it inside the container
    # (CI runners do not run the tests as root).
    key="$(docker exec "${APP}" cat /config/moonraker.apikey | tr -d '\r\n')"
    code=$(curl -s -o "${DEVNULL}" -w '%{http_code}' -H "X-Api-Key: ${key}" "${DIRECT}/server/info")
    if [[ "${code}" == "200" ]]; then pass "direct port accepts the API key (200)"; else fail "API key request returned ${code}"; fi
    perms=$(docker exec "${APP}" stat -c '%a' /config/moonraker.apikey)
    if [[ "${perms}" == "600" ]]; then pass "API key file is mode 600"; else fail "API key file mode is ${perms}"; fi
    check "API key is not written to the app log" bash -c "! docker logs ${APP} 2>&1 | grep -q '${key}'"
    status=$(curl -s -o "${DEVNULL}" -w '%{http_code}' --http1.1 \
        -H 'Connection: Upgrade' -H 'Upgrade: websocket' -H "X-Api-Key: ${key}" \
        -H 'Sec-WebSocket-Version: 13' -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' \
        -H 'Origin: http://evil.example' --max-time 3 "${DIRECT}/websocket" || true)
    if [[ "${status}" == "403" ]]; then pass "direct port rejects cross-origin WebSocket (403)"; else fail "cross-origin WebSocket on direct port got ${status}"; fi
else
    fail "API key exported when export_api_key is on"
fi

echo "== G-code upload and persistence"
dd if=/dev/zero bs=1M count=24 2> /dev/null | tr '\0' ';' > "${WORK}/big.gcode"
code=$(curl -s -o "${DEVNULL}" -w '%{http_code}' -F "file=@$(host_path "${WORK}/big.gcode");filename=big.gcode" "${INGRESS}/server/files/upload")
if [[ "${code}" == "201" ]]; then pass "24 MiB G-code upload through ingress (201)"; else fail "upload returned ${code}"; fi
check "uploaded file stored in /data/printer_data/gcodes" test -f "${WORK}/data/printer_data/gcodes/big.gcode"
# printer.cfg is created by root in the container; edit it the same way.
docker exec "${APP}" sh -c 'echo "# user edit marker" >> /config/printer.cfg'

# Thumbnails embedded in G-code are decoded and resized with Pillow (which
# the app upgrades beyond Moonraker's cap for security fixes).
PYTHON_BIN=""
for candidate in python3 python; do # skip stubs that do not run (Windows Store alias)
    if "${candidate}" --version > /dev/null 2>&1; then PYTHON_BIN="${candidate}"; break; fi
done
"${PYTHON_BIN}" "$(host_path "${HERE}/make_thumbnail_gcode.py")" "$(host_path "${WORK}/thumb.gcode")"
curl -s -o "${DEVNULL}" -F "file=@$(host_path "${WORK}/thumb.gcode");filename=thumb.gcode" "${INGRESS}/server/files/upload"
thumbs_ok() {
    local meta
    meta="$(curl -sf "${INGRESS}/server/files/metadata?filename=thumb.gcode")" || return 1
    grep -q '"width": *300' <<< "${meta}" && grep -q '"width": *32' <<< "${meta}"
}
check "G-code thumbnail extracted and downscaled (Pillow)" wait_for 30 thumbs_ok
check "thumbnail files written" bash -c "ls '${WORK}/data/printer_data/gcodes/.thumbs/' | grep -q 'thumb-32x32.png'"

echo "== Pre-backup hook"
check "backup_pre hook exits 0" docker exec "${APP}" /usr/local/bin/khaos-backup-pre
check "database snapshot written" bash -c "ls '${WORK}/data/printer_data/backup/database/' | grep -q klipper-haos-pre-backup"

echo "== Graceful shutdown and restart"
start=${SECONDS}
docker stop -t 30 "${APP}" > /dev/null
elapsed=$((SECONDS - start))
exit_code=$(docker inspect -f '{{.State.ExitCode}}' "${APP}")
if (( elapsed < 25 )); then pass "app stopped in ${elapsed}s (before the kill timeout)"; else fail "stop took ${elapsed}s"; fi
if [[ "${exit_code}" == "0" ]]; then pass "clean exit code (0)"; else fail "exit code ${exit_code}"; fi
check "Klipper logged a clean stop" bash -c "docker logs ${APP} 2>&1 | grep -q 'klipper stopped.'"
docker start "${APP}" > /dev/null
check "app comes back after restart" wait_for 90 curl -sf "${INGRESS}/server/info"
check "uploaded G-code survived the restart" test -f "${WORK}/data/printer_data/gcodes/big.gcode"
check "user edits to printer.cfg were preserved" grep -q "user edit marker" "${WORK}/config/printer.cfg"

echo "== Crash-loop protection"
wait_for 60 bash -c "docker exec ${APP} pgrep -f klippy.py" || true
for _ in 1 2 3 4 5; do
    wait_for 40 bash -c "docker exec ${APP} pgrep -f klippy.py" || true
    docker exec "${APP}" pkill -9 -f klippy.py > /dev/null 2>&1 || true
    sleep 2
done
sleep 5
if log_has 'klipper failed 5 times'; then
    pass "Klipper is not restarted after 5 crashes"
else
    fail "crash-loop protection did not trigger"
fi
check "Klipper stays down" bash -c "! docker exec ${APP} pgrep -f klippy.py"
check "Moonraker and Mainsail stay available" curl -sf "${INGRESS}/server/info"

echo "== Spoolman (option on)"
docker rm -f "${APP}" > /dev/null
write_options '[]' false true
start_app
SPOOL="${INGRESS}/spoolman"
check "Spoolman API answers through ingress" wait_for 90 curl -sf "${SPOOL}/api/v1/info"
check "Spoolman starts without the false 'not mounted' warning" \
    bash -c "! docker logs ${APP} 2>&1 | grep -q 'data directory is not mounted'"
check "nginx starts without warnings" bash -c "! docker logs ${APP} 2>&1 | grep -q 'nginx: \[warn\]'"
check "Spoolman web UI loads through ingress" bash -c "curl -sf '${SPOOL}/' | grep -q '<title>Spoolman</title>'"
deep="$(curl -sf "${SPOOL}/spool/show/1" || true)"
if grep -q '"/api/hassio_ingress/testtoken/spoolman/_app/' <<< "${deep}" \
    && grep -q 'base: "/api/hassio_ingress/testtoken/spoolman"' <<< "${deep}" \
    && ! grep -q '"/spoolman/' <<< "${deep}"; then
    pass "Spoolman deep link (SPA fallback) uses the ingress base path"
else
    fail "Spoolman deep link (SPA fallback) uses the ingress base path"
fi
asset="$(grep -o '"/api/hassio_ingress/testtoken/spoolman/_app/[^"]*\.js"' <<< "${deep}" | head -1 | tr -d '"' || true)"
check "Spoolman assets load through ingress" curl -sf "http://127.0.0.1:${INGRESS_PORT}${asset}"
loc="$(curl -s -o "${DEVNULL}" -w '%{redirect_url}' "${SPOOL}")"
if [[ "${loc}" == *"/api/hassio_ingress/testtoken/spoolman/" ]]; then
    pass "/spoolman redirects inside the ingress path"
else
    fail "/spoolman redirect went to '${loc}'"
fi
# A write the way a browser sends it: its Origin is the Home Assistant host
# the browser used (here the fake proxy), which is not the Host that reaches
# the app behind the proxy chain. Spoolman matches it via X-Forwarded-Host.
code=$(http_code -X POST -H 'Content-Type: application/json' \
    -H "Origin: http://127.0.0.1:${INGRESS_PORT}" \
    -d '{"name": "Test PLA", "material": "PLA", "density": 1.24, "diameter": 1.75, "weight": 1000}' \
    "${SPOOL}/api/v1/filament")
if [[ "${code}" == "200" ]]; then pass "browser-style write through ingress accepted (200)"; else fail "browser-style write through ingress returned ${code}"; fi
code=$(http_code -X POST -H 'Content-Type: application/json' -d '{"filament_id": 1}' "${SPOOL}/api/v1/spool")
if [[ "${code}" == "200" ]]; then pass "spool created through ingress (200)"; else fail "spool create returned ${code}"; fi
code=$(http_code -X POST -H 'Content-Type: application/json' -H 'Origin: http://evil.example' \
    -d '{"name": "x", "density": 1.24, "diameter": 1.75}' "${SPOOL}/api/v1/filament")
if [[ "${code}" == "403" ]]; then pass "cross-origin write through ingress rejected (403)"; else fail "cross-origin write returned ${code}"; fi
mr_connected() { curl -sf "${INGRESS}/server/spoolman/status" | grep -q '"spoolman_connected": *true'; }
check "Moonraker is connected to Spoolman" wait_for 30 mr_connected
check "Moonraker proxies Spoolman requests" bash -c "curl -sf -X POST -H 'Content-Type: application/json' \
    -d '{\"request_method\": \"GET\", \"path\": \"/v1/spool/1\"}' '${INGRESS}/server/spoolman/proxy' | grep -q 'Test PLA'"
check "Spoolman database stored in /data/spoolman" test -f "${WORK}/data/spoolman/spoolman.db"
check "filament-macro Spoolman hooks call Moonraker and Mainsail when on" bash -c "grep -q 'spoolman_set_active_spool' '${WORK}/config/klipper-haos/generated.cfg' && grep -q 'action:khaos_spoolman_select' '${WORK}/config/klipper-haos/generated.cfg'"
code=$(http_code "${DIRECT}/spoolman/api/v1/spool")
if [[ "${code}" == "404" ]]; then pass "direct port does not serve Spoolman (404)"; else fail "direct port Spoolman returned ${code}"; fi
code=$(docker exec "${PROXY}" sh -c 'wget -q -O /dev/null -T 3 http://172.30.33.10:7912/spoolman/api/v1/info; echo $?' || true)
if [[ "${code}" != "0" ]]; then pass "Spoolman port is not reachable from other containers"; else fail "Spoolman port reachable from the network"; fi
check "backup_pre hook exits 0 with Spoolman" docker exec "${APP}" /usr/local/bin/khaos-backup-pre
check "Spoolman database snapshot written" test -s "${WORK}/data/spoolman/backups/klipper-haos-pre-backup.db"
docker restart -t 30 "${APP}" > /dev/null
check "Spoolman data survives a restart" wait_for 90 bash -c "curl -sf '${SPOOL}/api/v1/spool/1' | grep -q 'Test PLA'"
for _ in 1 2 3 4 5; do
    wait_for 60 bash -c "docker exec ${APP} pgrep -f spoolman_run.py" || true
    docker exec "${APP}" pkill -9 -f spoolman_run.py > /dev/null 2>&1 || true
    sleep 2
done
sleep 5
if log_has 'spoolman failed 5 times'; then
    pass "Spoolman is not restarted after 5 crashes"
else
    fail "Spoolman crash-loop protection did not trigger"
fi
check "Moonraker and Mainsail stay available without Spoolman" curl -sf "${INGRESS}/server/info"

echo "== Accelerometer options (numpy on, adxl_serial_device set)"
ADXL_DEV=/dev/serial/by-id/usb-Klipper_rp2040_KHAOSTEST-if00
docker rm -f "${APP}" > /dev/null
write_options '[]' false false "\"numpy\": true, \"adxl_serial_device\": \"${ADXL_DEV}\""
start_app
check "app starts with the accelerometer options" wait_for 90 curl -sf "${INGRESS}/server/info"
check "generated.cfg defines [mcu adxl] on the selected device" \
    grep -qxF "serial: ${ADXL_DEV}" "${WORK}/config/klipper-haos/generated.cfg"
check "log warns that the accelerometer device is not present" \
    bash -c "docker logs ${APP} 2>&1 | grep -qF 'Accelerometer serial device ${ADXL_DEV} is not present'"
check "log says numpy is available to Klipper" bash -c "docker logs ${APP} 2>&1 | grep -q 'numpy is available to Klipper'"
check "Klipper runs with numpy on its import path" wait_for 60 klippy_has_numpy_path
check "with that path, Klipper's shaper calibration loads numpy" shaper_loads_numpy /opt/numpy
sleep 20
echo "  INFO  idle memory/CPU with numpy on (Klipper imports it only for a resonance test):" \
    "$(docker stats --no-stream --format '{{.MemUsage}} / CPU {{.CPUPerc}}' "${APP}")"

echo "== Option validation"
docker rm -f "${APP}" > /dev/null
write_options '["0.0.0.0/0"]' false
start_app
wait_for 30 bash -c "[[ \$(docker inspect -f '{{.State.Running}}' ${APP}) == false ]]" || true
if [[ "$(docker inspect -f '{{.State.Running}}' "${APP}")" == "false" ]] \
    && log_has 'too broad'; then
    pass "unsafe trusted_networks value stops the app with a clear error"
else
    fail "unsafe trusted_networks value was not rejected"
fi

echo "== Resource usage"
docker rm -f "${APP}" > /dev/null
write_options '[]' false
start_app
wait_for 90 curl -sf "${INGRESS}/server/info" > /dev/null || true
sleep 20
echo "  INFO  idle memory/CPU: $(docker stats --no-stream --format '{{.MemUsage}} / CPU {{.CPUPerc}}' "${APP}")"
docker rm -f "${APP}" > /dev/null
write_options '[]' false true
start_app
wait_for 90 curl -sf "${INGRESS}/spoolman/api/v1/info" > /dev/null || true
sleep 20
echo "  INFO  idle memory/CPU with Spoolman: $(docker stats --no-stream --format '{{.MemUsage}} / CPU {{.CPUPerc}}' "${APP}")"

echo
echo "Result: ${passed} passed, ${failed} failed"
(( failed == 0 ))
