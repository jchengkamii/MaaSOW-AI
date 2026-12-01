# 九霄小助手 AI 使用说明

适用：Windows 10 1809 或更新的 Windows 10/11，x64。

1. 完整解压到本地可写目录，支持中文和空格路径。
2. 首次双击“使用前环境准备.bat”，保持联网。
3. 显示 Environment ready 后，双击“九霄小助手AI.exe”。
4. 登录微信并打开九霄仙府。在前台的「大模型」设置中填写 API 地址、模型名和 API Key，再测试连接。
5. 在「AI 工作台」底部直接输入目标，例如「打开执事堂一条采集事件的详情」。左侧可选择常用任务、查看流程和历史结果。右下角可选择当前模型提供方支持的模型。
6. 右侧连接检测和实时预览沿用 MXU 的原有操作。原有脚本在「常规任务」中运行。

重复失败时，工作台会在本机诊断。识别及拦截证据、源码位置和离线测试结果存到
`cache/ai_radar/last-diagnosis.json`。源码和诊断记录仅在本机读取。通过离线测试的识别修复在下次运行加载。

环境准备检测原生 DLL、WebView2 和项目专用 Python。缺少组件才联网下载：
微软官方 VC++ / WebView2、python.org Python 3.12.10 嵌入版、
bootstrap.pypa.io pip，以及 PyPI 上的 requirements.txt 依赖。
Python 只放在本目录 .runtime，不修改系统 PATH，不依赖作者的 .venv。
VC++ 安装可能出现 Windows 管理员授权提示；若要求重启，请重启后再运行准备脚本。
下载失败会显示错误，恢复联网后可重新运行；保留正常证书校验。
以后直接打开 EXE。环境异常时重新运行环境准备脚本，已满足时不重复下载。
requirements.txt 只负责 Python 包；pip 不会安装 VC++、WebView2 或前台的 maafw/ 文件。
前台的 Agent 固定使用 .runtime/python/python.exe；安装到系统 Python 或 .venv 无效。
环境检查包含任务入口、框架/控制器/Agent DLL、资源加载以及 Worker 和 Agent 启动。

请勿单独移动 EXE，勿在 ZIP 内直接运行。不要放在网络共享、只读目录或过深目录；
建议解压路径小于 80 个字符。微信与游戏需自行准备登录。
日志在 debug/；运行后的 config、cache、debug 为本机数据，重新分发前应排除。
组织策略禁止 PowerShell 或阻止下载时请联系管理员；脚本不修改全局执行策略。

组件来源：
- MXU 2.4.5：https://github.com/MistEO/MXU/tree/v2.4.5 （AGPL-3.0）
- MaaFramework 5.14.3：https://github.com/MaaXYZ/MaaFramework/tree/v5.14.3
- 许可证见 licenses/ 与 maafw/MaaAgentBinary/LICENSE，转发时保留。

预设定义位于 resource/ai_presets.json。需要更新时，请使用 AI 版发行包。
定制 MXU 补丁及构建说明位于 mxu-source/tools/。
