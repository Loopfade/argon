#!/usr/bin/env bash
set -euo pipefail

host_arch="$(uname -m)"
if [[ "$host_arch" != aarch64 ]]; then
    echo "The Android container requires an ARM64 Linux host, got $host_arch." >&2
    exit 1
fi

reports="$ARGON_UI_DIR/reports"
mkdir -p "$reports"
image='docker.io/redroid/redroid@sha256:b51bde9cef80f7bd7581148192f2b2f4d41f23c6344cfe88eceeb8ddd67490ee'

sudo apt-get update -qq
sudo apt-get install -y --no-install-recommends adb aapt apksigner ffmpeg
sudo modprobe binder_linux devices=binder,hwbinder,vndbinder
export ANDROID_HOME=/usr/lib/android-sdk
export ANDROID_SDK_ROOT="$ANDROID_HOME"
export PATH="$ANDROID_HOME/platform-tools:$PATH"

fixture="$(mktemp -d "${RUNNER_TEMP:-/tmp}/argon-https.XXXXXX")"
container=''
adb_relay_pid=''
unset ARGON_VISUAL_OFFLINE_ETHERNET
stop_adb_relay() {
    [[ -n "$adb_relay_pid" ]] || return 0
    sudo -n kill "$adb_relay_pid" >/dev/null 2>&1 || true
    wait "$adb_relay_pid" 2>/dev/null || true
    adb_relay_pid=''
}

stop_android() {
    if [[ -n "${ANDROID_SERIAL:-}" ]]; then
        timeout 10s adb disconnect "$ANDROID_SERIAL" >/dev/null 2>&1 || true
    fi
    stop_adb_relay
    if [[ -n "$container" ]]; then
        docker logs --tail 200 "$container" > "$reports/redroid.log" 2>&1 || true
        docker rm --force --volumes "$container" >/dev/null 2>&1 || true
    fi
    rm -rf -- "$fixture"
}
trap stop_android EXIT

tls_ca=''
mounts=()
if [[ -f "$ARGON_UI_DIR/selection.json" ]] &&
    tls_ca="$(python3 tests/visual/https_fixture.py "$fixture" "$ARGON_UI_DIR/selection.json" \
        2> "$reports/https-fixture.log")" && [[ -n "$tls_ca" ]]; then
    mounts+=(--mount "type=bind,src=$fixture/hosts,dst=/system/etc/hosts,readonly")
fi

# Bind ADB only to the loopback interface of the ephemeral Actions runner.
start_android() {
    docker run --detach --platform linux/arm64 --privileged \
        --publish 127.0.0.1::5555 "$@" "$image" androidboot.redroid_gpu_mode=guest
}
if [[ -n "$tls_ca" ]]; then
    if ! container="$(start_android "${mounts[@]}" 2>> "$reports/https-fixture.log")"; then
        tls_ca=''
    fi
fi
if [[ -z "$container" ]]; then
    container="$(start_android)"
fi

ANDROID_SERIAL="$(docker port "$container" 5555/tcp)"
export ANDROID_SERIAL
# Access to the disposable Android guest for regression fixtures.
export ARGON_VISUAL_REDRIOD_CONTAINER="$container"
deadline=$((SECONDS + 180))
until [[ "$(timeout 10s adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" == 1 ]]; do
    if [[ "$(docker inspect --format '{{.State.Running}}' "$container")" != true ]] || (( SECONDS >= deadline )); then
        echo "Android 15 failed to boot. See redroid.log." >&2
        exit 1
    fi
    timeout 8s adb connect "$ANDROID_SERIAL" || true
    sleep 2
done

start_offline_adb_relay() {
    local guest_pid port address
    guest_pid="$(docker inspect --format '{{.State.Pid}}' "$container")" || return 1
    [[ "$guest_pid" =~ ^[1-9][0-9]*$ ]] || return 1
    sudo -n python3 tests/android/redroid_adb_relay.py "$guest_pid" \
        > "$fixture/adb-relay.port" 2> "$reports/adb-relay.log" &
    adb_relay_pid=$!
    for _ in {1..30}; do
        if [[ -s "$fixture/adb-relay.port" ]] &&
            read -r port < "$fixture/adb-relay.port" && [[ "$port" =~ ^[1-9][0-9]*$ ]]; then
            address="127.0.0.1:$port"
            if timeout 8s adb connect "$address" >> "$reports/adb-relay.log" 2>&1 &&
                [[ "$(timeout 10s adb -s "$address" shell getprop sys.boot_completed | tr -d '\r')" == 1 ]]; then
                timeout 10s adb disconnect "$ANDROID_SERIAL" >> "$reports/adb-relay.log" 2>&1 || true
                export ANDROID_SERIAL="$address"
                export ARGON_VISUAL_OFFLINE_ETHERNET=1
                return 0
            fi
            timeout 8s adb disconnect "$address" >> "$reports/adb-relay.log" 2>&1 || true
            return 1
        fi
        sudo -n kill -0 "$adb_relay_pid" 2>/dev/null || return 1
        sleep .2
    done
    return 1
}

# Leave all other workers on the ordinary Docker ADB port.
if python3 -c \
    'import json,sys; sys.exit("HOME-008" not in json.load(open(sys.argv[1]))["case_ids"])' \
    "$ARGON_UI_DIR/selection.json" && ! start_offline_adb_relay; then
    stop_adb_relay
    printf '%s\n' 'ADB через loopback не подтверждён. Ethernet остаётся включён.' >&2
