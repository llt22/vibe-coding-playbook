"""微信桌面端操作（agent-desktop）。

读界面结构走 agent-desktop 的辅助功能树；点击、滚动走 agent-desktop 的 --headed 物理输入
（微信是 Qt 应用，按钮和会话行不接受语义点击）。所以每次操作都会把微信切到前台并移动鼠标，
结束后切回原来的前台应用。

agent-desktop 看不到的两样东西由 wx_see（Swift）补：搜索浮层里的结果项、群聊发言人名字（截图 OCR）。
"""
import contextlib
import fcntl
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import time

AD = shutil.which("agent-desktop") or "agent-desktop"
APP = "com.tencent.xinWeChat"
FILES_ROOT = os.path.expanduser("~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files")
HERE = os.path.dirname(os.path.abspath(__file__))
SEE_SRC = os.path.join(HERE, "wx_see.swift")
SEE_BIN = os.path.expanduser("~/.cache/im-desktop/wx_see")

COUNT_RE = re.compile(r"^\[(\d+)条\]\s*(.*)$")
TIME_RE = re.compile(r"^(\d{1,2}:\d{2}|\d{2}/\d{2}|昨天( \d{1,2}:\d{2})?|星期.|\d{4}/\d{1,2}/\d{1,2})$")
WHEEL_PX = 18  # mouse-wheel 每一格大约滚 18 个点


# ---------------------------------------------------------------- 底层调用

def ad(*args, headed=False, check=True):
    cmd = [AD, *(["--headed"] if headed else []), *map(str, args)]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    try:
        env = json.loads(res.stdout or res.stderr)
    except ValueError:
        raise RuntimeError(f"agent-desktop {args[0]} 输出无法解析: {(res.stdout + res.stderr)[:300]}")
    if not env.get("ok"):
        if not check:
            return None
        err = env.get("error") or {}
        raise RuntimeError(f"agent-desktop {args[0]} 失败: {err.get('code')} {err.get('message')}")
    return env.get("data")


def see(*args, stdin=None):
    if not os.path.exists(SEE_BIN) or os.path.getmtime(SEE_BIN) < os.path.getmtime(SEE_SRC):
        os.makedirs(os.path.dirname(SEE_BIN), exist_ok=True)
        res = subprocess.run(["swiftc", "-O", SEE_SRC, "-o", SEE_BIN], capture_output=True, text=True, timeout=300)
        if res.returncode:
            raise RuntimeError(f"编译 wx_see 失败（需要 Xcode 命令行工具）: {res.stderr[:300]}")
    res = subprocess.run([SEE_BIN, *map(str, args)], input=stdin, capture_output=True, text=True, timeout=60)
    if res.returncode:
        raise RuntimeError(f"wx_see 失败: {res.stderr[:300]}")
    return json.loads(res.stdout)


def walk(node):
    yield node
    for c in node.get("children") or []:
        yield from walk(c)


def nid(node):
    return (node.get("native_id") or {}).get("value") or ""


def center(b):
    return round(b["x"] + b["width"] / 2), round(b["y"] + b["height"] / 2)


def wheel_point(b, fx=0.7):
    """滚轮位置。鼠标指针会留在画面上，要避开头像（两侧）和群聊发言人名字（左半边），否则截图识别出错。
    聊天区用 70% 宽度处；聊天记录窗口头像不用识别，放右侧（fx=None）。"""
    x = b["x"] + b["width"] - 40 if fx is None else b["x"] + b["width"] * fx
    return round(x), round(b["y"] + b["height"] / 2)


def osa(script):
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10).stdout.strip()


# ---------------------------------------------------------------- 窗口

def windows():
    return ad("list-windows", "--app", APP)


def main_window():
    wins = [w for w in windows() if w["title"] == "微信"]
    if not wins:
        raise RuntimeError("没找到微信主窗口（微信没开或没登录）")
    return max(wins, key=lambda w: w["bounds"]["width"] * w["bounds"]["height"])


def find_window(title):
    """按标题找微信的子窗口（聊天记录、图片和视频等）；标题可以只写一部分。"""
    for w in windows():
        if title in w["title"] and w["title"] != "微信":
            return w
    return None


