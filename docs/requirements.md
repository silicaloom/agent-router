# agent-router 需求

Status: Draft

## 目标

为 Claude Code 提供一个在 macOS 与 Linux 上本地运行的 API 路由。Claude Code 把
`ANTHROPIC_BASE_URL` 指向 agent-router；agent-router 暴露 Anthropic Messages API
兼容入口，并按配置把每个请求转发到官方 Anthropic Messages API 或第三方
OpenAI-compatible（Chat Completions）上游。对 OpenAI 上游完成流式、工具调用与
系统提示等协议转换，使 Claude Code 能像使用 Anthropic 一样使用这些模型。第一版
通过单个 CLI 与 TOML 配置文件工作；API key 只从 0600 权限的配置文件或环境变量
引用读取，仓库和代码中没有任何真实密钥，并有本地访问令牌与脱敏日志保护。

## 需求

### CLI 与配置

1. 提供可执行命令 `agent-router`，支持 `init`、`serve` 与 `--version`；未知子命令
   或参数时退出码非零并打印用法。
2. `agent-router init` 在默认位置创建 `~/.agent-router/`（权限 0700）与
   `config.toml`（权限 0600），写入带注释的示例配置；默认示例同时包含一个
   `anthropic` provider 与一个 `openai` provider（后者 `base_url` 为占位符）。已存在
   配置文件时不覆盖，除非传入 `--force`；命令结束时打印下一步操作。
3. `agent-router init` 生成 `~/.agent-router/token`（权限 0600），内容为至少 32 字节
   的密码学安全随机本地访问令牌；文件已存在时保留原值。
4. `agent-router serve` 默认读取 `~/.agent-router/config.toml`，并支持
   `--config <path>`。配置文件缺失、TOML 语法错误、字段类型错误或 route 引用未知
   provider 时，退出码非零，错误信息包含文件路径与出错字段路径，且绝不回显字段值。
5. 配置为 TOML，至少包含：`server.host`（默认 `127.0.0.1`）与 `server.port`；
   `providers.<name>`（`type` 为 `anthropic` 或 `openai`，`base_url` 与 `api_key`）；
   `routes`（Claude Code 模型名或前缀通配符 → `provider` 与可选 `model`）；
   `logging`（级别与日志路径）。
6. `api_key` 的值可以是字面量，也可以是形如 `${ENV_VAR}` 的环境变量引用；引用的
   环境变量不存在时 `serve` 启动失败，并只指出缺失的变量名。
7. 配置文件与令牌文件的权限必须为 0600；`init` 创建时即为 0600。`serve` 加载时若
   文件对 group 或 other 可读，拒绝启动，并打印精确的 `chmod` 修复命令；不自动
   修改权限。
8. 仓库内任何文件、示例配置、测试夹具与生成物都不包含真实密钥；示例只使用
   `CHANGE_ME` 或 `${ENV_VAR}` 占位符；`.gitignore` 排除 `config.toml`、`.env`、
   日志与令牌文件。
9. `make check` 运行密钥扫描，命中 `sk-`、`sk-ant-`、`AKIA` 等真实密钥形态的模式
   （允许明确列出的占位符）时失败；代码中不得硬编码任何 API key、访问令牌或
   上游凭据。

### 本地服务与访问控制

10. `serve` 只接受回环地址；`server.host` 不是 `127.0.0.1`、`::1` 或 `localhost`
    时启动失败。第一版不提供局域网或远程监听。
11. `serve` 启动时读取本地访问令牌，并要求每个 API 请求在
    `Authorization: Bearer <token>` 或 `x-api-key: <token>` 中携带匹配的令牌；缺失
    或错误时返回 HTTP 401 与 Anthropic 错误 JSON，且请求不进入路由或上游。
12. `serve` 启动成功后打印实际监听地址、`ANTHROPIC_BASE_URL` 与
    `ANTHROPIC_AUTH_TOKEN` 的赋值行、配置路径与日志路径；不打印任何上游 API key。
13. 提供 `GET /health`，无需上游调用即返回 200 与 JSON（版本、监听地址、已加载的
    provider 名称；不含密钥）。
14. `serve` 收到 SIGINT 或 SIGTERM 时停止接受新请求、关闭在途连接、刷新日志，并以
    0 退出。
15. 请求体默认上限 32 MiB，超出返回 413 Anthropic 错误 JSON；上游超时可配置，
    默认 120 秒，超时返回 504。

### 入口兼容性

16. 实现 `POST /v1/messages`，同时支持非流式与流式。正确解析 Anthropic Messages
    请求字段：`model`、`max_tokens`、`messages`、`system`、`tools`、`tool_choice`、
    `stream`、`temperature`、`top_p`、`stop_sequences`、`metadata`、`cache_control`、
    `thinking` 以及 `anthropic-beta` 请求头；未知但无害的字段被忽略而不是报错。
