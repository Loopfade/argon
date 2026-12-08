#!/usr/bin/env bash
# Install a code-free native Activity only in the disposable reDroid guest.
set -euo pipefail
out="$1"
mkdir -p "$out"
package=org.argon.regression.linkhandler
host=argon-visual.example.com
# Use resources built with the host aapt package, not the newer guest
# Android 15 resource table (the latter cannot be parsed by host aapt).
framework="$(dpkg -L android-framework-res | grep '/framework-res\.apk
keytool -genkeypair -keystore "$out/key.p12" -storetype PKCS12 \
    -storepass fixture-password -keypass fixture-password -alias local-test \
    -keyalg RSA -keysize 2048 -validity 1 -dname 'CN=Argon local fixture' -noprompt
apksigner sign --ks "$out/key.p12" --ks-key-alias local-test \
    --ks-pass pass:fixture-password --key-pass pass:fixture-password \
    --out "$out/handler.apk" "$out/unsigned.apk"
apksigner verify "$out/handler.apk"
adb install -r "$out/handler.apk"
# Approve this synthetic domain only, inside this disposable test device.
adb shell pm set-app-links --package "$package" 2 "$host"
adb shell pm set-app-links-allowed --user 0 --package "$package" true
adb shell pm get-app-links --user 0 "$package"
resolved="$(adb shell cmd package resolve-activity --brief -a android.intent.action.VIEW \
    -c android.intent.category.BROWSABLE -d "https://$host/" | tr -d '\r')"
printf '%s\n' "$resolved"
grep -q "^$package/" <<<"$resolved"
started="$(adb shell am start -W -a android.intent.action.VIEW -d "https://$host/" \
    -n "$package/android.app.Activity" | tr -d '\r')"
printf '%s\n' "$started"
grep -Fxq 'Status: ok' <<<"$started"
grep -q "^Activity: $package/" <<<"$started"
adb shell input keyevent KEYCODE_BACK
)"
test -f "$framework"
aapt package -f -M tests/android/fixtures/navigation/AndroidManifest.xml \
    -I "$framework" -F "$out/unsigned.apk"
keytool -genkeypair -keystore "$out/key.p12" -storetype PKCS12 \
    -storepass fixture-password -keypass fixture-password -alias local-test \
    -keyalg RSA -keysize 2048 -validity 1 -dname 'CN=Argon local fixture' -noprompt
apksigner sign --ks "$out/key.p12" --ks-key-alias local-test \
    --ks-pass pass:fixture-password --key-pass pass:fixture-password \
    --out "$out/handler.apk" "$out/unsigned.apk"
apksigner verify "$out/handler.apk"
adb install -r "$out/handler.apk"
# Approve this synthetic domain only, inside this disposable test device.
adb shell pm set-app-links --package "$package" 2 "$host"
adb shell pm set-app-links-allowed --user 0 --package "$package" true
adb shell pm get-app-links --user 0 "$package"
resolved="$(adb shell cmd package resolve-activity --brief -a android.intent.action.VIEW \
    -c android.intent.category.BROWSABLE -d "https://$host/" | tr -d '\r')"
printf '%s\n' "$resolved"
grep -q "^$package/" <<<"$resolved"
started="$(adb shell am start -W -a android.intent.action.VIEW -d "https://$host/" \
    -n "$package/android.app.Activity" | tr -d '\r')"
printf '%s\n' "$started"
grep -Fxq 'Status: ok' <<<"$started"
grep -q "^Activity: $package/" <<<"$started"
adb shell input keyevent KEYCODE_BACK
