---
name: im-desktop
description: 微信（com.tencent.xinWeChat）和飞书的现成命令行工具：读会话列表、看指定会话的消息（微信从最新往上读）、点开图片放大查看或保存原图、点开别人转发的聊天记录并查看其中的图片、下载会话里的文件、发微信消息。任何 Agent 要看微信/飞书消息、处理微信里的图片/聊天记录/文件时使用。微信走 agent-desktop 操作桌面端，飞书走 lark-cli 官方接口。
---

# im-desktop（微信 / 飞书）

所有操作已封装进 `scripts/im_cli.py`，**直接调用脚本**，不要从零拼 `agent-desktop` 命令。

```bash
CLI="python3 ~/skills/im-desktop/scripts/im_cli.py"
```

`--json` 是全局参数，写在子命令前面：`$CLI wechat --json read ...`。

## 看消息：一律从最新往上看

```bash
$CLI wechat sessions                 # 会话列表第一屏（名字、未读数、免打扰、最后一条预览）
$CLI wechat sessions --pages 3       # 往下多翻几屏
$CLI wechat read --chat "张三" --limit 15
```

- `read` 输出**最新在前**：第一行就是最新一条，往下越来越早。不够就加大 `--limit`，不要反过来从早往晚读。
- 给用户转述时也按这个顺序：先说最新的，再往前补上下文。
- 每条带发言人：`我`、单聊对方名字、群聊里从截图识别出的群昵称（偶尔会认错一两个字，以消息内容为准）。`--` 开头的行是时间分隔或「xx 撤回了一条消息」这类提示，不计入条数。
- 图片、文件、转发的聊天记录在文字里分别显示为 `图片`、`文件\n<文件名>\n<大小>…`、`聊天记录<标题>…`。
- 会话名要写完整（群名不带人数）。在列表首屏就直接点，不在就用微信搜索框搜，只认名字完全一致的联系人/群聊；没有一致的会报错并列出搜到的名字。

## 点开图片：放大看、保存原图

```bash
$CLI wechat open --chat "张三" --match 图片 --nth 1     # 从最新往上第 1 张图片，打开图片查看器
$CLI wechat image --shot /tmp/wx_img.png             # 把当前图片截成 PNG，再用 Read 看
$CLI wechat image --zoom 2 --shot /tmp/wx_img.png    # 放大两档再截（看小字）
$CLI wechat image --save ~/Downloads --close         # 保存原图到目录，然后关掉查看器
```

`open --match` 按消息文字包含关系匹配、从最新往上数第 `--nth` 条，也能用来点开链接、文件等其他消息。查看器里可以先 `--shot` 看，确认是要的那张再 `--save`。

## 别人转发的聊天记录

```bash
$CLI wechat open --chat "张三" --match 聊天记录          # 点开最新一条转发记录，弹出记录窗口
$CLI wechat record                                     # 读整份记录：从早到晚，每条带序号、发言人、内容和时间
$CLI wechat record-open --index 3                      # 点开第 3 条（通常是图片），进入图片查看器
$CLI wechat image --shot /tmp/rec3.png                 # 之后同上：看图 / 保存
$CLI wechat close --title 聊天记录                      # 看完关掉记录窗口
```

转发记录是一份固定的文档，所以 `record` 按原顺序从早到晚输出；记录里的文字消息会带被引用的内容和时间。

## 下载文件

```bash
$CLI wechat download --chat "项目群" --file "对接说明" --dest ~/Downloads
$CLI wechat download --chat "文件传输助手"             # 不传 --file：最新的一个文件
```

从最新往上找第一条文件名包含 `--file` 的文件消息，再从微信本地文件目录（`xwechat_files/<账号>/msg/file/<年-月>/`）复制出来。微信存同名文件时会加 `(1)` 这类后缀，脚本按气泡上显示的大小挑对的那份，复制出来用原名。本机还没有的大文件，脚本会点一下那条文件消息让微信下载，最多等 2 分钟。

## 发消息

```bash
$CLI wechat send --chat "文件传输助手" --text "测试"
```

**未经用户明确指定对象和内容，绝不给真人或群发消息**；自测只发 `文件传输助手`。以「点发送后输入框清空」判断发出；报「输入框还有内容」时先 `read` 确认，不要直接重发。

## 飞书

