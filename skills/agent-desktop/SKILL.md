---
name: agent-desktop
description: 用 agent-desktop CLI 看和操作桌面 GUI（macOS/Windows/Linux），走系统可访问性树而非截图。当需要点击按钮、填表单、读界面状态、开关选项、滚列表、敲快捷键、截图、管理窗口、操作剪贴板、查看通知，或要自动化 Tauri/Electron 应用时使用。只用 skill + CLI，本机不注册任何 MCP。
---

# agent-desktop

安装方式：`npm install -g agent-desktop`（当前实测至 `v1.4.0`）。

**只用 skill + CLI，各 harness 都不注册 MCP。** 不使用 MCP 形态的原因：几十个 `desktop_*` 工具会占满上下文、不能和 `jq`/python 组合、错误多包一层。CLI 才能写出 `snapshot | python 选 ref | click` 这种流水线。

skill 靠符号链接到各个 harness 的发现路径，正本只有一份：

| harness | 发现路径 |
|---|---|
| Claude Code | `~/.claude/skills/agent-desktop` |
| Codex | `~/.codex/skills/agent-desktop` |
| Pi、omp | `~/.agents/skills/agent-desktop`（omp 读 `.agent/skills` 和 `.agents/skills`） |
| opencode | `~/.config/opencode/skills/agent-desktop` |

全部指向 `~/skills/agent-desktop`。

**权威指引在二进制里，随版本走，先读它，不要只信本文件：**

```bash
agent-desktop skills get desktop     # 循环、ref、校验、重试规则
agent-desktop skills get platform    # 当前 OS 的差异
agent-desktop <command> --help
```

本文件只补充本机实测过的事实。

## 基本循环

```bash
agent-desktop status                      # 平台、权限、支持的 surface
agent-desktop list-windows --app "X"      # 多窗口时先拿 window id
agent-desktop snapshot --app "X" --window-id w-1 -i --compact
agent-desktop click @sAbC123:e12
agent-desktop snapshot --app "X" -i       # 复读同一区域做校验
```

- 输出统一是一个 JSON envelope：`{version, ok, command, data|error}`。
- ref 形如 `@<snapshot_id>:eN`，只在本次快照内有效。界面一变就重拍。
- `error.disposition.retry` 只有 `safe`（即 `not_delivered`）才能重试；其他值说明动作可能已经落地，重试会点两次或输入两次。

## 本机实测的坑（macOS / Tauri + WKWebView）

1. **快照只剩 3 个 ref（只有 Close / Full Screen / Minimize）时，先 `focus-window --window-id <id>`**。Tauri/WebView 应用长时间被完全遮挡后出现过这种情况，同时截图是纯白图；重启应用后直接正常。别把空白截图当成应用的真实状态。
   - `focus-window` 只吃 `--window-id`，不支持位置参数。
2. **文字输入一律先 click 聚焦，再 `set-value`，不要用 `type`。**
   - `type` 在部分 WebView 表单里稳定报 `ACTION_FAILED`（`AXSelectedText` 落地但 value 仍为空）。
   - `set-value` 不先 click 也会 `ACTION_FAILED`；click 后成功并回读一致。
   - 两者都要用 `get --property value` 回读确认，别只看 `ok`。
3. **`is --property checked` 在 ARIA checkbox 上不可靠**（返回 false 但界面已勾选）。勾选状态用截图或 `states` 交叉验证。
4. **键盘类动作（`press`）在 headless 下会 `STALE_REF`**，提示「named window's exact focus could not be confirmed」，要加 `--headed`；加了会把目标窗口前置。
5. **同名窗口**要 `list-windows` 拿 id，否则 `AMBIGUOUS_TARGET`。
6. **`batch` 的 args 是对象不是数组**：`[{"command":"version","args":{}}]`。
7. macOS 没有 `timeout` 命令，别在脚本里用。

## 安全

- 会改用户真实配置的操作（切供应商、改 API Key、删文件、提交表单）先说明后果并取得确认再点。
- 快照、截图、剪贴板可能含隐私内容，别写进公共日志或上传。
- `--headed` 会真的动鼠标和焦点，只在需要物理输入时用。
