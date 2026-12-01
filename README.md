# 九霄小助手 AI

基于 MaaFramework 和 MXU，用于微信小游戏“九霄仙府”的自动化测试。

## 使用

支持 Windows 10 1809 及以上的 Windows 10/11 x64。

1. clone 仓库或完整解压发行包。
2. 首次运行“使用前环境准备.bat”，保持联网，等待提示 `Environment ready`。
3. 登录微信并打开“九霄仙府”，启动“九霄小助手AI.exe”。
4. 在客户端设置的「大模型」页填写 API 地址、模型名和 API Key，测试连接。
5. 在「AI 工作台」底部直接输入任务目标，例如「打开执事堂一条采集事件的详情」。也可以从左侧选择一条常用任务，按需调整参数后发送。右下角可从当前提供方支持的模型中选择本次使用的模型。
6. 在左侧「执行历史」查看本机最近的运行经过和结果。右侧原有连接检测和实时预览可继续使用。需要启动原有脚本时，切换到「常规任务」。

以后直接打开 EXE 即可；环境异常时重新运行环境准备脚本。请勿单独移动 EXE。
也可以双击“启动自动化前台.bat”，它会先检查并准备环境，通过后打开前台。

`requirements.txt` 只声明 Python 包。完整运行还需要 Python 3.12 x64、
VC++ x64 运行库、WebView2 Runtime，以及完整发行包中的 `maafw/`、资源和 EXE。
“使用前环境准备.bat”负责准备这些外部运行环境并检查任务和 Agent；
不需要另装系统 Python。VC++ 与 WebView2 的官方说明见
[微软 VC++ 文档](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist)
和 [WebView2 部署文档](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution)。

## 目录结构

| 位置 | 内容 |
| --- | --- |
| 项目根目录 | `九霄小助手AI.exe`、环境准备和启动脚本、客户端 `interface.json` |
| `tools/mxu/`、`tools/prepare_mxu.py` | MXU 定制源码及可重复构建的补丁入口 |
| `agent/` | Python 执行器、任务调度和游戏操作 |
| `agent/ai/` | 模型接入、预设加载、AI 决策循环和 Maa 后台操作 |
| `agent/custom/action/onboarding/` | 新手引导、宗门修复和大世界完成判定，知识库位于 `resource/knowledge/` |
| `agent/custom/action/ai_radar/` | 执事堂雷达事件识别、妖兽派遣和流程重放 |
| `agent/ai_radar.py` | 已安装 MXU 客户端使用的兼容启动入口 |
| `resource/` | Maa Pipeline、图像、任务清单和 AI 常用任务。任务界面清单由 `generate_interface.py` 生成 |
| `maafw/`、`licenses/` | 随发行包提供的框架运行库和许可证 |
| `tests/`、`.github/workflows/` | 项目回归与构建流程 |
| `_Mac/` | 既有 macOS 兼容目录，Windows AI 发行包由根目录构建 |
| `build/` | 生成的 MXU 工程、Cargo 缓存和构建诊断 |
| `dist/`、`dist/archive/` | 当前发行包、上一版回退包及更早归档 |
| `.runtime/`、`config/`、`cache/`、`debug/` | 本机运行环境、设置、任务记录和日志 |

## 开发

使用 Python 3.12：

```powershell
py -3.12 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
& .\.venv\Scripts\python.exe .\generate_interface.py
& .\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

`.venv` 用于开发和测试；前台按 `interface.json` 使用 `.runtime/python/python.exe`。
只在 `.venv` 或系统 Python 中运行 `pip install -r requirements.txt` 不会准备前台的 Agent 环境。
需要打开前台时仍请运行环境准备或启动 BAT。

工程约定见 [AGENTS.md](AGENTS.md)，第三方许可证见 [licenses/](licenses/)。

## 大模型设置

在「大模型设置」选择提供方，客户端会预填官方 API 地址和推荐模型。

| 提供方 | 模型 | API 地址 |
| --- | --- | --- |
| OpenAI | `gpt-6.2-sol`、`gpt-5.4-mini` | `https://api.openai.com/v1` |
| DeepSeek | `deepseek-flash` | `https://api.deepseek.com` |
| Google Gemini | `gemini-3.6-flash` | `https://generativelanguage.googleapis.com/v1beta/openai` |
| 通义千问 | `qwen3.8-flash` | `https://dashscope.aliyuncs.com/compatible-mode/v1` 或 `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` |
| Claude | `claude-sonnet-4-6` | `https://api.anthropic.com/v1` |

使用与选定提供方和地区对应的 API Key，保存后点击「测试连接」。
联调累计上限为 15 美元。切换提供方时仍使用同一个本机账本。

## 自然语言任务和内置预设

输入「从当前新手进度跑到解锁大世界」会加载 [GM15 新手知识](resource/knowledge/newcomer-world.json)。Agent 会按当前画面接续新手关、城建和章节领奖。配表中的执事堂 1 级是解锁线索，完成时还需从主城进入可操作的大世界地图并复核野外画面。

模型根据当前游戏画面选择下一步。预设缺失或入口识别失败时，模型可以换入口、查看细节并重新核对画面。完成后用新画面复核，保存最近一次成功的步骤，供同一目标再次执行时参考。派遣需要已校验的游戏操作能力。

直接选择「执事堂：清理妖兽一条」，或输入「完成 1 次执事堂事件」，会运行本地雷达流程。该流程用 Maa 识别并复核原事件，模型调用次数为 0。

重复失败时，工作台会调用本机诊断。报告在 `cache/ai_radar/last-diagnosis.json`，包括相关 OCR 或模板识别框、拦截规则和源码位置。源码和诊断记录仅在本机读取，不进入模型 API 请求，也没有上传配置。

有明确失败样本时，本机可以修复已确认的导航文字图块变化、雷达标记偏移和「前往」按钮位置阈值。先在临时目录重放证据、离线运行项目 Python 测试，全部通过后才应用。当前游戏任务停在原处，下次运行加载修复。

| 预设 | 完成依据 |
| --- | --- |
| 执事堂：清理妖兽一条 | 核验同一事件完成，再保存用于重放的步骤 |
| 玲儿降妖：完成一次集结 | 按设置次数确认原队列返回空闲 |
| 伏虎镇伥：清理一次小怪 | 确认队伍进入返回状态，或活动图标确认消失 |
| 祥瑞聚宝：派遣灵貅一次 | 按设置次数确认目标队伍出发 |
| 启动准备：关闭弹窗并回到内城 | 识别完整内城的两个场景特征 |

每个预设的前置条件、默认参数、步骤、完成判据和异常处理见
[预设清单](resource/ai_presets.json)。使用者可以把符合条件的任务逐个发送，
执行结果在同一对话中显示。仙盟互助次数、每日任务领奖与活跃宝箱需要补齐独立的界面验收。

## 构建和分发

AI 版使用项目目录内的 Python 和独立的客户端标识。API Key 保存于 Windows 凭据管理器。
客户端联调累计预算写入本地 `cache/ai_radar/budget.sqlite3`，发行包排除运行状态、调试图与凭据。

使用固定版本构建 MXU，见 [构建说明](tools/AUTO_UPDATE.md) 的「重建定制 EXE」一节。
将生成的 EXE 命名为 `九霄小助手AI.exe` 并放在项目根目录，
再运行 `python tools/build_distribution.py --version 0.3.1` 生成 AI 版 Windows 发行包。
