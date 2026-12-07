#!/usr/bin/env python3
"""微信 / 飞书统一读写与发送 CLI。

支持能力：
  sessions  只读获取会话列表（不点开、不消红点）
  read      读取指定会话最近 N 条消息
  send      向指定会话发送消息（仅限明确授权对象）
  download  下载指定会话里的文件

微信：用 agent-desktop 操作桌面端（会切到微信前台、移动鼠标，结束后切回原应用）；
      另有 open / record / record-open / image 子命令，点开图片、转发的聊天记录并查看保存。
飞书：全部走 lark-cli 官方接口（用户身份），不碰桌面端。
"""
import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import tempfile

LARK_APP = "com.electron.lark"
WECHAT_APP = "com.tencent.xinWeChat"


def normalize_app(app):
    a = (app or "").lower().strip()
    if a in ("wechat", "wx", "微信", WECHAT_APP.lower()):
        return WECHAT_APP
    if a in ("lark", "feishu", "飞书", LARK_APP.lower(), "com.electron.lark.iron"):
        return LARK_APP
    raise ValueError(f"不支持的应用: {app}")


# ---------------------------------------------------------------- 飞书（lark-cli）

LARK_CLI = shutil.which("lark-cli") or "lark-cli"
LARK_FILE_RE = re.compile(r'<file key="([^"]+)" name="([^"]*)"\s*/?>')


def run_lark(*args, timeout=30):
    """以用户身份调用 lark-cli，返回 data；接口报错直接抛出。"""
    res = subprocess.run([LARK_CLI, *args, "--as", "user"], capture_output=True, text=True, timeout=timeout)
    try:  # 成功时结果在 stdout，失败时错误 JSON 在 stderr
        env = json.loads(res.stdout if res.stdout.strip() else res.stderr)
    except ValueError:
        raise RuntimeError(f"lark-cli {' '.join(args[:2])} 失败: {(res.stdout + res.stderr).strip()[:300]}")
    if not env.get("ok"):
        err = env.get("error") or {}
        raise RuntimeError(f"lark-cli {' '.join(args[:2])} 失败: {err.get('message') or env}"
                           + (f"\n处理方法: {err['hint']}" if err.get("hint") else ""))
    return env.get("data") or {}


def _lark_chats(page_size=20, page_token=None):
    args = ["im", "+chat-list", "--types", "p2p,group", "--sort", "active_time", "--page-size", str(page_size)]
    if page_token:
        args += ["--page-token", page_token]
    return run_lark(*args)


def _lark_resolve_chat(chat_name, max_pages=10):
    """会话名 → chat_id：按最近活跃顺序翻会话列表精确匹配名称，找不到再用群搜索。重名直接报错。"""
    token = None
    for _ in range(max_pages):
        data = _lark_chats(page_size=100, page_token=token)
        hits = [c for c in data.get("chats") or [] if c.get("name") == chat_name]
        if len(hits) > 1:
            raise RuntimeError(f"飞书有多个名为「{chat_name}」的会话：{[c['chat_id'] for c in hits]}")
        if hits:
            return hits[0]["chat_id"]
        token = data.get("page_token")
        if not data.get("has_more") or not token:
            break
    hits = [c for c in run_lark("im", "+chat-search", "--query", chat_name).get("chats") or []
            if c.get("name") == chat_name]
    if len(hits) == 1:
        return hits[0]["chat_id"]
    if hits:
        raise RuntimeError(f"飞书有多个名为「{chat_name}」的群：{[c['chat_id'] for c in hits]}")
    raise RuntimeError(f"飞书未找到会话「{chat_name}」（名称需与会话列表完全一致）")


def _lark_messages(chat_id, limit):
    """最近 limit 条消息，按时间正序。"""
    data = run_lark("im", "+chat-messages-list", "--chat-id", chat_id, "--order", "desc",
                    "--page-size", str(max(1, min(limit, 50))), "--no-reactions")
    return list(reversed(data.get("messages") or []))


def _lark_msg_out(m):
    return {"kind": "msg", "sender": (m.get("sender") or {}).get("name") or "", "time": m.get("create_time") or "",
            "type": m.get("msg_type") or "", "text": "[已撤回]" if m.get("deleted") else (m.get("content") or "")}