def tree(win_id, root=None):
    args = ["snapshot", "--app", APP, "--window-id", win_id, "--include-bounds", "--max-depth", "30"]
    if root:
        args += ["--root", root]
    return ad(*args)["tree"]


def click(x, y, win_id=None):
    if win_id:
        ad("focus-window", "--window-id", win_id)
    ad("mouse-click", "--xy", f"{x},{y}", headed=True)


def wheel(x, y, lines):
    """lines > 0 向上（看更早的），< 0 向下。"""
    ad("mouse-wheel", "--x", x, "--y", y, "--dy", lines, headed=True)


def close_window(win_id):
    for n in walk(ad("snapshot", "--app", APP, "--window-id", win_id, "-i")["tree"]):
        if n.get("name") == "Close" and n.get("ref_id"):
            ad("click", n["ref_id"])
            return


@contextlib.contextmanager
def session(keep_front=False):
    """独占微信（文件锁），把微信切到前台；结束后切回原来的前台应用。
    keep_front=True 时不切回（点开图片、聊天记录后接着要看的场景）。"""
    path = os.path.expanduser("~/.cache/im-desktop/wechat.lock")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as lock:
        deadline = time.monotonic() + 120
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise RuntimeError("等微信操作锁超过 120 秒，另一个操作还没结束") from None
                time.sleep(0.2)
        front = osa('tell application "System Events" to get bundle identifier of first application process whose frontmost is true')
        win = main_window()
        if win.get("minimized"):
            ad("restore", "--app", APP)
            time.sleep(0.6)
            win = main_window()
        ad("focus-window", "--window-id", win["id"])
        try:
            yield win
        finally:
            if front and front != APP and not keep_front:
                osa(f'tell application id "{front}" to activate')


# ---------------------------------------------------------------- 会话列表

def _main_parts(win_id):
    t = tree(win_id)
    parts = {"rows": [], "list": None, "title": "", "title_full": "", "chat": None, "input": None, "search": None}
    for n in walk(t):
        i = nid(n)
        if i == "session_list":
            parts["list"] = n
            parts["rows"] = [c for c in n.get("children") or [] if nid(c).startswith("session_item_")]
        elif i == "current_chat_name_label":
            parts["title"] = n.get("name") or ""
        elif i == "big_title_line_h_view":
            parts["title_full"] = n.get("name") or ""
        elif i == "chat_message_list":
            parts["chat"] = n
        elif i == "chat_input_field":
            parts["input"] = n
        elif n.get("role") == "textfield" and n.get("name") == "搜索":
            parts["search"] = n
    return parts


def parse_session(raw, item_id):
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    name = item_id[len("session_item_"):]
    body = lines[1:] if lines and lines[0] == name else lines
    s = {"name": name, "unread": 0, "time": "", "muted": "消息免打扰" in body, "pinned": "已置顶" in body, "preview": ""}
    preview = []
    for ln in body:
        if ln in ("消息免打扰", "已置顶"):
            continue
        m = COUNT_RE.match(ln)
        if m:
            s["unread"] = int(m.group(1))
            ln = m.group(2).strip()
        elif TIME_RE.match(ln):
            s["time"] = ln
            continue
        if ln:
            preview.append(ln)
    s["preview"] = " ".join(preview)
    return s


def sessions(win, pages=1):
    """读会话列表。pages>1 时向下翻页继续读，读完滚回顶部。"""
    out, seen = [], set()
    p = _main_parts(win["id"])
    lb = p["list"]["bounds"]
    lx, ly = center(lb)
    for page in range(pages):
        for r in p["rows"]:
            s = parse_session(r.get("name") or "", nid(r))
            if s["name"] not in seen:
                seen.add(s["name"])
                out.append(s)
        if page == pages - 1:
            break
        before = [nid(r) for r in p["rows"]]
        wheel(lx, ly, -int(lb["height"] * 0.8 / WHEEL_PX))
        time.sleep(0.4)
        p = _main_parts(win["id"])
        if [nid(r) for r in p["rows"]] == before:
            break
    if pages > 1:
        wheel(lx, ly, 500)
    return out


