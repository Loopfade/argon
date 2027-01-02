"""Measure single-attempt starts on a disposable Argon Test profile."""
import os
import time

from android_adapter import APP, ACTIVITY, Unavailable, bounds, expect, preserving_cleanup
from android_home import HOME_READY, HOME_URL, theme, wait_foreground_document
from android_omnibox import position_matches
from android_theme import decode_frame, frame_png

CYCLES = 50
IDLE_SECONDS = 15 * 60


def launch_once(a, label):
    # browser_toolbar() may relaunch the activity. Never use it to qualify a start.
    started = time.monotonic()
    output = a.shell("am", "start", "-W", "-n", ACTIVITY, timeout=40)
    pid = a.process_id()
    a.observe(label + "-launch", {"pid": pid, "elapsed_ms": round((time.monotonic()-started)*1000),
                                  "status": output.splitlines()})
    expect("Status: ok" in output and pid.isdigit(), f"{label}: Argon не запустился.")
    deadline = started + 30
    while True:
        tree = a.tree()
        menus = [node for node in a.matches(tree, resource="menu_button")
                 if node.get("package") == APP and node.get("enabled") == "true"]
        expect(a.process_id() == pid, f"{label}: процесс завершился или сменился.")
        if menus and bounds(menus[-1]):
            return pid, bounds(menus[-1])
        expect(time.monotonic() < deadline, f"{label}: за 30 с не появилась панель браузера.")
        time.sleep(.3)


def cold_launch(a, label):
    a.disconnect_devtools()
    a.shell("am", "force-stop", APP)
    if a.process_id():
        raise Unavailable("Не подтверждена остановка процесса.", reason="PRECONDITION")
    return launch_once(a, label)


def has_content(frame):
    # Ignore SystemUI and browser controls. Require visible contrast within Home.
    w, h, pixels = frame
    values = [sum(pixels[i:i+3]) for y in range(h//6, 5*h//6, 3)
              for i in range(4*(y*w+w//12), 4*(y*w+11*w//12), 12)]
    return max(values) - min(values) >= 96


def home_ready(a, label, launched):
    pid, menu = launched
    try:
        wait_foreground_document(a, HOME_URL, HOME_READY, label=label)
    except Unavailable as error:
        expect(a.process_id() == pid, f"{label}: процесс пропал до появления Home.")
        if error.__cause__ is None:
            expect(False, f"{label}: активная домашняя страница не загрузилась.")
        raise
    frame = decode_frame(a.adb("exec-out", "screencap"))
    if not has_content(frame):
        time.sleep(1)
        frame = decode_frame(a.adb("exec-out", "screencap"))
    a.run.capture.snapshot(label, png=frame_png(frame))
    expect(has_content(frame), f"{label}: после загрузки Home виден однотонный экран.")
    expect(position_matches(menu, frame[:2], a.run.toolbar_position),
           f"{label}: изменилось положение панели.")
    expect(a.evaluate("""(async () => {
        const button = document.querySelector('#settings-button');
        if (!button || !button.getClientRects().length) return false;
        return await new Promise(resolve => requestAnimationFrame(() => resolve(
            document.visibilityState === 'visible' && !button.disabled)));
    })()""") is True and a.process_id() == pid, f"{label}: страница перестала отвечать.")


def saved_theme(a, label):
    expect(a.evaluate("""document.documentElement.dataset.theme === 'dark' &&
        document.querySelector('#theme-menu [data-theme-choice=dark]')?.getAttribute('aria-pressed') === 'true'""")
        is True, f"{label}: не сохранилась явно выбранная тёмная тема.")


def seed(a):
    a.home()
    theme(a, "dark")
    saved_theme(a, "prepare")
    # Prove disk persistence before measuring a restart or APK replacement.
    a.exit_app()
    a.disconnect_devtools()
    home_ready(a, "control", launch_once(a, "control"))
    saved_theme(a, "control")


def repeated(a):
    a.step(1)
    seed(a)
    a.step(2)
    for index in range(1, CYCLES + 1):
        label = f"cold-{index:02}"
        launched = cold_launch(a, label)
        home_ready(a, label, launched)
        saved_theme(a, label)
    a.step(3)
    a.tap(resource="menu_button")
    expect(a.find(resource="app_menu_list", required=False) is not None, "Меню не открылось.")
    a.dismiss_menu()
    expect(a.process_id() == launched[0], "Процесс сменился при открытии меню.")
    return f"{CYCLES} холодных запусков без очистки профиля. Home, тема, панель и меню проверены."


def upgrade(a):
    a.step(1)
    run = a.run
    baseline, candidate = run.identity.get("baseline"), run.identity["candidate"]
    if (not os.environ.get("ARGON_VISUAL_REDRIOD_CONTAINER") or not baseline
            or baseline["build_run_id"] == candidate["build_run_id"]
            or baseline["apk_sha256"] == candidate["apk_sha256"]):
        raise Unavailable("Нужны две разные подтверждённые сборки Argon Test и reDroid.",
                          reason="PRECONDITION")

    def restore():
        if not run.candidate_ready:
            a.disconnect_devtools()
            run.restore_candidate(a.case)

    with preserving_cleanup(a, "start-upgrade", restore):
        a.disconnect_devtools()
        run.candidate_ready = False
        a.adb("uninstall", APP, timeout=60)
        run.verify_install(run.root / "baseline/test.apk", baseline)
        a.prepare()
        seed(a)
        a.step(2)
        a.disconnect_devtools()
        run.verify_install(run.root / "candidate/test.apk", candidate, replace=True)
        a.step(3)
        home_ready(a, "updated", launch_once(a, "updated"))
        saved_theme(a, "updated")
        home_ready(a, "updated-cold", cold_launch(a, "updated-cold"))
        saved_theme(a, "updated-cold")
    return "После обновления без очистки данных первый и повторный запуски сохранили тему и панель."


def idle_reboot(a):
    from start_boot import isolated_guest, reboot
    a.step(1)
    with isolated_guest(a):
        seed(a)
        a.disconnect_devtools()
        a.key("KEYCODE_HOME")
        started = time.monotonic()
        if any(node.get("package") == APP for node in a.tree().iter("node")):
            raise Unavailable("Не подтверждён уход Argon в фон.", reason="PRECONDITION")
        a.step(2)
        time.sleep(IDLE_SECONDS)
        elapsed = time.monotonic() - started
        a.observe("idle", {"elapsed_seconds": elapsed})
        if elapsed < IDLE_SECONDS:
            raise Unavailable("Простой был прерван.")
        a.key("KEYCODE_WAKEUP")
        a.shell("wm", "dismiss-keyguard")
        home_ready(a, "after-idle", launch_once(a, "after-idle"))
        saved_theme(a, "after-idle")
        a.step(3)
        a.disconnect_devtools()
        reboot(a)
        home_ready(a, "after-boot", launch_once(a, "after-boot"))
        saved_theme(a, "after-boot")
    return "После 15 минут в фоне и перезагрузки гостевой Android Home доступна, тема и панель сохранены."


CASES = {"START-001": repeated, "START-004": upgrade, "START-005": idle_reboot}
