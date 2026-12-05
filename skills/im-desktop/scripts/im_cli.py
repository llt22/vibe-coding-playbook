#!/usr/bin/env python3
"""微信 / 飞书桌面端统一读写与发送 CLI（基于 agent-desktop）。

支持能力：
  sessions  只读获取当前左侧会话列表（不点开、不消红点）
  read      进入指定会话读取右侧最近 N 条完整消息（自动恢复原前台应用焦点）
  send      向指定会话发送消息（仅限明确授权对象）
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

LARK_APP = "com.electron.lark"
WECHAT_APP = "com.tencent.xinWeChat"

# 飞书窗口相对坐标常量
LARK_LIST_X_MIN = 240
LARK_LIST_X_MAX = 620
LARK_UNREAD_X = (280, 322)
LARK_NAME_X = (315, 355)
LARK_TIME_X_MIN = 450
LARK_MSG_X_MIN = 615
LARK_TIME_RE = re.compile(r"^(\d{1,2}:\d{2}|\d{1,2}月\d{1,2}日|昨天|星期.|\d{4}/\d{1,2}/\d{1,2})$")

WECHAT_COUNT_RE = re.compile(r"^\[(\d+)条\]\s*(.*)$")
WECHAT_TIME_RE = re.compile(r"^(\d{1,2}:\d{2}|\d{2}/\d{2}|昨天|星期.|\d{4}/\d{1,2}/\d{1,2})$")


def normalize_app(app):
    a = (app or "").lower().strip()
    if a in ("wechat", "wx", "微信", WECHAT_APP.lower()):
        return WECHAT_APP
    if a in ("lark", "feishu", "飞书", LARK_APP.lower(), "com.electron.lark.iron"):
        return LARK_APP
    raise ValueError(f"不支持的应用: {app}")


def run_ad(args, timeout=20):
    res = subprocess.run(
        ["agent-desktop", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if not res.stdout.strip():
        raise RuntimeError(res.stderr.strip() or f"agent-desktop 无输出: {args}")
    return json.loads(res.stdout)


def get_frontmost_bundle():
    res = subprocess.run(
        ["osascript", "-e",
         'tell application "System Events" to get bundle identifier of first application process whose frontmost is true'],
        capture_output=True, text=True, timeout=5,
    )
    bid = (res.stdout or "").strip()
    return bid if bid and bid != "missing value" else None


def activate_bundle(bundle_id, wait_focused=False, timeout=2.5):
    if not bundle_id:
        return
    subprocess.run(["open", "-b", bundle_id], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    if not wait_focused:
        return
    app_arg = normalize_app(bundle_id)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            wins = run_ad(["list-windows", "--app", app_arg], timeout=5).get("data") or []
            if any(w.get("is_focused") for w in wins):
                return
        except Exception:
            pass
        time.sleep(0.15)


def is_app_minimized(bundle_id):
    bundle_id = normalize_app(bundle_id)
    try:
        win_env = run_ad(["list-windows", "--app", bundle_id], timeout=8)
        wins = win_env.get("data") or []
        return bool(wins) and all(w.get("minimized") for w in wins)
    except Exception:
        return False


def _lark_main_window():
    win_env = run_ad(["list-windows", "--app", LARK_APP], timeout=15)
    wins = win_env.get("data") or []
    if not wins:
        raise RuntimeError("飞书主窗口不存在（可能未登录或未打开）")
    return max(wins, key=lambda w: (w.get("bounds") or {}).get("height", 0))


def _lark_all_statictext(win_id):
    env = run_ad(
        ["find", "--app", LARK_APP, "--window-id", win_id,
         "--role", "statictext", "--limit", "0", "--timeout-ms", "15000"],
        timeout=25,
    )
    if not env.get("ok"):
        raise RuntimeError(env.get("error", {}).get("message", "读取飞书失败"))
    return env["data"]["matches"]


def read_lark_sessions():
    """读取飞书左侧可见会话列表，返回 {会话名: {unread, preview, time, muted, click_xy}}。"""
    main_win = _lark_main_window()
    wb = main_win["bounds"]
    win_x = wb.get("x", 0)
    bottom = wb.get("y", 0) + wb.get("height", 0)
    win_id = main_win["id"]

    matches = _lark_all_statictext(win_id)
    cells = []
    for i, m in enumerate(matches):
        b = m.get("bounds") or {}
        text = (m.get("name") or "").strip()
        if not text or b.get("y", 0) >= bottom - 20:
            continue
        rel_x = b.get("x", 0) - win_x
        if LARK_LIST_X_MIN <= rel_x <= LARK_LIST_X_MAX:
            cells.append((i, rel_x, b.get("y", 0), text, b.get("x", 0), b.get("height", 16)))

    time_rows = [
        (c[2], c[3]) for c in cells
        if c[1] >= LARK_TIME_X_MIN and LARK_TIME_RE.match(c[3])
    ]

    def match_time(y):
        for ty, tval in time_rows:
            if abs(ty - y) <= 4:
                return tval
        return None

    names = [
        c for c in cells
        if LARK_NAME_X[0] <= c[1] <= LARK_NAME_X[1] and match_time(c[2]) is not None
    ]
    if not names:
        return {}

    sessions = {}
    for n in names:
        sessions[n[3]] = {
            "unread": 0,
            "preview": "",
            "time": match_time(n[2]) or "",
            "muted": False,
            "click_xy": [int(round(win_x + 380)), int(round(n[2] + 12))],
        }

    for c in cells:
        if not (LARK_UNREAD_X[0] <= c[1] <= LARK_UNREAD_X[1]) or not c[3].isdigit():
            continue
        same_row = [n for n in names if abs(n[2] - c[2]) <= 4]
        after = [n for n in same_row if n[0] > c[0]]
        before = [n for n in same_row if n[0] < c[0]]
        target = after[0] if after else (before[-1] if before else None)
        if target:
            sessions[target[3]]["unread"] = int(c[3])

    for i, n in enumerate(names):
        end = names[i + 1][0] if i + 1 < len(names) else float("inf")
        parts, last_x = [], None
        for c in cells:
            if not (n[0] < c[0] < end):
                continue
            if not (LARK_NAME_X[0] <= c[1] <= LARK_TIME_X_MIN):
                continue
            if c[2] < n[2] + 8:
                continue
            if last_x is not None and c[1] - last_x > 6:
                parts.append(" ")
            parts.append(c[3])
            last_x = c[1]
        sessions[n[3]]["preview"] = "".join(parts).strip()

    return sessions


def read_wechat_sessions():
    """读取微信左侧会话列表，返回 {会话名: {unread, preview, time, muted, pinned, click_xy}}。"""
    find_env = run_ad(
        ["find", "--app", WECHAT_APP, "--native-id", "session_list",
         "--limit", "1", "--timeout-ms", "8000"],
        timeout=15,
    )
    if not find_env.get("ok") or not find_env.get("data", {}).get("matches"):
        raise RuntimeError("未找到微信会话列表（微信可能未登录或未打开主窗口）")

    list_ref = find_env["data"]["matches"][0]["ref_id"]
    snap_env = run_ad(
        ["snapshot", "--app", WECHAT_APP, "--root", list_ref,
         "--compact", "--timeout-ms", "8000"],
        timeout=15,
    )
    if not snap_env.get("ok"):
        raise RuntimeError(snap_env.get("error", {}).get("message", "读取微信失败"))

    sessions = {}
    for child in snap_env["data"]["tree"].get("children", []):
        raw = child.get("name") or ""
        nid = (child.get("native_id") or {}).get("value") or ""
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if not lines:
            continue

        chat_name = nid[len("session_item_"):] if nid.startswith("session_item_") else lines[0]
        body_lines = lines[1:] if lines[0] == chat_name else lines[:]
        muted = "消息免打扰" in body_lines
        pinned = "已置顶" in body_lines

        unread = 0
        msg_time = ""
        preview_parts = []
        for ln in body_lines:
            if ln in ("消息免打扰", "已置顶"):
                continue
            mc = WECHAT_COUNT_RE.match(ln)
            if mc:
                unread = int(mc.group(1))
                rest = mc.group(2).strip()
                if rest:
                    preview_parts.append(rest)
                continue
            if WECHAT_TIME_RE.match(ln):
                msg_time = ln
                continue
            preview_parts.append(ln)

        b = child.get("bounds") or {}
        click_xy = None
        if b.get("width") and b.get("height"):
            click_xy = [int(round(b["x"] + b["width"] / 2)), int(round(b["y"] + b["height"] / 2))]

        sessions[chat_name] = {
            "unread": unread,
            "preview": " ".join(preview_parts).strip(),
            "time": msg_time,
            "muted": muted,
            "pinned": pinned,
            "click_xy": click_xy,
        }
    return sessions


def read_app_sessions(app):
    bundle = normalize_app(app)
    if bundle == LARK_APP:
        return read_lark_sessions()
    if bundle == WECHAT_APP:
        return read_wechat_sessions()
    return {}


def _wechat_current_chat_title():
    for nid in ("current_chat_name_label", "big_title_line_h_view"):
        try:
            r = run_ad(["find", "--app", WECHAT_APP, "--native-id", nid, "--limit", "1"], timeout=8)
            matches = r.get("data", {}).get("matches") or []
            if matches:
                val = (matches[0].get("name") or "").strip()
                val = re.sub(r"\(\d+\)$", "", val).strip()
                if val:
                    return val
        except Exception:
            pass
    return ""


def _open_wechat_chat(chat_name):
    """置前并打开微信指定会话。若已停在该会话则直接返回；否则优先点列表项，再走搜索。"""
    if _wechat_current_chat_title() == chat_name:
        return
    activate_bundle(WECHAT_APP, wait_focused=True)
    time.sleep(0.2)

    item_env = run_ad(
        ["find", "--app", WECHAT_APP, "--native-id", f"session_item_{chat_name}",
         "--limit", "1", "--timeout-ms", "6000"],
        timeout=12,
    )
    matches = item_env.get("data", {}).get("matches") or []
    if matches and (matches[0].get("bounds") or {}).get("width"):
        b = matches[0]["bounds"]
        x = int(round(b["x"] + b["width"] / 2))
        y = int(round(b["y"] + b["height"] / 2))
        run_ad(["--headed", "mouse-click", "--xy", f"{x},{y}"], timeout=10)
        time.sleep(0.6)
        return

    # 列表里不在当前视口时，走搜索框
    srch = run_ad(["find", "--app", WECHAT_APP, "--role", "textfield", "--name", "搜索", "--limit", "1"], timeout=10)
    s_matches = srch.get("data", {}).get("matches") or []
    if not s_matches:
        raise RuntimeError(f"微信未找到会话「{chat_name}」且无法定位搜索框")
    b = s_matches[0].get("bounds") or {}
    if b.get("width"):
        run_ad(["--headed", "mouse-click", "--xy", f"{int(b['x']+b['width']/2)},{int(b['y']+b['height']/2)}"], timeout=10)
    run_ad(["--headed", "type", s_matches[0]["ref_id"], chat_name], timeout=10)
    time.sleep(0.9)
    run_ad(["--headed", "press", "return"], timeout=10)
    time.sleep(0.5)


def _open_lark_chat(chat_name):
    """置前并打开飞书指定会话。优先点可见列表坐标，否则 cmd+k 粘贴搜索。"""
    main_win = _lark_main_window()
    was_minimized = bool(main_win.get("minimized"))
    if was_minimized:
        run_ad(["restore", "--app", LARK_APP, "--window-id", main_win["id"]], timeout=10)
        time.sleep(0.4)
    activate_bundle(LARK_APP, wait_focused=True)
    time.sleep(0.15)

    sessions = read_lark_sessions()
    if chat_name in sessions and sessions[chat_name].get("click_xy"):
        x, y = sessions[chat_name]["click_xy"]
        run_ad(["--headed", "mouse-click", "--xy", f"{x},{y}"], timeout=10)
        time.sleep(0.55)
        return

    # 走 cmd+k + 剪贴板粘贴搜索（飞书浮层不支持直接 type）
    prev_clip = None
    try:
        prev_clip = run_ad(["clipboard-get"], timeout=5).get("data", {}).get("text")
    except Exception:
        pass
    try:
        run_ad(["clipboard-set", chat_name], timeout=5)
        run_ad(["--headed", "press", "cmd+k"], timeout=10)
        time.sleep(0.6)
        run_ad(["--headed", "press", "cmd+v"], timeout=10)
        time.sleep(0.9)
        run_ad(["--headed", "press", "return"], timeout=10)
        time.sleep(0.6)
    finally:
        if prev_clip is not None:
            try:
                run_ad(["clipboard-set", prev_clip], timeout=5)
            except Exception:
                pass


def _read_wechat_current_messages(limit=15):
    r = run_ad(["find", "--app", WECHAT_APP, "--native-id", "chat_message_list", "--limit", "1"], timeout=10)
    matches = r.get("data", {}).get("matches") or []
    if not matches:
        raise RuntimeError("未找到微信右侧消息区 chat_message_list")
    snap = run_ad(["snapshot", "--app", WECHAT_APP, "--root", matches[0]["ref_id"], "--compact"], timeout=12)
    items = []
    for c in snap["data"]["tree"].get("children", []):
        txt = (c.get("name") or "").strip()
        if not txt:
            continue
        nid = (c.get("native_id") or {}).get("value") or ""
        kind = "msg" if nid == "chat_bubble_item_view" else "meta"
        items.append({"kind": kind, "text": txt})
    return items[-limit:]


def _read_lark_current_messages(limit=20):
    main_win = _lark_main_window()
    wb = main_win["bounds"]
    win_x = wb.get("x", 0)
    win_y = wb.get("y", 0)
    win_h = wb.get("height", 900)
    matches = _lark_all_statictext(main_win["id"])

    raw_nodes = []
    for m in matches:
        b = m.get("bounds") or {}
        txt = (m.get("name") or "").strip()
        if not txt or txt in ("\u200b", "新消息", "Shift + Enter 换行"):
            continue
        rel_x = b.get("x", 0) - win_x
        rel_y = b.get("y", 0) - win_y
        if rel_x >= LARK_MSG_X_MIN and 95 <= rel_y <= win_h - 140:
            raw_nodes.append((rel_y, rel_x, txt))

    raw_nodes.sort(key=lambda t: (t[0], t[1]))
    lines = []
    cur_y, cur_parts = None, []
    for y, x, txt in raw_nodes:
        if cur_y is None or abs(y - cur_y) <= 5:
            cur_y = y if cur_y is None else cur_y
            cur_parts.append(txt)
        else:
            lines.append({"kind": "msg", "text": " ".join(cur_parts)})
            cur_y, cur_parts = y, [txt]
    if cur_parts:
        lines.append({"kind": "msg", "text": " ".join(cur_parts)})
    return lines[-limit:]


def read_chat_messages(app, chat_name, limit=15, restore_focus=True):
    """打开指定会话并读取右侧最近的消息全文。"""
    bundle = normalize_app(app)
    prev_app = get_frontmost_bundle() if restore_focus else None
    try:
        if bundle == WECHAT_APP:
            _open_wechat_chat(chat_name)
            msgs = _read_wechat_current_messages(limit=limit)
        elif bundle == LARK_APP:
            _open_lark_chat(chat_name)
            msgs = _read_lark_current_messages(limit=limit)
        else:
            msgs = []
        return {"app": bundle, "chat": chat_name, "messages": msgs}
    finally:
        if prev_app and prev_app != bundle:
            activate_bundle(prev_app)


def send_chat_message(app, chat_name, text, restore_focus=True):
    """打开指定会话并发送文本消息。"""
    bundle = normalize_app(app)
    prev_app = get_frontmost_bundle() if restore_focus else None
    try:
        if bundle == WECHAT_APP:
            _open_wechat_chat(chat_name)
            inp = run_ad(["find", "--app", WECHAT_APP, "--native-id", "chat_input_field", "--limit", "1"], timeout=10)
            ref = inp["data"]["matches"][0]["ref_id"]
            run_ad(["set-value", ref, text], timeout=10)
            btn = run_ad(["find", "--app", WECHAT_APP, "--role", "button", "--name", "发送", "--exact", "--limit", "1"], timeout=10)
            b = btn["data"]["matches"][0]["bounds"]
            run_ad(["--headed", "mouse-click", "--xy", f"{int(b['x']+b['width']/2)},{int(b['y']+b['height']/2)}"], timeout=10)
        elif bundle == LARK_APP:
            _open_lark_chat(chat_name)
            inp = run_ad(["find", "--app", LARK_APP, "--role", "textfield", "--limit", "5"], timeout=10)
            matches = [m for m in inp["data"]["matches"] if (m.get("bounds") or {}).get("x", 0) > 500]
            if not matches:
                raise RuntimeError("未找到飞书右侧输入框")
            ref = matches[-1]["ref_id"]
            # 飞书输入框 set-value 可能会报状态校验错，但内容会写入；随后回车发送
            run_ad(["set-value", ref, text], timeout=10)
            time.sleep(0.2)
            run_ad(["--headed", "press", "return"], timeout=10)
        return {"ok": True, "app": bundle, "chat": chat_name, "sent": text}
    finally:
        if prev_app and prev_app != bundle:
            activate_bundle(prev_app)


def _clipboard_restore(prev_clip):
    if prev_clip is not None:
        try:
            run_ad(["clipboard-set", prev_clip], timeout=5)
        except Exception:
            pass


def _download_wechat_file(chat_name, filename=None, dest_dir="~/Downloads"):
    _open_wechat_chat(chat_name)
    file_bubbles = []
    deadline_find = time.time() + 2.0
    while time.time() < deadline_find:
        env = run_ad(
            ["find", "--app", WECHAT_APP, "--role", "statictext",
             "--native-id", "chat_bubble_item_view", "--limit", "0"],
            timeout=12,
        )
        for m in env.get("data", {}).get("matches") or []:
            txt = (m.get("name") or "").strip()
            lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
            if len(lines) >= 2 and lines[0] == "文件":
                fname = lines[1]
                if filename and filename not in fname:
                    continue
                file_bubbles.append((fname, m.get("bounds") or {}))
        if file_bubbles:
            break
        time.sleep(0.3)

    if not file_bubbles:
        raise RuntimeError(f"微信会话「{chat_name}」当前可见区域未找到匹配文件" + (f" ({filename})" if filename else ""))

    fname, b = file_bubbles[-1]
    if not b.get("width"):
        raise RuntimeError(f"无法获取文件「{fname}」的界面坐标")

    dest_dir = os.path.abspath(os.path.expanduser(dest_dir))
    os.makedirs(dest_dir, exist_ok=True)
    # 若目标目录已存在同名文件，先暂存到临时目录再搬运，避免另存为弹出覆盖确认框
    staging_dir = dest_dir if not os.path.exists(os.path.join(dest_dir, fname)) else os.path.join(dest_dir, f".im_dl_{int(time.time())}")
    os.makedirs(staging_dir, exist_ok=True)

    activate_bundle(WECHAT_APP, wait_focused=True)
    time.sleep(0.2)
    # 收到文件卡片在左侧 (x+130)，发出文件在右侧 (x+width-180)
    candidate_xs = [int(round(b["x"] + 130)), int(round(b["x"] + b["width"] - 180))]
    cy = int(round(b["y"] + b["height"] / 2))

    save_win = None
    for cx in candidate_xs:
        run_ad(["--headed", "mouse-click", "--button", "right", "--xy", f"{cx},{cy}"], timeout=10)
        time.sleep(0.35)
        for _ in range(10):
            run_ad(["--headed", "press", "down"], timeout=5)
            time.sleep(0.05)
        run_ad(["--headed", "press", "return"], timeout=8)
        deadline = time.time() + 2.0
        while time.time() < deadline:
            wins = run_ad(["list-windows", "--app", WECHAT_APP], timeout=5).get("data") or []
            save_win = next((w for w in wins if w.get("title") == "另存为..."), None)
            if save_win:
                break
            time.sleep(0.15)
        if save_win:
            break
        run_ad(["--headed", "press", "escape"], timeout=5)

    if not save_win:
        if staging_dir != dest_dir:
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise RuntimeError(f"未能打开微信「另存为...」对话框（文件：{fname}）")

    prev_clip = None
    try:
        prev_clip = run_ad(["clipboard-get"], timeout=5).get("data", {}).get("text")
    except Exception:
        pass
    try:
        run_ad(["clipboard-set", staging_dir], timeout=5)
        run_ad(["--headed", "press", "cmd+shift+g"], timeout=8)
        time.sleep(0.45)
        run_ad(["--headed", "press", "cmd+v"], timeout=8)
        time.sleep(0.2)
        run_ad(["--headed", "press", "return"], timeout=8)
        time.sleep(0.45)
        run_ad(["--headed", "press", "return"], timeout=8)
    finally:
        _clipboard_restore(prev_clip)

    saved_path = os.path.join(staging_dir, fname)
    deadline = time.time() + 10.0
    while time.time() < deadline and not os.path.exists(saved_path):
        time.sleep(0.25)
    if not os.path.exists(saved_path):
        raise RuntimeError(f"等待微信保存超时：{saved_path}")

    final_path = os.path.join(dest_dir, fname)
    if staging_dir != dest_dir:
        shutil.move(saved_path, final_path)
        shutil.rmtree(staging_dir, ignore_errors=True)
    return {"ok": True, "app": WECHAT_APP, "chat": chat_name, "filename": fname, "path": final_path}


def _download_lark_file(chat_name, filename=None, dest_dir="~/Downloads"):
    _open_lark_chat(chat_name)
    main_win = _lark_main_window()
    wb = main_win["bounds"]
    win_x = wb.get("x", 0)
    win_y = wb.get("y", 0)
    win_h = wb.get("height", 900)
    win_id = main_win["id"]

    matches = _lark_all_statictext(win_id)
    img_env = run_ad(
        ["find", "--app", LARK_APP, "--window-id", win_id,
         "--role", "image", "--limit", "0", "--timeout-ms", "12000"],
        timeout=20,
    )
    images = img_env.get("data", {}).get("matches") or []

    candidates = []
    for m in matches:
        b = m.get("bounds") or {}
        txt = (m.get("name") or "").strip()
        rel_x = b.get("x", 0) - win_x
        rel_y = b.get("y", 0) - win_y
        if not txt or rel_x < LARK_MSG_X_MIN or not (95 <= rel_y <= win_h - 140):
            continue
        if filename and filename not in txt:
            continue
        # 找该文件名下方/右侧的 20x20 图标（最右侧为下载按钮）
        icons = [
            im.get("bounds") for im in images
            if (im.get("bounds") or {}).get("width") == 20.0
            and (im.get("bounds") or {}).get("height") == 20.0
            and (im.get("bounds") or {}).get("x", 0) > b.get("x", 0)
            and b.get("y", 0) <= (im.get("bounds") or {}).get("y", 0) <= b.get("y", 0) + 45
        ]
        if icons:
            dl_icon = max(icons, key=lambda ib: ib["x"])
            candidates.append((b.get("y", 0), b, txt, dl_icon))

    if not candidates:
        raise RuntimeError(f"飞书会话「{chat_name}」当前可见区域未找到带下载按钮的文件" + (f" ({filename})" if filename else ""))

    _, fn_box, fname, dl_icon = max(candidates, key=lambda t: t[0])
    downloads_dir = os.path.expanduser("~/Downloads")
    before_files = set(os.listdir(downloads_dir)) if os.path.isdir(downloads_dir) else set()
    t_start = time.time()

    activate_bundle(LARK_APP, wait_focused=True)
    time.sleep(0.15)
    # 飞书文件卡片需要先悬停激活图标，再移动到下载按钮点击
    run_ad(["--headed", "mouse-move", "--xy", f"{int(round(fn_box['x'] + 20))},{int(round(fn_box['y'] + 10))}"], timeout=8)
    time.sleep(0.25)
    dl_x, dl_y = int(round(dl_icon["x"] + 10)), int(round(dl_icon["y"] + 10))
    run_ad(["--headed", "mouse-move", "--xy", f"{dl_x},{dl_y}"], timeout=8)
    time.sleep(0.2)
    run_ad(["--headed", "mouse-click", "--xy", f"{dl_x},{dl_y}"], timeout=10)

    stem, ext = os.path.splitext(fname)
    found_path = None
    deadline = time.time() + 10.0
    while time.time() < deadline:
        cur_files = os.listdir(downloads_dir) if os.path.isdir(downloads_dir) else []
        new_files = [
            f for f in cur_files
            if f not in before_files
            and not f.endswith((".crdownload", ".larkcache", ".download", ".tmp"))
        ]
        if new_files:
            # 优先精确命中文件名，否则取最新创建的文件
            exact = [f for f in new_files if f == fname or (stem and f.startswith(stem))]
            pick = exact[0] if exact else new_files[0]
            found_path = os.path.join(downloads_dir, pick)
            break
        # 若原本已存在同名文件（飞书可能会覆盖或生成 (1)）
        cand = os.path.join(downloads_dir, fname)
        if os.path.exists(cand) and os.path.getmtime(cand) >= t_start - 1:
            found_path = cand
            break
        time.sleep(0.25)

    if not found_path:
        raise RuntimeError(f"等待飞书下载超时（文件：{fname}）")

    dest_dir = os.path.abspath(os.path.expanduser(dest_dir))
    os.makedirs(dest_dir, exist_ok=True)
    final_path = os.path.join(dest_dir, os.path.basename(found_path))
    if os.path.abspath(found_path) != final_path:
        shutil.move(found_path, final_path)
    return {"ok": True, "app": LARK_APP, "chat": chat_name, "filename": fname, "path": final_path}


def download_chat_file(app, chat_name, filename=None, dest_dir="~/Downloads", restore_focus=True):
    """下载指定会话中的文件到本地目录。"""
    bundle = normalize_app(app)
    prev_app = get_frontmost_bundle() if restore_focus else None
    try:
        if bundle == WECHAT_APP:
            return _download_wechat_file(chat_name, filename=filename, dest_dir=dest_dir)
        if bundle == LARK_APP:
            return _download_lark_file(chat_name, filename=filename, dest_dir=dest_dir)
        raise ValueError(f"不支持的应用: {app}")
    finally:
        if prev_app and prev_app != bundle:
            activate_bundle(prev_app)


def main():
    parser = argparse.ArgumentParser(description="微信 / 飞书桌面端读写发统一工具")
    parser.add_argument("app", help="wechat|lark|微信|飞书")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("sessions", help="只读列出当前会话列表")

    p_read = sub.add_parser("read", help="点进会话读取最近消息全文")
    p_read.add_argument("--chat", required=True, help="会话名称")
    p_read.add_argument("--limit", type=int, default=15, help="最多返回条数")
    p_read.add_argument("--no-restore", action="store_true", help="读完不恢复原前台应用")

    p_send = sub.add_parser("send", help="向指定会话发送消息")
    p_send.add_argument("--chat", required=True, help="会话名称")
    p_send.add_argument("--text", required=True, help="发送内容")
    p_send.add_argument("--no-restore", action="store_true", help="发完不恢复原前台应用")

    p_dl = sub.add_parser("download", help="下载指定会话中的文件到本地目录")
    p_dl.add_argument("--chat", required=True, help="会话名称")
    p_dl.add_argument("--file", default=None, help="文件名关键字（省略则下载当前可见最新文件）")
    p_dl.add_argument("--dest", default="~/Downloads", help="保存目录（默认 ~/Downloads）")
    p_dl.add_argument("--no-restore", action="store_true", help="下载完不恢复原前台应用")

    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    if args.cmd == "sessions":
        data = read_app_sessions(args.app)
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            for name, s in data.items():
                flags = []
                if s.get("unread"):
                    flags.append(f"未读={s['unread']}")
                if s.get("muted"):
                    flags.append("免打扰")
                flag_s = f" [{','.join(flags)}]" if flags else ""
                print(f"{name}{flag_s} ({s.get('time','')}): {s.get('preview','')[:80]}")
    elif args.cmd == "read":
        res = read_chat_messages(args.app, args.chat, limit=args.limit, restore_focus=not args.no_restore)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"=== {args.chat} (最近 {len(res['messages'])} 条) ===")
            for m in res["messages"]:
                prefix = "  " if m["kind"] == "msg" else "-- "
                print(f"{prefix}{m['text']}")
    elif args.cmd == "send":
        res = send_chat_message(args.app, args.chat, args.text, restore_focus=not args.no_restore)
        print(json.dumps(res, ensure_ascii=False))
    elif args.cmd == "download":
        res = download_chat_file(
            args.app, args.chat, filename=args.file, dest_dir=args.dest, restore_focus=not args.no_restore
        )
        print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