def _paste_search(text):
    """往已聚焦的搜索框粘贴文字。agent-desktop 的 set-value/type/press 都不会触发微信搜索，
    只有系统级按键（System Events）的粘贴能触发；剪贴板用完恢复原文本。"""
    old = subprocess.run(["pbpaste"], capture_output=True).stdout
    try:
        osa('tell application "System Events" to keystroke "a" using command down')
        subprocess.run(["pbcopy"], input=text.encode())
        osa('tell application "System Events" to keystroke "v" using command down')
        time.sleep(1.2)
    finally:
        subprocess.run(["pbcopy"], input=old)


def open_chat(win, name):
    """打开会话：列表可见就直接点；否则用搜索框搜，点「联系人/群聊/功能」里名字完全一致的结果。"""
    p = _main_parts(win["id"])
    if p["title"] == name:
        return
    lb = p["list"]["bounds"]
    for r in p["rows"]:
        b = r["bounds"]
        if nid(r) == f"session_item_{name}" and b["y"] >= lb["y"] and b["y"] + b["height"] <= lb["y"] + lb["height"]:
            click(*center(b))
            break
    else:
        click(*center(p["search"]["bounds"]))
        _paste_search(name)
        items = see("search", win["pid"])
        hits = [it for it in items if it["id"].startswith("search_item_") and it["id"].endswith("_" + name)]
        if not hits:
            osa('tell application "System Events" to key code 53')  # Esc 关掉搜索浮层
            found = [it["text"].split("\n")[0] for it in items if it["id"].startswith("search_item_")]
            raise RuntimeError(f"搜索「{name}」没有名字完全一致的联系人/群聊。搜到: {found[:8]}")
        click(round(hits[0]["x"] + hits[0]["w"] / 2), round(hits[0]["y"] + hits[0]["h"] / 2))
    for _ in range(10):
        time.sleep(0.3)
        if _main_parts(win["id"])["title"] == name:
            return
    raise RuntimeError(f"点了会话「{name}」，但当前打开的是「{_main_parts(win['id'])['title']}」")


# ---------------------------------------------------------------- 消息区

def _page(win_id, list_id="chat_message_list", group=False, chat_name=""):
    """读当前可见的一屏消息：AX 给文字和位置，整屏截图给左右（谁发的）和群聊发言人名字。"""
    p = _main_parts(win_id) if list_id == "chat_message_list" else None
    lst = p["chat"] if p else None
    if not lst:
        raise RuntimeError("当前会话没有消息列表（公众号/服务号或没打开会话）")
    lb = lst["bounds"]
    items = []
    for c in lst.get("children") or []:
        b, text = c.get("bounds") or {}, (c.get("name") or "").strip()
        if not text or nid(c) == "virtual_cell" or not b.get("height"):
            continue
        if b["y"] < lb["y"] - 2 or b["y"] >= lb["y"] + lb["height"]:
            continue  # 顶部被裁掉（头像看不到）或在可视区下面的，留给下一屏
        kind = "msg" if nid(c) == "chat_bubble_item_view" else "meta"
        items.append({"kind": kind, "text": text, "y": b["y"], "h": b["height"]})
    msgs = [it for it in items if it["kind"] == "msg"]
    if msgs:
        shot = tempfile.mktemp(suffix=".png", prefix="wx_")
        try:
            scale = ad("screenshot", "--screen", 0, shot)["scale_factor"]
            x0, w = lb["x"], lb["width"]
            req = []
            for m in msgs:
                y = m["y"] + 6
                r = {"avatar_l": [x0 + 20, y, 36, 28], "avatar_r": [x0 + w - 58, y, 36, 28]}
                if group:
                    r["name"] = [x0 + 66, m["y"] + 4, w * 0.5, 22]
                req.append(r)
            res = see("bubbles", shot, scale, stdin=json.dumps(req))
        finally:
            with contextlib.suppress(OSError):
                os.remove(shot)
        for m, r in zip(msgs, res):
            if r["right"] > 0.3 and r["right"] > r["left"]:
                m["sender"] = "我"
            elif r["left"] > 0.3:
                m["sender"] = (r.get("name") or "?") if group else chat_name
            else:
                m["sender"] = "?"
    return items, lb


def _sig(items):
    return [(it["kind"], it["text"]) for it in items]