17. 非流式响应为 Anthropic Message JSON，包含 `id`、`type: message`、`role`、
    `content` 块、`model`、`stop_reason`、`stop_sequence` 与
    `usage.input_tokens`/`output_tokens`。
18. 流式响应为 Anthropic SSE 事件序列：`message_start`、成对的
    `content_block_start`/`content_block_delta`/`content_block_stop`、
    `message_delta`、`message_stop`，顺序与字段合法；文本与工具参数逐事件转发，
    不整段缓冲。
19. 实现 `POST /v1/messages/count_tokens`：Anthropic 上游透传；OpenAI 上游用本地
    估算返回 `input_tokens`，不发起上游请求。
20. 未知路径返回 404、错误方法返回 405、非法 JSON 返回 400，均为 Anthropic 错误
    JSON 形态。

### 路由

21. 根据请求 `model` 选择 route：先精确匹配，再匹配前缀通配符（如 `claude-*`），
    最后回落到可选的 `default` route；全部不匹配时返回 400，错误消息列出已配置的
    模型模式。
22. 每条 route 解析为 `(provider, 上游 model)`；未配置 `model` 时沿用请求中的模型
    名。Route 引用不存在的 provider 在启动时即校验失败。
23. Anthropic provider：把请求转发到其 `base_url`（默认
    `https://api.anthropic.com`）的 `/v1/messages`，用该 provider 的 `api_key` 替换
    鉴权头，保留流式、工具、系统提示与缓存等全部语义，不改写响应体。
24. OpenAI-compatible provider 必须配置 `base_url`，且只使用 Chat Completions
    （`/chat/completions`）；拼接时正确处理 `base_url` 的 `/v1` 前缀与尾部斜杠，
    不产生重复路径。
25. 不向上游转发客户端的访问令牌、Cookie 或与本请求无关的请求头；OpenAI provider
    也不接收 `anthropic-beta` 头。
26. 上游非 2xx 映射为 Anthropic 错误 JSON：保留 HTTP 状态码，并把 401 映射为
    `authentication_error`、403 为 `permission_error`、404 为 `not_found_error`、
    429 为 `rate_limit_error`、5xx 为 `api_error`；上游正文只有经过同一脱敏后才可
    回传。
27. 上游连接失败返回 502、超时返回 504；错误消息说明 provider 与上游地址，不含
    密钥。
28. 第一版不做失败回退、自动重试、负载均衡或熔断。

### OpenAI 协议转换

29. 请求转换：`system`（字符串或 text 块数组）转为 OpenAI system 消息；Anthropic
    `messages` 中的 text 块、`tool_use` 与 `tool_result` 转为 OpenAI 的
    user/assistant/tool 消息与 `tool_calls`；`tools` 转为 OpenAI function 定义；
    `tool_choice` 的 `auto`/`any`/`tool`/`none` 做对应映射；`stop_sequences` 转为
    `stop`；`max_tokens` 传给上游；固定 `n=1`，流式时设置
    `stream_options.include_usage=true`。
30. 响应转换：OpenAI 文本转为 Anthropic `text` 块；`tool_calls` 转为 `tool_use`
    块，函数参数字符串解析为 `input` 对象；`finish_reason` 映射为 `stop_reason`
    （`stop`→`end_turn`、`length`→`max_tokens`、`tool_calls`→`tool_use`、
    `content_filter`→`end_turn` 并记录警告）。
31. 流式转换：OpenAI `delta.content` 转为 `text_delta`；`delta.tool_calls`（含分片
    的 `arguments`）先触发 `content_block_start`（`tool_use`），再逐个转发
    `input_json_delta`，结束时产出合法 JSON；`finish_reason` 出现在正确的事件位置；
    流结束总是发送 `message_delta` 与 `message_stop`。
32. Usage 转换：OpenAI `usage.prompt_tokens`/`completion_tokens` 转为 Anthropic
    `input_tokens`/`output_tokens`；流式在 `message_delta` 中给出；上游未返回
    usage 时按字符估算，并在日志标记 `usage_estimated`。
33. 在 OpenAI 路由上安全忽略 Anthropic 特有字段 `cache_control`、`thinking`、
    `metadata` 与 `anthropic-beta` 头，不得因此失败；Anthropic 路由则保留。
34. 第一版不支持 image、document、audio 等非文本内容块：OpenAI 路由遇到这类块
    返回 400 并点名块类型；Anthropic 路由原样透传。

### 日志与脱敏

35. 每次请求写一条结构化日志到 `~/.agent-router/logs/agent-router.log`（JSON
    Lines），字段包含时间、request id、模型、route、provider、上游模型、耗时、
    HTTP 状态、是否流式、input/output tokens、是否估算与错误类别。
36. 日志绝不包含消息正文、system 内容、工具参数或结果、上游 API key、本地访问
    令牌、`Authorization`/`x-api-key` 头或完整上游响应体；所有输出（含 stdout、
    stderr 与错误消息）经过同一脱敏器，把密钥形态与 `Bearer ...` 替换为
    `[REDACTED]`。
