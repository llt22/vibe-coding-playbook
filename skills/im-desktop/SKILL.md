---
name: im-desktop
description: 微信（com.tencent.xinWeChat）和飞书（com.electron.lark）macOS 桌面端操作指南与现成命令行工具。当任何 Agent 需要读取微信/飞书会话列表、进入指定会话查看完整聊天内容、或在桌面端发送微信/飞书消息时使用，避免重复摸索 agent-desktop 的应用坑点。
---

# im-desktop（微信 / 飞书桌面端读与发）

所有微信/飞书桌面端高频操作已封装进 `scripts/im_cli.py`（底层依赖开源 CLI [agent-desktop](https://github.com/vercel-labs/agent-desktop)，需先 `npm install -g agent-desktop`），**优先直接调用脚本**，不要从零拼 `agent-desktop` 命令试错。

```bash
CLI="python3 ~/skills/im-desktop/scripts/im_cli.py"

# 1. 只读左侧会话列表（不点开、不消红点）
$CLI wechat sessions
$CLI lark sessions

# 2. 进入指定会话读取最近 N 条完整消息（自动切回原前台应用）
$CLI wechat read --chat "文件传输助手" --limit 15
$CLI lark read --chat "测试会话" --limit 15 --json

# 3. 下载会话中的文件到本地目录（默认 ~/Downloads，不传 --file 则下最新一个）
$CLI wechat download --chat "示例项目群" --file "示例文档.docx" --dest ~/Downloads
$CLI lark download --chat "测试会话" --file "test.txt" --dest ~/Downloads

# 4. 发送消息（发给非本人/外部联系人前，必须先经用户明确确认！）
$CLI wechat send --chat "文件传输助手" --text "测试"
$CLI lark send --chat "自己或测试账号" --text "测试"
```

## 必须遵守的安全与交互规则

1. **禁止未确认外发**：未经用户明确指定对象和内容，绝不向真人或外部群调用 `send`。自测只发 `文件传输助手`（微信）或自己的测试账号（飞书）。
2. **发消息前先读再发**：不确定的会话名先用 `sessions` 核对精确名称；如在视口外，脚本会自动走搜索（飞书搜索会短暂借用剪贴板并在完成后恢复）。

## 已验证的应用踩坑备忘（仅排查脚本异常时参考）

### 微信 (`com.tencent.xinWeChat`)
- 必须用 bundle ID `com.tencent.xinWeChat`，传 `"微信"` 会因多进程报 `AMBIGUOUS_TARGET`。
- 无头 `click` 全部被拒（`POLICY_DENIED`），点击与搜索框键入必须带 `--headed`。
- 左侧会话列表固定 `native_id=session_list`（子项 `session_item_<会话名>`），右侧消息区固定 `native_id=chat_message_list`，输入框固定 `native_id=chat_input_field`；单聊标题为 `big_title_line_h_view`，群聊标题为 `current_chat_name_label`。
- 微信沙盒目录（`~/Library/Containers/.../xwechat_files`）受 macOS 权限保护不可直接 `cp`，必须走右键菜单 `另存为...` 保存到外部目录。
- 输入框 `set-value` 正常，点击 `发送` 按钮需 `--headed mouse-click`；搜索框 `set-value` 不触发搜索，需 `--headed type`。

### 飞书 (`com.electron.lark`)
- 若已配置 `lark-cli` 个人用户授权，优先走 `lark-im` Skill 的 API；无用户态权限时用本 Skill 走桌面端。
- `focus-window` 会假成功但窗口未置前，必须 `open -b com.electron.lark`。
- 窗口最小化（`minimized=true`）时 Electron 会暂停界面刷新，需先 `restore` 才能看到最新消息。
- 左侧会话列表无整体 `session_list` 容器，按窗口相对 x 坐标解析 `statictext`；搜索浮层用 `cmd+k` + `clipboard-set` + `cmd+v` + `return`。
- 输入框 `set-value` 可能返回状态校验错误但文本已写入，随后 `--headed press return` 即可发出。