def _merge(older, newer):
    """older 的尾部和 newer 的头部重叠，返回 older 里不重叠的部分；找不到重叠返回 None。"""
    a, b = _sig(older), _sig(newer)
    for n in range(min(len(a), len(b)), 0, -1):
        if a[-n:] == b[:n]:
            return older[:-n]
    return None


def scroll_to_bottom(win_id, lb):
    x, y = wheel_point(lb)
    last = None
    for _ in range(30):
        wheel(x, y, -200)
        time.sleep(0.25)
        lst = _main_parts(win_id)["chat"]
        cur = [(c.get("name"), (c.get("bounds") or {}).get("y")) for c in lst.get("children") or [] if nid(c) != "virtual_cell"]
        if cur == last:
            return
        last = cur


def read_messages(win, name, limit=20):
    """从最新一条往上读，返回的列表第 0 条就是最新的。时间分隔行不计数。"""
    open_chat(win, name)
    p = _main_parts(win["id"])
    group = bool(re.search(r"\(\d+\)$", p["title_full"]))
    scroll_to_bottom(win["id"], p["chat"]["bounds"])
    page, lb = _page(win["id"], group=group, chat_name=name)
    x, y = wheel_point(lb)
    step = max(3, int(lb["height"] * 0.6 / WHEEL_PX))
    collected = list(page)  # 时间正序，最后一条最新
    count = sum(it["kind"] == "msg" for it in collected)
    stuck = 0
    while count < limit and stuck < 3:
        wheel(x, y, step)
        time.sleep(0.45)
        older, _ = _page(win["id"], group=group, chat_name=name)
        if _sig(older) == _sig(page):
            stuck += 1  # 到顶了，或者还在加载更早的消息
            continue
        stuck = 0
        added = _merge(older, page)
        if added is None:
            raise RuntimeError("翻页前后两屏没有重叠，无法保证消息连续；换个更小的翻页步长再试")
        collected = added + collected
        count += sum(it["kind"] == "msg" for it in added)
        page = older
    out, n = [], 0
    for it in reversed(collected):
        if it["kind"] == "msg":
            if n >= limit:
                break
            n += 1
        out.append({k: it[k] for k in ("kind", "sender", "text") if k in it})
    return {"chat": name, "group": group, "order": "最新在前", "messages": out, "reached_top": stuck >= 3}


def _visible_bubbles(win_id):
    lst = _main_parts(win_id)["chat"]
    lb = lst["bounds"]
    return [c for c in lst.get("children") or [] if nid(c) == "chat_bubble_item_view" and (c.get("bounds") or {}).get("height")
            and lb["y"] - 2 <= c["bounds"]["y"] < lb["y"] + lb["height"]], lb


def _find_bubble(win, match, nth=1, max_pages=40):
    """从最新往上找第 nth 条满足 match 的消息（match 是字符串时按包含判断，也可以传函数），
    找到时它正好在可视区里，返回 (bubble, list_bounds)。"""
    test = match if callable(match) else (lambda t: match in t)
    lb = _main_parts(win["id"])["chat"]["bounds"]
    scroll_to_bottom(win["id"], lb)
    x, y = wheel_point(lb)
    page, lb = _visible_bubbles(win["id"])
    new, hits = page, 0
    for _ in range(max_pages):
        for c in reversed(new):
            if test(c.get("name") or ""):
                hits += 1
                if hits == nth:
                    return c, lb
        wheel(x, y, max(3, int(lb["height"] * 0.6 / WHEEL_PX)))
        time.sleep(0.45)
        older, lb = _visible_bubbles(win["id"])
        a, b = [c.get("name") for c in older], [c.get("name") for c in page]
        if a == b:
            break  # 到顶
        n = next((n for n in range(min(len(a), len(b)), 0, -1) if a[-n:] == b[:n]), 0)
        if not n:
            raise RuntimeError("翻页前后两屏没有重叠，无法保证没漏消息")
        new, page = older[:-n], older
    raise RuntimeError(f"没找到第 {nth} 条匹配「{match if isinstance(match, str) else '条件'}」的消息")


