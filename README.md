# agent-router

为 Claude Code 提供 Anthropic 兼容的本地 API 路由：按配置把请求转发到官方
Anthropic Messages API 或第三方 OpenAI-compatible 上游，并完成流式、工具调用与
系统提示的协议转换。API key 只从受保护的配置文件或环境变量读取，仓库中不含任何
真实密钥。

需求文档：[docs/requirements.md](docs/requirements.md)
