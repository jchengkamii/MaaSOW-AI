# 九霄小助手 AI

基于 MaaFramework 和 MXU，用于微信小游戏“九霄仙府”的自动化测试。

## 使用

支持 Windows 10 1809 及以上的 Windows 10/11 x64。

1. clone 仓库或完整解压发行包。
2. 首次运行“使用前环境准备.bat”，保持联网，等待提示 `Environment ready`。
3. 登录微信并打开“九霄仙府”，启动“九霄小助手AI.exe”。
4. 在客户端设置的「大模型」页填写 API 地址、模型名和 API Key，测试连接。
5. 在「AI 工作台」底部直接输入任务目标，也可以从左侧选择一条常用任务，按需调整参数后发送。右下角可从当前提供方支持的模型中选择本次使用的模型。
6. 在左侧「执行历史」查看本机最近的运行经过和结果。右侧原有连接检测和实时预览可继续使用。需要启动原有脚本时，切换到「常规任务」。

## 大模型设置

在「大模型设置」选择提供方，客户端会预填官方 API 地址和推荐模型。

| 提供方 | 模型 | API 地址 |
| --- | --- | --- |
| OpenAI | `gpt-6.2-sol`、`gpt-5.4-mini` | `https://api.openai.com/v1` |
| DeepSeek | `deepseek-flash` | `https://api.deepseek.com` |
| Google Gemini | `gemini-3.6-flash` | `https://generativelanguage.googleapis.com/v1beta/openai` |
| 通义千问 | `qwen3.8-flash` | `https://dashscope.aliyuncs.com/compatible-mode/v1` 或 `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` |
| Claude | `claude-sonnet-4-6` | `https://api.anthropic.com/v1` |