def open_bubble(win, name, match, nth=1):
    """点开会话里的消息（图片、聊天记录、文件、链接）。返回点开后新出现的窗口。"""
    open_chat(win, name)
    before = {w["id"] for w in windows()}
    bub, lb = _find_bubble(win, match, nth)
    b = bub["bounds"]
    # 消息内容在头像旁边：先判断左右，再点内容区。只点在可视区内的部分。
    top = max(b["y"], lb["y"] + 2)
    bottom = min(b["y"] + b["height"], lb["y"] + lb["height"] - 2)
    shot = tempfile.mktemp(suffix=".png", prefix="wx_")
    try:
        scale = ad("screenshot", "--screen", 0, shot)["scale_factor"]
        r = see("bubbles", shot, scale, stdin=json.dumps([{
            "avatar_l": [lb["x"] + 20, b["y"] + 6, 36, 28], "avatar_r": [lb["x"] + lb["width"] - 58, b["y"] + 6, 36, 28]}]))[0]
    finally:
        with contextlib.suppress(OSError):
            os.remove(shot)
    mine = r["right"] > r["left"]
    cx = lb["x"] + lb["width"] - 110 if mine else lb["x"] + 110
    cy = round(min(max(top + 40, (top + bottom) / 2), bottom - 5))
    click(cx, cy)
    time.sleep(1.5)
    new = [w for w in windows() if w["id"] not in before]
    return {"clicked": bub.get("name"), "new_windows": [{"id": w["id"], "title": w["title"]} for w in new]}


# ---------------------------------------------------------------- 聊天记录窗口

def read_record(title="聊天记录"):
    """读已打开的转发聊天记录窗口，从上到下全部读出。每条带发言人（截图 OCR）。"""
    w = find_window(title)
    if not w:
        raise RuntimeError(f"没有打开标题含「{title}」的窗口，先用 open --match 聊天记录 点开")
    ad("focus-window", "--window-id", w["id"])

    def page():
        t = tree(w["id"])
        lst = next(n for n in walk(t) if n.get("role") == "list")
        lb = lst["bounds"]
        vis = []
        for c in lst.get("children") or []:
            b = c.get("bounds") or {}
            if nid(c) != "chat_bubble_item_view" or not b.get("height"):
                continue
            if b["y"] < lb["y"] - 2 or b["y"] >= lb["y"] + lb["height"]:
                continue
            vis.append({"text": c["name"].strip(), "y": b["y"]})
        if vis:
            shot = tempfile.mktemp(suffix=".png", prefix="wx_")
            try:
                scale = ad("screenshot", "--screen", 0, shot)["scale_factor"]
                req = [{"avatar_l": [0, 0, 0, 0], "avatar_r": [0, 0, 0, 0],
                        "name": [lb["x"] + 40, v["y"] + 10, lb["width"] * 0.55, 24]} for v in vis]
                for v, r in zip(vis, see("bubbles", shot, scale, stdin=json.dumps(req))):
                    v["sender"] = r.get("name") or "?"
            finally:
                with contextlib.suppress(OSError):
                    os.remove(shot)
        return vis, lb

    # 先滚到顶，再一屏屏往下读
    vis, lb = page()
    x, y = wheel_point(lb, None)
    for _ in range(30):
        wheel(x, y, 200)
        time.sleep(0.25)
        nv, _ = page()
        if [v["text"] for v in nv] == [v["text"] for v in vis]:
            break
        vis = nv
    out = list(vis)
    step = max(3, int(lb["height"] * 0.6 / WHEEL_PX))
    for _ in range(100):
        wheel(x, y, -step)
        time.sleep(0.45)
        nv, _ = page()
        a, b = [v["text"] for v in vis], [v["text"] for v in nv]
        if a == b:
            break
        n = next((n for n in range(min(len(a), len(b)), 0, -1) if a[-n:] == b[:n]), 0)
        if not n:
            raise RuntimeError("聊天记录翻页前后没有重叠，无法保证连续")
        out += nv[n:]
        vis = nv
    title_text = w["title"]
    items = []
    for i, v in enumerate(out, 1):
        items.append({"index": i, "sender": v.get("sender", "?"), "text": v["text"]})
    return {"window": title_text, "order": "从早到晚", "items": items}


