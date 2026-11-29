# llms-chat — 多厂商 AI 聊天页（NobleHost Iizinan）

基于 [ServiceStack/llms](https://github.com/ServiceStack/llms) v4.0.30（`llms-py`），
一个网页里同时用中转站和官方 API：OpenAI、Claude、Gemini、DeepSeek 等 24 个
官方厂商 + 任意自定义 OpenAI 兼容端点（中转站），界面里下拉切换模型。

已在本地实测通过（Python 3.12，包本身要求 `>=3.11` 无上限，面板的 3.13.14
符合；唯一依赖 `aiohttp`，装完约 49 MB；首页 200、监听 0.0.0.0、自定义中转站
出现在模型列表、聊天记录落在服务端 SQLite）。

## 部署

1. 新建一个 Git 仓库，把本目录的全部文件放进去（**不要**放 `llms.env`，
   它在 `.gitignore` 里）。
2. 面板 Iizinan → Startup → Git Repo Address 填仓库地址，启动服务器。
   面板会装 `requirements.txt` 再跑 `app.py`。
3. **第一次启动前**，用面板文件管理或 SFTP 传一个 `llms.env` 到服务器根目录
   （照着 `llms.env.example` 填）。最重要的是先设管理员密码：
   `LLMS_ADMIN_USER=admin` / `LLMS_ADMIN_PASSWORD=...`，再填 API key。
   没设密码也能启动，但聊天页会是公开的，任何人都能花你的额度。
4. 打开 `http://5.175.222.202:31163`，用 admin 账号登录。

## 中转站管理页（不用改文件）

服务器跑起来后，打开 `http://5.175.222.202:31163/relay-admin`，用 admin
账号登录，就能管理多个中转站。每个中转站的设置项和原项目 `llms.json`
里的厂商配置一一对应：

- 协议：`openai-local`（调中转站的 `/v1/models` 自动发现模型；模型
  框留空就自动发现，填了就只用填的）、`@ai-sdk/openai-compatible`
  （不自动发现，模型必须手动填）、`@ai-sdk/anthropic`（Anthropic
  Messages 协议，POST `{api}/messages`，模型必须手动填；中转站得
  是走 Anthropic 协议的。Google 的厂商在原项目里把聊天地址写死
  在官方域名上，改不了 Base URL，所以没法当中转站协议，这里不提供）
- Base URL、API Key（带显示/隐藏切换）、显示名称（模型下拉里显示的名字）
- 模型（一行一个）、只要这些模型 / 排除这些模型（正则过滤）
- 默认温度（0–2）、启用开关、备注

列表是卡片式的（参考 farion1231/cc-switch 的中转站卡片）：每张卡片
显示协议标签、启用状态、Base URL、模型小标签、Key 状态和备注，点
编辑才展开表单，复制可以把一张卡的配置带到添加表单里再改（Key 得
重新填），每个编辑表单下面还有一份“保存的配置预览”，能看到这次会
往 llms.json 里写什么。

点保存立即生效，不用重启服务器。聊天框的模型下拉里，各中转站的模型
按中转站分组显示。

管理员登录后，聊天界面左下角齿轮打开的设置页里也会出现一张“中转站
设置”卡片，点里面的按钮就进这个管理页（只有 admin 能看到这张卡片）。

权限：这个页面只有 admin 能打开。没登录打开是 401，登录了但不是 admin
是 403。Key 只存在服务器上的 `llms.env` 里，页面上永远不显示完整内容，
只显示“已设置（…末 4 位）”或“未设置”；删除中转站时它的 Key 也会从
`llms.env` 里删掉。

实现：它是 llms.py 的一个扩展（`extensions/relay-admin/`），启动壳每次
启动时都会把它装进 `~/.llms/extensions/`。注意：仓库更新后，面板上要把
Startup 里的 Auto Update 改成 TRUE 再重启，服务器才会从 Git 拉新代码。

## 发消息没反应的修复（HTTP 下 crypto.randomUUID 不可用）

聊天界面发消息时调 `crypto.randomUUID()` 生成消息 ID，但浏览器只在
安全上下文（HTTPS 或 localhost）里提供这个函数；本站是 HTTP + IP，
所以一点发送就报 `TypeError: crypto.randomUUID is not a function`，
消息发不出去。扩展在聊天页里注入了一个很小的 polyfill（用
`crypto.getRandomValues` 实现 UUID v4），发消息在 HTTP 下也能用了。
其他 OpenAI 参数（top_p、max_tokens 等）是每次聊天的设置，在聊天界面
自己的设置框里改，不在中转站配置里。

## 加中转站（改文件的方式）

`llms.json` 里 `providers` 下的 `myrelay` 这一条就是中转站模板：`api` 改成
你的中转站地址（以 `/v1` 结尾）。模型名**不用手写**：模板用的是
`openai-local` 类型，启动时会自动调中转站的 `GET /v1/models` 把模型列表拉
下来，界面里直接就能选。new-api、one-api 这类中转站都有这个接口。

两个注意点：一是自动拉下来的模型没有价格、上下文长度这些信息，用量统计
里的成本按 0 算；二是如果你的中转站没实现 `/v1/models`，启动时列表会是
空的，那就改回手动写模型的方式：把 `npm` 换成 `@ai-sdk/openai-compatible`，
再加一个 `models` 对象（每个模型写 `id`、`name`，格式见本仓库之前的提交），
重启生效。

然后把 key 写进服务器上的 `llms.env`，重启服务器。`app.py` 会在启动时自动
把有 key 的厂商重新启用（llms.py 有个坑：启动时缺 key 的厂商会被自动禁用并
写回配置文件，加了 key 不重启不会自己回来，这个启动壳已经处理了）。

也可以直接改服务器上 `~/.llms/llms.json` 再重启，效果一样；改仓库里的文件
则要在面板拉取更新后才生效。

## 给别人用

登录 admin 账号 → 右上角头像菜单 → Manage Users → Create User。
普通用户只能选模型聊天，看不到任何 API key，聊天记录按账号隔离，
互相看不到。注意：别人能用你启用的所有模型，花的是你的额度，
目前没有按人限额的功能，给别人用之前只启用便宜的模型/中转站。

## 聊天记录与备份

v3 开始记录存在服务端 SQLite（`~/.llms/user/default/app/app.sqlite`），
换浏览器、换设备登录同一账号都能接着聊。备份就是把服务器上的 `~/.llms`
整个文件夹拷出来。正常重启、停止再启动都在；只有面板里点 Reinstall
Server 重装会清空。

## 故障排查

- 启动日志里 `Disabled unavailable providers: xxx`：这个厂商缺 key 被自动
 禁用了。把 key 写进 `llms.env` 再重启，启动壳会自动重新启用。
- 首页打不开：看面板 Console 日志，确认 `llms --serve 31163` 是否在跑，
  以及 `llms.env` 是否传到了服务器根目录。
- `llms is not installed`：部署时 `requirements.txt` 没装上，检查面板的
  启动日志里 pip 那一步。
- 界面里没有某个模型：先确认 `llms.json` 里该厂商 `enabled` 是 true，
  再确认对应的 key 在 `llms.env` 里，重启后看日志。