fi

guest_arch="$(timeout 10s adb shell uname -m | tr -d '\r')"
guest_abi="$(timeout 10s adb shell getprop ro.product.cpu.abi | tr -d '\r')"
guest_api="$(timeout 10s adb shell getprop ro.build.version.sdk | tr -d '\r')"
native_bridge="$(timeout 10s adb shell getprop ro.dalvik.vm.native.bridge | tr -d '\r')"
printf 'Host architecture: %s\nAndroid architecture: %s\nAndroid primary ABI: %s\nAndroid API: %s\nNative Bridge: %s\nImage: %s\n' \
    "$host_arch" "$guest_arch" "$guest_abi" "$guest_api" "$native_bridge" "$image" | tee "$reports/android-runtime.txt"
if [[ "$guest_arch" != aarch64 || "$guest_abi" != arm64-v8a || "$guest_api" != 35 || "$native_bridge" != 0 ]]; then
    echo "Expected Android 15 (API 35) with a native ARM64 ABI." >&2
    exit 1
fi

if [[ -n "$tls_ca" ]]; then
    # The fixture CA is confined to user 0 of this disposable device. Keep the
    # system trust store and certificate verification unchanged.
    ca_dir=/data/misc/user/0/cacerts-added
    if { docker exec "$container" /system/bin/mkdir -p "$ca_dir" &&
         docker cp "$fixture/$tls_ca" "$container:$ca_dir/$tls_ca" &&
         docker exec "$container" /system/bin/chown 1000:1000 "$ca_dir" "$ca_dir/$tls_ca" &&
         docker exec "$container" /system/bin/chmod 644 "$ca_dir/$tls_ca" &&
         docker exec "$container" /system/bin/restorecon -RF "$ca_dir"; } >> "$reports/https-fixture.log" 2>&1; then
        export ARGON_VISUAL_TLS_DIR="$fixture"
    fi
fi

# A real, disposable framework Activity handles only the local test HTTPS
# origin. No real banking, telephone or account app is installed or modified.
if [[ -n "${ARGON_VISUAL_TLS_DIR:-}" ]] && python3 -c \
    'import json,sys; sys.exit("NAV-001" not in json.load(open(sys.argv[1]))["case_ids"])' \
    "$ARGON_UI_DIR/selection.json"; then
    if { sudo apt-get install -y --no-install-recommends android-framework-res &&
         bash tests/android/install-navigation-handler.sh "$fixture/nav-handler"; } > "$reports/nav-handler.log" 2>&1; then
        export ARGON_VISUAL_NAV_HANDLER=org.argon.regression.linkhandler
    fi
fi

unset ARGON_VISUAL_SYNTHETIC_LOCATION
if [[ -f "$ARGON_UI_DIR/selection.json" ]] && python3 -c \
    'import json,sys; sys.exit("PWA-005" not in json.load(open(sys.argv[1]))["case_ids"])' \
    "$ARGON_UI_DIR/selection.json"; then
    # Only the disposable container's shell gets mock-location AppOps.
    # This supplies a synthetic fix; it does not grant Argon's site/OS permissions.
    configure_test_location() {
        adb shell cmd location set-location-enabled true --user 0 &&
        adb shell cmd appops set --uid 2000 android:mock_location allow || return 1
        local mode
        if ! mode="$(adb shell cmd appops get --uid 2000 android:mock_location)"; then
            printf '%s\n' "$mode"
            return 1
        fi
        printf '%s\n' "$mode"
        # AOSP returns success even when the effective UID mode is default/deny.
        # Require the single exact UID-op record; package-only grants do not suffice.
        [[ "$mode" =~ ^Uid[[:blank:]]mode:[[:blank:]]+MOCK_LOCATION:[[:blank:]]+allow[[:space:]]*$ ]] || return 1
        local provider
        # On reDroid, fused may have no last fix even with fresh gps/network
        # samples. Seed the provider used for criteria-based requests too.
        for provider in gps network fused; do
            # addTestProvider replaces an existing provider of the same name;
            # no removal (which could discard a real provider) is needed.
            adb shell cmd location providers add-test-provider "$provider" \
                --powerRequirement 1 --accuracy 1 &&
            adb shell cmd location providers set-test-provider-enabled "$provider" true &&
            adb shell cmd location providers set-test-provider-location "$provider" --location 0.0,0.0 --accuracy 5 ||
                return 1
        done
    }
    {
        if configure_test_location; then
            export ARGON_VISUAL_SYNTHETIC_LOCATION=1
            echo "Synthetic location providers configured."
            adb shell cmd location is-location-enabled --user 0 || true
            # Keep provider readiness, never raw positions or listener identities.
            adb shell pm list features | grep -E '^feature:android[.]hardware[.]location([.](gps|network))?$' || true
            adb shell dumpsys location | awk '
                /^    (gps|network|fused) provider[ :]/ { provider=$1; mock=($0 ~ /\[mock\]/); next }
                /^    [^ ]/ { provider="" }
                provider && /last location=/ {
                    print provider, "mock=" mock, "has_fix=" ($0 ~ /last location=Location\[/)
                    provider=""
                }
            ' || true
        else
            echo "Synthetic location unavailable; PWA-005 must confirm actual requests."
        fi
    } > "$reports/pwa-location.log" 2>&1
fi

adb shell input keyevent KEYCODE_WAKEUP
adb shell wm dismiss-keyguard
"$@"