def open_record_item(index, title="聊天记录"):
    """点开聊天记录窗口里第 index 条（read_record 输出的序号，通常是图片）。"""
    w = find_window(title)
    if not w:
        raise RuntimeError(f"没有打开标题含「{title}」的窗口")
    ad("focus-window", "--window-id", w["id"])
    t = tree(w["id"])
    lst = next(n for n in walk(t) if n.get("role") == "list")
    lb = lst["bounds"]
    x, y = wheel_point(lb, None)
    wheel(x, y, 1000)  # 回到顶部（单次最多 1000 格），按序号往下找
    time.sleep(0.4)
    seen = []
    for _ in range(100):
        lst = next(n for n in walk(tree(w["id"])) if n.get("role") == "list")
        bubs = [c for c in lst.get("children") or [] if nid(c) == "chat_bubble_item_view" and (c.get("bounds") or {}).get("height")]
        vis = [c for c in bubs if lb["y"] - 2 <= c["bounds"]["y"] < lb["y"] + lb["height"]]
        texts = [c["name"].strip() for c in vis]
        n = next((n for n in range(min(len(seen), len(texts)), 0, -1) if seen[-n:] == texts[:n]), 0) if seen else 0
        start = len(seen) - n
        for k, c in enumerate(vis):
            if start + k + 1 == index:
                b = c["bounds"]
                top, bottom = max(b["y"], lb["y"]), min(b["y"] + b["height"], lb["y"] + lb["height"])
                if bottom - top < 40:
                    break  # 露出太少，再滚一点
                before = {ww["id"] for ww in windows()}
                click(round(lb["x"] + 120), round(top + min(60, (bottom - top) / 2)), w["id"])
                time.sleep(1.5)
                new = [ww for ww in windows() if ww["id"] not in before]
                return {"clicked": c["name"].strip(), "new_windows": [{"id": ww["id"], "title": ww["title"]} for ww in new]}
        seen = seen[:start] + texts
        wheel(x, y, -max(3, int(lb["height"] * 0.5 / WHEEL_PX)))
        time.sleep(0.45)
    raise RuntimeError(f"聊天记录里没找到第 {index} 条")


# ---------------------------------------------------------------- 图片查看器

def image_viewer():
    w = find_window("图片和视频")
    if not w:
        raise RuntimeError("图片查看器没打开，先点开一张图片")
    return w


def image_shot(out):
    """把图片查看器当前显示的图截成 PNG（去掉工具栏），给 agent 直接看。"""
    w = image_viewer()
    ad("focus-window", "--window-id", w["id"])
    time.sleep(0.3)
    b = w["bounds"]
    out = os.path.abspath(os.path.expanduser(out))
    subprocess.run(["screencapture", "-x", "-R", f"{b['x']},{b['y'] + 50},{b['width']},{b['height'] - 50}", out], check=True)
    return {"path": out}


def image_zoom(times=1):
    """放大（times>0）或缩小（times<0）图片查看器。"""
    w = image_viewer()
    name = "放大" if times > 0 else "缩小"
    btn = next(n for n in walk(tree(w["id"])) if n.get("role") == "button" and n.get("name") == name)
    for _ in range(abs(times)):
        click(*center(btn["bounds"]), w["id"])
        time.sleep(0.2)
    return {"zoom": times}


def image_save(dest="~/Downloads"):
    """点查看器的「保存」，在系统另存为面板里直接保存（默认存到「下载」），再移到 dest。"""
    w = image_viewer()
    btn = next(n for n in walk(tree(w["id"])) if n.get("role") == "button" and n.get("name") == "保存")
    click(*center(btn["bounds"]), w["id"])
    for _ in range(20):
        time.sleep(0.3)
        name_f = ad("find", "--app", APP, "--surface", "sheet", "--native-id", "saveAsNameTextField", "--first", check=False)
        if name_f and name_f.get("match"):
            break
    else:
        raise RuntimeError("点了「保存」，但另存为面板没出现")
    fname = name_f["match"]["value"]
    where = (ad("find", "--app", APP, "--surface", "sheet", "--native-id", "where popup", "--first")["match"] or {}).get("value")
    ok = ad("find", "--app", APP, "--surface", "sheet", "--native-id", "OKButton", "--first")["match"]["ref_id"]
    ad("click", ok)
    folder = {"下载": "~/Downloads", "桌面": "~/Desktop", "文稿": "~/Documents", "图片": "~/Pictures"}.get(where)
    if not folder:
        raise RuntimeError(f"另存为面板的位置是「{where}」，不认识；文件名 {fname}，请到那里去找")
    src = os.path.join(os.path.expanduser(folder), fname)
    for _ in range(20):
        time.sleep(0.3)
        if os.path.exists(src):
            break
    else:
        raise RuntimeError(f"保存后没在 {src} 找到文件")
    dest = os.path.abspath(os.path.expanduser(dest))
    os.makedirs(dest, exist_ok=True)
    final = os.path.join(dest, fname)
    if os.path.abspath(src) != final:
        shutil.move(src, final)
    return {"path": final}