37. 日志目录权限 0700、文件权限 0600；日志级别可配置（默认 info），debug 级别也
    不得记录第 36 条列出的敏感内容。

### 交付质量

38. `make check` 在本地通过：格式化与静态检查、类型检查、单元测试、密钥扫描；
    `make e2e` 在本机通过。CI 在 PR 上运行 `make check` 与 `make e2e`。
39. `make e2e` 不依赖公网与真实密钥：使用本地 mock Anthropic 与 mock
    OpenAI-compatible 上游，覆盖非流式文本、流式文本、工具调用往返、系统提示、
    401/400/413/429/5xx/超时映射、`count_tokens`、访问令牌拒绝与日志脱敏；假密钥
    在运行时生成。
40. 单元测试覆盖：配置解析与 `${ENV}` 展开、权限拒绝、route 匹配（精确、通配、
    default、未命中）、system/tools/tool_use/tool_result 的双向映射、流式 delta 与
    tool_calls 分片、finish_reason 与 usage 映射、脱敏器。
41. README 用简体中文给出 macOS/Linux 从零开始的步骤：运行方式、`agent-router
    init`、填写第三方 OpenAI-compatible 的 `base_url` 与 key（含环境变量引用
    示例）、`agent-router serve`、在 Claude Code 中设置 `ANTHROPIC_BASE_URL`、
    `ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_MODEL` 与 `ANTHROPIC_SMALL_FAST_MODEL`、停止
    服务；示例不含真实密钥。
42. 手工验收：使用一个真实第三方 OpenAI-compatible 端点，Claude Code 经
    agent-router 完成一次流式回答和一次「读取文件 → 修改 → 运行测试」的工具调用
    往返；验收后检查日志，确认无密钥、无消息正文、无工具参数。

## 不在范围内

- 官方 OpenAI 专有 API（Responses API、Realtime、音频、图像生成、Assistants、
  Batch）；第一版只支持 Chat Completions 兼容端点。
- OpenAI 路由上的 image、document、audio 输入与多模态输出。
- 把 Anthropic 扩展思考（`thinking`）转换为 OpenAI 语义；OpenAI 路由直接忽略。
- Web 管理面板、用量看板、成本计算与计费。
- 多用户、远程监听、局域网或公网访问、TLS 终端与反向代理部署。
- 失败回退、自动重试、负载均衡、熔断与限流。
- 配置热重载。
- 操作系统钥匙串、密钥轮换与管理界面。
- OpenAI 兼容入口；第一版只提供 Anthropic 兼容入口。
- 安装包、Homebrew、Docker、单文件二进制；第一版源码运行。
- 日志轮转与长期归档。
- 跨 OpenAI 上游的提示缓存优化（字段安全忽略）。
- `n` 大于 1 的多候选响应。

## 约束

- 平台：macOS 13+ 与 Linux（x86_64/aarch64）；不要求 Windows。
- 运行方式：通过源码或包管理器的单条命令启动，无需 Docker；具体实现语言与依赖
  由设计阶段决定，但必须满足上述平台与单命令运行的要求。
- 配置格式固定为 TOML；密钥只存在于 0600 权限的文件或环境变量中。
- 项目文档使用简体中文。
- 许可证为 MIT；版权人为 `git config user.name` 的当前值（Yongwu），年份 2026。
- 仓库提供 `make check` 与 `make e2e`；CI 使用 GitHub Actions。
- 第三方 OpenAI-compatible 端点由用户提供；第一版不默认直连 `api.openai.com`。
- 构建流程每完成一个 slice 即停止，等待人工 `/clear` 后继续。

## 决策

- **路由形态**：Anthropic 兼容入口，按配置路由到 Anthropic 或 OpenAI 上游；Claude
  Code 只连接 agent-router 一个入口。
- **v1 能力**：流式、工具调用与系统提示必须完整可用，这是 Claude Code 可用的
  最低线。
- **密钥安全**：`~/.agent-router/config.toml`（0600）支持字面量 key 与
  `${ENV_VAR}` 引用；示例配置只有占位符；日志脱敏；配置文件不入库。
- **CLI 形态**：只实现 `init` 与 `serve` 两个命令，不提供自动启动 Claude Code 的
  包装器。
- **文档语言**：简体中文。
- **许可证**：MIT。
- **CI**：GitHub Actions 在 PR 上运行 `make check` 与 `make e2e`。
- **构建节奏**：每个 slice 完成后停止，等待人工 `/clear`。
- **增强功能**：只做本地用量与请求日志（脱敏）；不做失败回退、Web 面板或配置
  热重载。
- **平台与分发**：macOS 与 Linux，源码运行。
- **OpenAI 上游**：仅支持第三方 OpenAI-compatible 端点，使用 Chat Completions，
  `base_url` 必填，不默认直连官方 OpenAI。
- **访问控制**：仅绑定 `127.0.0.1`，并要求本地访问令牌。
