"""Measure real settings-card pixels, not only accessibility labels."""

import re
import time

from android_adapter import Unavailable, bounds, expect
from android_theme import decode_frame, frame_png, screen_color


def visible_rows(tree, labels):
    lists = [node for node in tree.iter("node")
             if node.get("resource-id", "").endswith(":id/recycler_view") and bounds(node)]
    if not lists:
        return None, []
    # In a split settings activity, the last recycler is the detail pane.
    view = lists[-1]
    result = []
    for pattern in labels:
        matches = [(row, node) for row in view if bounds(row)
                   for node in row.iter("node") if bounds(node)
                   and re.fullmatch(pattern, node.get("text", ""), re.IGNORECASE)]
        if len(matches) != 1:
            return bounds(view), []
        row, label = matches[0]
        result.append((bounds(row), bounds(label)))
    return bounds(view), result


def density(a):
    result = a.shell("wm", "density")
    values = re.findall(r"(?:Physical|Override) density: (\d+)", result)
    if not values:
        raise Unavailable("Android не сообщил плотность для измерения карточек.")
    return int(values[-1]) / 160


def unclipped(view, rows):
    return bool(rows) and all(view[1] < row[1] < row[3] < view[3]
                              and view[0] <= row[0] < row[2] <= view[2] for row, _ in rows)


def pixel(frame, x, y):
    w, h, raw = frame
    if not (0 <= x < w and 0 <= y < h):
        raise Unavailable("Точка измерения карточки вне снимка.")
    at = (y * w + x) * 4
    return tuple(raw[at:at+3])


def delta(a, b):
    return max(abs(x - y) for x, y in zip(a, b))


def near(value, color, tolerance=3):
    return delta(value, color) <= tolerance


def card_metrics(frame, view, rows, dp, *, app_pair=False):
    # The pinned Chromium containment contract uses 16dp horizontal outer
    # and inner margins, a 2dp inter-row gap and 4dp internal corners.
    # An unchanged Add row supplies a same-frame palette reference. The
    # tested rows must differ from the gutter, not just match each other.
    def px(value):
        return max(1, round(value * dp))

    control = rows[0][0]
    l, t, r, b = control
    reference = screen_color(frame, (l + px(5), t + px(8), l + px(11), b - px(8)))
    gutter = screen_color(frame, (l - px(8), t + px(8), l - px(4), b - px(8)))
    records, failures = [], []
    if delta(reference, gutter) < 10:
        failures.append("Фон первой карточки не отличается от фона списка.")
    previous = None
    for index, (row, label) in enumerate(rows):
        l, t, r, b = row
        x, y = label[:2]
        if (b-t) <= px(16) or l < px(8):
            raise Unavailable("Карточка слишком мала или обрезана для измерения.")
        left, right = l-view[0], view[2]-r
        gap = t-previous[3] if previous else None
        fill_left = screen_color(frame, (l+px(5), t+px(8), l+px(11), b-px(8)))
        fill_right = screen_color(frame, (r-px(11), t+px(8), r-px(5), b-px(8)))
        record = {"bounds": row, "outer_dp": [left/dp, right/dp],
                  "label_left_dp": (x-l)/dp, "gap_dp": gap/dp if gap is not None else None,
                  "left_fill": fill_left, "right_fill": fill_right, "corners": {}}
        if abs(left/dp-16) > 1 or abs(right/dp-16) > 1:
            failures.append(f"Карточка {index}: неверный внешний отступ.")
        if gap is not None and abs(gap/dp-2) > 1:
            failures.append(f"Карточка {index}: неверный промежуток.")
        if (index or app_pair) and abs((x-l)/dp-16) > 1:
            failures.append(f"Карточка {index}: неверный отступ текста.")
        if not (near(fill_left, reference) and near(fill_right, reference)):
            failures.append(f"Карточка {index}: фон отличается от первой карточки.")
        # The Add row has large outside top corners. Its bottom
        # corners border the inserted rows. Other rows here are internal
        # (each list has an explanation following the individual entries).
        for name, cx, cy, dx, dy in (
            ("top-left", l, t, 1, 1), ("top-right", r-1, t, -1, 1),
            ("bottom-left", l, b-1, 1, -1), ("bottom-right", r-1, b-1, -1, -1)):
            outer_top = index == 0 and name.startswith("top")
            corner = pixel(frame, cx, cy)
            horizontal = pixel(frame, cx+dx*px(5), cy)
            vertical = pixel(frame, cx, cy+dy*px(5))
            record["corners"][name] = [corner, horizontal, vertical]
            outer_bottom = app_pair and index == len(rows)-1 and name.startswith("bottom")
            if outer_top or outer_bottom:
                far_horizontal = pixel(frame, cx+dx*px(28), cy)
                far_vertical = pixel(frame, cx, cy+dy*px(28))
                record["corners"][name] += [far_horizontal, far_vertical]
                if not (near(corner, gutter) and near(horizontal, gutter) and near(vertical, gutter)
                        and near(far_horizontal, reference) and near(far_vertical, reference)):
                    failures.append(f"Карточка {index}: неверное внешнее скругление {name}.")
            elif not (near(corner, gutter) and near(horizontal, reference) and near(vertical, reference)):
                failures.append(f"Карточка {index}: неверное внутреннее скругление {name}.")
        records.append(record)
        previous = row
    return {"reference": reference, "gutter": gutter, "rows": records, "failures": failures}


def capture_cards(a, label, add_label, item_labels, *, expectation=1):
    labels = (add_label, *item_labels)
    dp = density(a)
    a.find(labels[-1], scroll=True)
    view = None
    for attempt in range(8):
        tree = a.tree()
        view, rows = visible_rows(tree, labels)
        if view and unclipped(view, rows):
            break
        if not view:
            raise Unavailable("Нативный список карточек отсутствует.")
        # Bring the clipped lower edge into view. If the Add row has
        # scrolled out, find it and move down by a smaller amount.
        if not rows:
            a.find(add_label, scroll=True)
        left, top, right, bottom = view
        x = (left+right)//2
        y = top + (bottom-top)*3//4
        a.shell("input", "swipe", x, y, x, y-(bottom-top)//5, 400)
        time.sleep(.35)
    else:
        raise Unavailable("Не все карточки полностью видны одновременно.")
    last = None
    for _ in range(3):
        before = visible_rows(a.tree(), labels)
        if not before[0] or not unclipped(*before):
            continue
        frame = decode_frame(a.adb("exec-out", "screencap"))
        after = visible_rows(a.tree(), labels)
        if before != after:
            continue
        measured = card_metrics(frame, *before, dp)
        # Compare two independent observations; do not choose a frame
        # because it happens to match the expected visual appearance.
        if last == measured:
            a.observe(label+"-card-metrics", measured)
            a.run.capture.snapshot(label, dump=True, png=frame_png(frame))
            expect(not measured["failures"], "; ".join(measured["failures"]), expectation)
            return measured
        last = measured
    if last is not None:
        a.observe(label+"-unstable-card-metrics", last)
    raise Unavailable("Не подтверждена стабильная геометрия и палитра карточек.")