def read_lark_sessions(limit=20):
    """最近活跃的 limit 个飞书会话，返回 {会话名: {chat_id, type, time, preview}}。接口不提供未读数。"""
    chats = _lark_chats(page_size=limit).get("chats") or []

    def last(c):
        try:
            msgs = _lark_messages(c["chat_id"], 1)
        except RuntimeError:  # 个别会话（如无权限的外部群）取不到消息时只留空预览，不影响整张列表
            return None
        return msgs[-1] if msgs else None

    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        lasts = list(ex.map(last, chats))
    sessions = {}
    for c, m in zip(chats, lasts):
        o = _lark_msg_out(m) if m else {}
        preview = o.get("text", "").replace("\n", " ")
        if o and c.get("chat_mode") == "group" and o["sender"]:
            preview = f"{o['sender']}: {preview}"
        sessions[c.get("name") or c["chat_id"]] = {
            "chat_id": c["chat_id"], "type": c.get("chat_mode"), "time": o.get("time", ""), "preview": preview}
    return sessions


def _download_lark_file(chat_name, filename=None, dest_dir="~/Downloads"):
    chat_id = _lark_resolve_chat(chat_name)
    for m in reversed(_lark_messages(chat_id, 50)):
        mm = LARK_FILE_RE.search(m.get("content") or "") if m.get("msg_type") == "file" else None
        if mm and (not filename or filename in mm.group(2)):
            file_key, fname = mm.group(1), mm.group(2)
            break
    else:
        raise RuntimeError(f"飞书会话「{chat_name}」最近 50 条消息里没有匹配的文件" + (f" ({filename})" if filename else ""))
    # lark-cli 只允许写到当前目录、/tmp 或 ~/files 下，先落到 /tmp 再移到目标目录
    tmp = tempfile.mkdtemp(prefix="im_dl_", dir="/tmp")
    try:
        run_lark("im", "+messages-resources-download", "--message-id", m["message_id"], "--file-key", file_key,
                 "--type", "file", "--output", os.path.join(tmp, fname), timeout=300)
        dest_dir = os.path.abspath(os.path.expanduser(dest_dir))
        os.makedirs(dest_dir, exist_ok=True)
        final_path = os.path.join(dest_dir, fname)
        shutil.move(os.path.join(tmp, fname), final_path)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"ok": True, "app": LARK_APP, "chat": chat_name, "filename": fname, "path": final_path}


# ---------------------------------------------------------------- 微信（agent-desktop）

import wechat_ad as wx  # noqa: E402


def read_app_sessions(app, pages=1):
    if normalize_app(app) == LARK_APP:
        return read_lark_sessions()
    with wx.session() as win:
        return {s.pop("name"): s for s in wx.sessions(win, pages)}


def read_chat_messages(app, chat_name, limit=15):
    """读会话消息。微信返回最新在前；飞书保持接口原样。"""
    bundle = normalize_app(app)
    if bundle == LARK_APP:
        msgs = [_lark_msg_out(m) for m in _lark_messages(_lark_resolve_chat(chat_name), limit)]
        return {"app": bundle, "chat": chat_name, "messages": msgs}
    with wx.session() as win:
        return {"app": bundle, **wx.read_messages(win, chat_name, limit)}


def send_chat_message(app, chat_name, text):
    bundle = normalize_app(app)
    if bundle == LARK_APP:
        data = run_lark("im", "+messages-send", "--chat-id", _lark_resolve_chat(chat_name), "--text", text)
        return {"ok": True, "app": bundle, "chat": chat_name, "sent": text, "message_id": data.get("message_id")}
    with wx.session() as win:
        return {"ok": True, "app": bundle, **wx.send(win, chat_name, text)}


def download_chat_file(app, chat_name, filename=None, dest_dir="~/Downloads"):
    bundle = normalize_app(app)
    if bundle == LARK_APP:
        return _download_lark_file(chat_name, filename=filename, dest_dir=dest_dir)
    with wx.session() as win:
        return {"ok": True, "app": bundle, **wx.download(win, chat_name, filename, dest_dir)}


def _wechat_only(app, cmd):
    if normalize_app(app) != WECHAT_APP:
        raise SystemExit(f"{cmd} 只支持微信")


