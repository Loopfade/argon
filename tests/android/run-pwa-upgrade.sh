#!/usr/bin/env bash
set -euo pipefail
shopt -s nullglob

flow_source="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/maestro" && pwd)"
flows="$ARGON_UI_DIR/maestro"
reports="$ARGON_UI_DIR/reports"
app_id=app.titaniumru.browser.test
mkdir -p -- "$reports" "$flows"
pending_webapk="$reports/pending-webapk.txt"
shortcut_fallback="$reports/shortcut-fallback.txt"
rm -f -- "$pending_webapk" "$shortcut_fallback"
cp -- "$flow_source"/*.yml "$flows/"
cd -- "$flows"

capture_failure() {
    local label="$1"
    local remote="/data/local/tmp/argon-upgrade-$label.xml"
    timeout 15s adb exec-out screencap -p > "$reports/failure-$label.png" || rm -f "$reports/failure-$label.png"
    if timeout 35s adb shell uiautomator dump "$remote" >> "$reports/capture-$label.log" 2>&1; then
        timeout 15s adb exec-out cat "$remote" > "$reports/failure-$label.xml" || rm -f "$reports/failure-$label.xml"
    fi
    timeout 10s adb shell rm -f "$remote" >/dev/null 2>&1 || true
}

logcat_pid=
save_diagnostics() {
    local result=$?
    if (( result != 0 )); then
        capture_failure final
    fi
    if [[ -n "$logcat_pid" ]]; then
        kill "$logcat_pid" 2>/dev/null || true
        wait "$logcat_pid" 2>/dev/null || true
    fi
}
trap save_diagnostics EXIT

baseline=("$ARGON_UI_DIR"/baseline/*.apk)
candidate=("$ARGON_UI_DIR"/candidate/*.apk)
if (( ${#baseline[@]} != 1 || ${#candidate[@]} != 1 )); then
    echo "Expected exactly one APK in each downloaded artifact" >&2
    exit 1
fi

sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:?Android SDK is required}}"
aapt2="$(find "$sdk/build-tools" -type f -name aapt2 | sort -V | tail -n 1)"
if [[ ! -x "$aapt2" ]]; then
    echo "Android SDK Build Tools must include aapt2" >&2
    exit 1
fi
for apk in "${baseline[0]}" "${candidate[0]}"; do
    apk_id="$("$aapt2" dump badging "$apk" | awk -F"'" '/^package: / { print $2 }')"
    if [[ "$apk_id" != "$app_id" ]]; then
        echo "Expected package $app_id in $apk, got $apk_id" >&2
        exit 1
    fi
done
sha256sum "${baseline[0]}" "${candidate[0]}" > "$reports/apk-sha256.txt"

abis="$(adb shell getprop ro.product.cpu.abilist | tr -d '\r')"
if [[ ",$abis," != *,arm64-v8a,* ]]; then
    echo "The emulator must support arm64-v8a. Reported ABIs: $abis" >&2
    exit 1
fi
adb logcat -v threadtime -T 1 > "$reports/logcat.txt" 2>&1 &
logcat_pid=$!

stage() {
    local name="$1"
    local expectation="$2"
    printf '%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "$name" "$expectation" |
        tee -a "$reports/expected.tsv"
    adb shell log -t ArgonUiCheck "$name"
    if [[ -n "${ARGON_VISUAL_REPORT_ID:-}" ]]; then
        local step=""
        case "$name" in
            baseline-install) step=1 ;;
            baseline-pwa-list) step=2 ;;
            candidate-install) step=3 ;;
            candidate-first-open) step=4 ;;
            candidate-empty) step=5 ;;
        esac
        if [[ -n "$step" ]]; then
            adb shell log -t ArgonUiCheck "ARGON_VISUAL report=$ARGON_VISUAL_REPORT_ID case=PWA-003 event=STEP step=$step"
        fi
    fi
}

run_flow() {
    local label="$1"
    local flow="$2"
    shift 2
    local result=0
    maestro test -e "ARGON_APP_ID=$app_id" \
        --format junit --output "$reports/$label.xml" \
        --test-output-dir "$reports/$label" "$@" "$flows/$flow.yml" 2>&1 |
        tee "$reports/$label.log" || result=$?
    if (( result != 0 )); then capture_failure "$label"; fi
    return "$result"
}

webapk_packages() {
    adb shell pm list packages org.chromium.webapk |
        tr -d '\r' | sed -n 's/^package://p' | LC_ALL=C sort -u
}

demo_packages=()
install_pwa() {
    local label="$1"
    local url="$2"
    local before
    printf '%s\n' "$url" > "$pending_webapk"
    before="$(webapk_packages)"
    stage "install-$label" "Android установил один демонстрационный WebAPK"
    adb shell am start -W -a android.intent.action.VIEW -d "$url" -p "$app_id"
    if [[ -n "${ARGON_VISUAL_REPORT_ID:-}" ]]; then
        python3 "$flow_source/../../visual/pwa_readiness.py" "$reports" "$label" "$url"
    fi
    local flow_status=0
    local output="$reports/install-$label"
    mkdir -p -- "$output"
    find "$output" -type f -name pwa-shortcut-fallback.png -delete
    # Maestro may fail after taking the shortcut screenshot.
    run_flow "install-$label" install-pwa || flow_status=$?
    if [[ -n "$(find "$output" -type f -name pwa-shortcut-fallback.png -size +0c -print -quit)" ]]; then
        printf '%s\n' "$url" > "$shortcut_fallback"
        if [[ -n "${ARGON_VISUAL_REPORT_ID:-}" ]]; then
            python3 "$flow_source/../../visual/pwa_readiness.py" "$reports" "$label" "$url" --shortcut
        fi
        echo "Android offered a launcher shortcut in place of a WebAPK for $url" >&2
        return 1
    fi
    if (( flow_status != 0 )); then return "$flow_status"; fi
    local deadline=$((SECONDS + 120))
    local current added
    while (( SECONDS < deadline )); do
        current="$(webapk_packages)"
        added="$(LC_ALL=C comm -13 <(printf '%s\n' "$before") <(printf '%s\n' "$current"))"
        if [[ -n "$added" ]]; then
            if [[ ! "$added" =~ ^org\.chromium\.webapk\.[[:alnum:]_.]+$ ]]; then
                echo "Expected one new WebAPK after installing $url, got: $added" >&2
                return 1
            fi
            demo_packages+=("$added")
            printf '%s\t%s\n' "$label" "$added" >> "$reports/demo-packages.tsv"
            rm -- "$pending_webapk"
            return 0
        fi
        sleep 2
    done
    echo "No WebAPK appeared after installing $url on the baseline APK" >&2
    return 1
}

verify_webapks() {
    local installed package
    installed="$(webapk_packages)" || return 1
    if (( ${#demo_packages[@]} != 2 )) || [[ "${demo_packages[0]}" == "${demo_packages[1]}" ]]; then
        echo "Expected two distinct baseline WebAPKs" >&2
        return 1
    fi
    for package in "${demo_packages[@]}"; do
        if ! grep -Fxq -- "$package" <<< "$installed"; then
            echo "Missing baseline WebAPK: $package" >&2
            return 1
        fi
    done
}

stage baseline-install "Прежний Argon Test установлен"
adb install "${baseline[0]}" 2>&1 | tee "$reports/baseline-install.log"
run_flow start-baseline start-browser
if [[ -n "${ARGON_TOOLBAR_POSITION:-}" ]]; then
    python3 "$flow_source/../../visual/verify_toolbar_position.py" "$ARGON_TOOLBAR_POSITION" "$reports/toolbar-baseline.json"
fi
stage baseline-empty "При первом показе без WebAPK отображается пустой список"
run_flow baseline-empty pwa-empty
install_pwa squoosh https://squoosh.app/
install_pwa pwa-today https://whatpwacando.today/
verify_webapks
# Use the same names at all three checkpoints, independently of PWA-002.
pair_names=(-e 'ARGON_PAIR_FIRST=Squoosh' -e 'ARGON_PAIR_SECOND=(?i:What PWA Can Do Today[?]?|PWA Today)')
stage baseline-pwa-list "Обе PWA на месте; второй вход даёт эталон оформления"
run_flow baseline-pwa-list pwa-list "${pair_names[@]}" -e CHECK_REFERENCE=false -e REOPEN_PWA_LIST=true
mapfile -t references < <(find "$reports/baseline-pwa-list" -type f -name pwa-list.png)
if (( ${#references[@]} != 1 )); then
    echo "Expected one reference screenshot from the baseline's second opening" >&2
    exit 1
fi
cp -- "${references[0]}" "$flows/pwa-reference.png"
cp -- "${references[0]}" "$reports/pwa-reference.png"

stage candidate-install "Обновление на том же устройстве сохраняет данные Argon Test"
adb install -r "${candidate[0]}" 2>&1 | tee "$reports/candidate-install.log"

verify_webapks
result=0
stage candidate-first-open "Обе PWA видны с первого входа, оформление совпадает с эталоном"
run_flow candidate-first-open pwa-list "${pair_names[@]}" -e CHECK_REFERENCE=true -e REOPEN_PWA_LIST=false || result=1
stage candidate-reopen "При повторном входе те же PWA и оформление совпадает с эталоном"
run_flow candidate-reopen pwa-list "${pair_names[@]}" -e CHECK_REFERENCE=true -e REOPEN_PWA_LIST=true || result=1
if [[ -n "${ARGON_TOOLBAR_POSITION:-}" ]]; then
    python3 "$flow_source/../../visual/verify_toolbar_position.py" "$ARGON_TOOLBAR_POSITION" "$reports/toolbar-candidate.json" --verify-only || result=1
fi

stage candidate-empty "После удаления двух демонстрационных WebAPK виден пустой список"
for package in "${demo_packages[@]}"; do
    adb uninstall "$package"
done
run_flow candidate-empty pwa-empty || result=1
exit "$result"