# ---------------------------------------------------------------- 文件、发送

def _size_bytes(text):
    m = re.match(r"^([\d.]+)\s*([KMG]?)B?$", text.strip(), re.I)
    if not m:
        return None
    return float(m.group(1)) * {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}[m.group(2).upper()]


def _local_copies(fname):
    """微信按月份存收到的文件：xwechat_files/<账号>/msg/file/YYYY-MM/。同名文件会被存成「名字(1).扩展名」。"""
    stem, ext = os.path.splitext(fname)
    pat = re.compile(re.escape(stem) + r"(\(\d+\))?" + re.escape(ext) + "$")
    root = os.path.join(FILES_ROOT, "*", "msg", "file", "*")
    return [p for p in glob.glob(os.path.join(root, glob.escape(stem) + "*" + glob.escape(ext)))
            if pat.match(os.path.basename(p))]


def _size_ok(path, size_text):
    """气泡上显示的大小（如 10.2K）和本地文件大小是否一致，误差 6% 或 1KB 以内。"""
    want = _size_bytes(size_text or "")
    return not want or abs(os.path.getsize(path) - want) <= max(want * 0.06, 1024)


def download(win, name, filename=None, dest="~/Downloads"):
    """找到会话里的文件消息（从最新往上找），从微信本地文件目录复制出来；没下载到本机就先点一下让微信下载。"""
    open_chat(win, name)

    def is_file(t):
        ls = [ln.strip() for ln in t.splitlines() if ln.strip()]
        return len(ls) >= 2 and ls[0] == "文件" and (not filename or filename in ls[1])

    bub, _ = _find_bubble(win, is_file, 1)
    lines = [ln.strip() for ln in bub["name"].splitlines() if ln.strip()]
    fname, size_text = lines[1], (lines[2] if len(lines) > 2 else "")
    if not os.access(FILES_ROOT, os.R_OK):
        raise RuntimeError("读不到微信文件目录：给当前终端开「完全磁盘访问权限」")
    before = set(_local_copies(fname))
    cands = [p for p in before if _size_ok(p, size_text)]
    if not cands:
        # 本机没有（大文件微信不自动下载）：点一下文件消息，微信开始下载，下完可能用默认应用打开
        open_bubble(win, name, lambda t: t == bub["name"], 1)
        for _ in range(120):
            time.sleep(1)
            cands = [p for p in _local_copies(fname) if p not in before]
            if cands:
                time.sleep(1)  # 等写完
                break
        else:
            raise RuntimeError(f"点了文件「{fname}」，2 分钟内没下载到本机")
    src = max(cands, key=os.path.getmtime)
    dest = os.path.abspath(os.path.expanduser(dest))
    os.makedirs(dest, exist_ok=True)
    final = os.path.join(dest, fname)
    shutil.copy2(src, final)
    return {"chat": name, "filename": fname, "size": size_text, "path": final}


def send(win, name, text):
    open_chat(win, name)
    p = _main_parts(win["id"])
    if not p["input"]:
        raise RuntimeError("当前会话没有输入框（公众号/服务号）")
    click(*center(p["input"]["bounds"]))
    ad("set-value", p["input"]["ref_id"], text)
    btn = next(n for n in walk(tree(win["id"])) if n.get("role") == "button" and n.get("name") == "发送")
    click(*center(btn["bounds"]))
    for _ in range(10):
        time.sleep(0.3)
        cur = next((n for n in walk(tree(win["id"])) if nid(n) == "chat_input_field"), {})
        if not (cur.get("value") or ""):
            return {"chat": name, "sent": text}
    raise RuntimeError("点了发送，输入框还有内容，可能没发出去；先 read 确认，不要直接重发")