def main():
    parser = argparse.ArgumentParser(description="微信 / 飞书读写发统一工具")
    parser.add_argument("app", help="wechat|lark|微信|飞书")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ses = sub.add_parser("sessions", help="只读列出会话列表")
    p_ses.add_argument("--pages", type=int, default=1, help="微信：向下多翻几屏（默认只读第一屏）")

    p_read = sub.add_parser("read", help="读取会话最近消息（微信最新在前）")
    p_read.add_argument("--chat", required=True, help="会话名称（完整名字）")
    p_read.add_argument("--limit", type=int, default=15, help="最多返回条数")

    p_send = sub.add_parser("send", help="向指定会话发送消息")
    p_send.add_argument("--chat", required=True, help="会话名称")
    p_send.add_argument("--text", required=True, help="发送内容")

    p_dl = sub.add_parser("download", help="下载指定会话中的文件到本地目录")
    p_dl.add_argument("--chat", required=True, help="会话名称")
    p_dl.add_argument("--file", default=None, help="文件名关键字（省略则下载最新的文件）")
    p_dl.add_argument("--dest", default="~/Downloads", help="保存目录（默认 ~/Downloads）")

    p_open = sub.add_parser("open", help="微信：打开会话；带 --match 时点开从最新往上第 N 条匹配的消息")
    p_open.add_argument("--chat", required=True, help="会话名称")
    p_open.add_argument("--match", default=None, help="消息文字包含的内容，如 图片 / 聊天记录 / 文件名")
    p_open.add_argument("--nth", type=int, default=1, help="从最新往上数第几条匹配（默认 1）")

    p_rec = sub.add_parser("record", help="微信：读已打开的转发聊天记录窗口（从早到晚）")
    p_rec.add_argument("--title", default="聊天记录", help="记录窗口标题关键字")

    p_ro = sub.add_parser("record-open", help="微信：点开聊天记录窗口里第 N 条（record 输出的序号）")
    p_ro.add_argument("--index", type=int, required=True)
    p_ro.add_argument("--title", default="聊天记录")

    p_img = sub.add_parser("image", help="微信：操作已打开的图片查看器")
    p_img.add_argument("--shot", default=None, help="把当前图片截成 PNG 存到这个路径，用来看图")
    p_img.add_argument("--zoom", type=int, default=0, help="放大 N 次（负数缩小）")
    p_img.add_argument("--save", default=None, help="保存原图到这个目录")
    p_img.add_argument("--close", action="store_true", help="操作完关掉查看器")

    p_close = sub.add_parser("close", help="微信：关掉标题含关键字的子窗口（聊天记录、图片和视频）")
    p_close.add_argument("--title", required=True)

    args = parser.parse_args()
    out = lambda d: print(json.dumps(d, ensure_ascii=False, indent=2))  # noqa: E731

    if args.cmd == "sessions":
        data = read_app_sessions(args.app, args.pages)
        if args.json:
            return out(data)
        for name, s in data.items():
            flags = [f"未读={s['unread']}"] if s.get("unread") else []
            flags += ["免打扰"] if s.get("muted") else []
            flag_s = f" [{','.join(flags)}]" if flags else ""
            print(f"{name}{flag_s} ({s.get('time','')}): {s.get('preview','')[:80]}")
    elif args.cmd == "read":
        res = read_chat_messages(args.app, args.chat, limit=args.limit)
        if args.json:
            return out(res)
        if normalize_app(args.app) == WECHAT_APP:
            top = "（已到最早）" if res.get("reached_top") else ""
            print(f"=== {args.chat} 最近 {sum(m['kind'] == 'msg' for m in res['messages'])} 条，最新在前{top} ===")
            for m in res["messages"]:
                print(f"-- {m['text']}" if m["kind"] != "msg" else f"  {m.get('sender', '?')}: {m['text']}")
        else:
            print(f"=== {args.chat} (最近 {len(res['messages'])} 条) ===")
            for m in res["messages"]:
                print(f"  [{m['time']}] {m['sender']}: {m['text']}" if m.get("sender") else f"  {m['text']}")
    elif args.cmd == "send":
        out(send_chat_message(args.app, args.chat, args.text))
    elif args.cmd == "download":
        out(download_chat_file(args.app, args.chat, filename=args.file, dest_dir=args.dest))
    elif args.cmd == "open":
        _wechat_only(args.app, "open")
        with wx.session(keep_front=True) as win:
            if args.match:
                out(wx.open_bubble(win, args.chat, args.match, args.nth))
            else:
                wx.open_chat(win, args.chat)
                out({"opened": args.chat})
    elif args.cmd == "record":
        _wechat_only(args.app, "record")
        with wx.session(keep_front=True):
            out(wx.read_record(args.title))
    elif args.cmd == "record-open":
        _wechat_only(args.app, "record-open")
        with wx.session(keep_front=True):
            out(wx.open_record_item(args.index, args.title))
    elif args.cmd == "image":
        _wechat_only(args.app, "image")
        with wx.session(keep_front=True):
            res = {}
            if args.zoom:
                res.update(wx.image_zoom(args.zoom))
            if args.shot:
                res.update(wx.image_shot(args.shot))
            if args.save:
                res.update(wx.image_save(args.save))
            if args.close:
                wx.close_window(wx.image_viewer()["id"])
                res["closed"] = True
            out(res)
    elif args.cmd == "close":
        _wechat_only(args.app, "close")
        w = wx.find_window(args.title)
        if not w:
            raise SystemExit(f"没有标题含「{args.title}」的微信窗口")
        wx.close_window(w["id"])
        out({"closed": w["title"]})


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        raise SystemExit(f"错误: {e}")