```bash
$CLI lark sessions
$CLI lark --json read --chat "我的测试群" --limit 15
$CLI lark download --chat "我的测试群" --file "报告.docx" --dest ~/Downloads
```

- 走 `lark-cli` 用户身份的官方接口，不碰飞书桌面端。`sessions` 取最近活跃的 20 个会话，不含未读数。`read` 单次最多 50 条；`download` 在最近 50 条里找文件。非文本消息的内容是接口原文，如 `<file key="..." name="..."/>`。
- **飞书不能发消息**：用户有意没授权 `im:message.send_as_user`。不要运行 lark-cli 给出的补授权命令，也不要改用桌面端代发，需要发时请用户自己发。

## 微信操作对用户的影响

- 每次操作会把微信切到前台、移动鼠标点击和滚动（微信是 Qt 应用，按钮和消息只认物理点击）。`sessions`、`read`、`download`、`send` 结束后切回原来的前台应用；`open`、`record`、`image` 停在微信上，方便接着看。
- 操作期间用户别动鼠标，否则点击可能落空或点错。
- 微信最小化时会自动恢复窗口。
- 所有微信命令共用一把锁，同一时间只跑一个；等锁超过 120 秒报错。
- 搜索会话时借用一下剪贴板（用完恢复原来的文本；剪贴板里如果是图片等非文本内容会丢失）。

依赖：开源 CLI [agent-desktop](https://github.com/vercel-labs/agent-desktop)（`npm install -g agent-desktop`，需要辅助功能和屏幕录制权限，`agent-desktop status` 查看）；`swiftc`（首次运行把 `scripts/wx_see.swift` 编译到 `~/.cache/im-desktop/wx_see`）；运行脚本的终端要有「完全磁盘访问权限」（下载文件要读微信容器目录）；飞书需要 `lark-cli` 已用用户身份登录。

## 已知限制

- 只支持微信窗口在主显示器上。
- 公众号 / 服务号会话没有消息列表和输入框，`read` / `send` 会报错。

## 脚本没覆盖的操作：手动用 agent-desktop

先读 agent-desktop 自带指引（`agent-desktop skills get desktop`）。微信上已验证的做法：

| 要做的事 | 做法 |
| --- | --- |
| 指定应用 | 一律用 bundle ID `--app com.tencent.xinWeChat`；多窗口时先 `list-windows` 拿 `--window-id`（主窗口标题「微信」，另有「群聊的聊天记录」「图片和视频」等） |
| 读界面 | `snapshot --window-id <id> --include-bounds`（不加 `-i`，否则会话行和消息气泡会被过滤掉）。会话列表 `session_list`，行 `session_item_<会话名>`；消息区 `chat_message_list`，气泡 `chat_bubble_item_view`（文字在 name，没有发言人字段）；时间分隔是没有 id 的 statictext；标题 `current_chat_name_label`（群聊在 `big_title_line_h_view` 里带「(人数)」）；输入框 `chat_input_field` |
| 点会话、消息、工具栏按钮 | 这些元素没有 ref 或不接受语义点击：先 `focus-window --window-id <id>`，再 `--headed mouse-click --xy <中心点>`（坐标是屏幕点，取自 bounds） |
| 滚动消息区 | 列表不支持 `scroll`：`--headed mouse-wheel --x X --y Y --dy N`，正数往上（更早），每格约 18 点，单次最多 1000 |
| 关闭子窗口 | 窗口里 name 为 `Close` 的 ref 可以直接 `click`（不用 headed） |
| 搜索框 | agent-desktop 的 `set-value` / `type` / `press` 都不会触发微信搜索；要点击搜索框后用 System Events 粘贴：`osascript -e 'tell application "System Events" to keystroke "v" using command down'`。搜索结果浮层 agent-desktop 看不到，用 `~/.cache/im-desktop/wx_see search <微信pid>` 读出各结果的 id（`search_item_<类型>_<名字>`）和坐标 |
| 图片查看器保存 | 点「保存」按钮后弹出系统另存为面板，用 `--surface sheet` 读：文件名 `saveAsNameTextField`，位置 `where popup`（默认「下载」），确认按钮 `OKButton` 可以直接 `click` |
| 判断谁发的 | 截整屏（`screenshot --screen 0`），看气泡顶部左侧（对方）还是右侧（自己）有头像；群聊发言人名字在左侧头像右边的一行小字 |
