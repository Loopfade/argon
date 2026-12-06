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
sudo apt-get install -y --no-install-recommends adb aapt apksigner
sudo modprobe binder_linux devices=binder,hwbinder,vndbinder
export ANDROID_HOME=/usr/lib/android-sdk
export ANDROID_SDK_ROOT="$ANDROID_HOME"
export PATH="$ANDROID_HOME/platform-tools:$PATH"

# Bind ADB only to the loopback interface of the ephemeral Actions runner.
container="$(docker run --detach --platform linux/arm64 --privileged \
    --publish 127.0.0.1::5555 "$image" androidboot.redroid_gpu_mode=guest)"
stop_android() {
    if [[ -n "${ANDROID_SERIAL:-}" ]]; then
        timeout 10s adb disconnect "$ANDROID_SERIAL" >/dev/null 2>&1 || true
    fi
    docker logs --tail 200 "$container" > "$reports/redroid.log" 2>&1 || true
    docker rm --force --volumes "$container" >/dev/null 2>&1 || true
}
trap stop_android EXIT

ANDROID_SERIAL="$(docker port "$container" 5555/tcp)"
export ANDROID_SERIAL
deadline=$((SECONDS + 180))
until [[ "$(timeout 10s adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" == 1 ]]; do
    if [[ "$(docker inspect --format '{{.State.Running}}' "$container")" != true ]] || (( SECONDS >= deadline )); then
        echo "Android 15 failed to boot. See redroid.log." >&2
        exit 1
    fi
    timeout 8s adb connect "$ANDROID_SERIAL" || true
    sleep 2
done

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

adb shell input keyevent KEYCODE_WAKEUP
adb shell wm dismiss-keyguard
"$@"
