#!/usr/bin/env bash
set -euo pipefail

sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:?Android SDK is required}}"
tools="$sdk/cmdline-tools/latest/bin"
image='system-images;android-35;google_apis_playstore;x86_64'
avd=argon-pwa
port=5554
reports="$ARGON_UI_DIR/reports"

export PATH="$sdk/platform-tools:$PATH"
export ANDROID_AVD_HOME="$ARGON_UI_DIR/avd"
export ANDROID_SERIAL="emulator-$port"
mkdir -p "$ANDROID_AVD_HOME" "$reports"

"$tools/sdkmanager" --sdk_root="$sdk" --install emulator "$image"
"$tools/avdmanager" create avd --name "$avd" --package "$image" \
    --device pixel_7_pro <<< no
adb start-server

"$sdk/emulator/emulator" -avd "$avd" -port "$port" -accel on \
    -no-window -no-snapshot -no-audio -no-boot-anim -gpu software \
    > "$reports/emulator.log" 2>&1 &
emulator_pid=$!

stop_emulator() {
    local result=$?
    if (( result != 0 )); then
        timeout 10s adb logcat -d -t 2000 > "$reports/emulator-logcat.txt" 2>&1 || true
    fi
    timeout 10s adb emu kill >/dev/null 2>&1 || true
    kill "$emulator_pid" 2>/dev/null || true
    wait "$emulator_pid" 2>/dev/null || true
}
trap stop_emulator EXIT

deadline=$((SECONDS + 420))
until [[ "$(timeout 10s adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" == 1 ]]; do
    if ! kill -0 "$emulator_pid" 2>/dev/null || (( SECONDS >= deadline )); then
        echo 'Android Emulator failed to boot. See emulator.log.' >&2
        tail -n 50 "$reports/emulator.log" >&2
        exit 1
    fi
    sleep 2
done

adb shell input keyevent KEYCODE_WAKEUP
adb shell wm dismiss-keyguard
"$@"
