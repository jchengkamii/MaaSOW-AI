# 构建九霄小助手 AI

本项目通过固定版本的定制 MXU 构建独立 AI 客户端。发行内容使用完整的 AI 版 Windows ZIP。
包含项目源码的 ZIP 仅在本机生成。GitHub Actions 的主分支流程只运行测试。

## 重建定制 EXE

需要 Windows x64、Visual Studio C++ 工具、Windows 10/11 SDK、Rust stable、Node 22、pnpm 10.28.0、Python。
也可以运行 GitHub Actions 的 `Build customized MXU`，下载生成的 EXE 并改名为 `九霄小助手AI.exe`。

```powershell
git clone --depth 1 --branch v2.4.5 https://github.com/MistEO/MXU.git build/mxu-reference
python tools/prepare_mxu.py build/mxu-reference
pnpm --dir build/mxu-reference install --frozen-lockfile
node --experimental-strip-types --test build/mxu-reference/src/services/mainRelease.test.mjs
Set-Location build/mxu-reference
pnpm tauri build --no-bundle
```

产物为 `build/mxu-reference/src-tauri/target/release/mxu.exe`。
构建脚本锁定上游 commit，遇到不匹配版本会拒绝打补丁。
定制代码在 `tools/mxu/`，对上游的适配在 `tools/prepare_mxu.py`。
将生成的 EXE 复制到项目根目录并命名为 `九霄小助手AI.exe`，运行
`python tools/build_distribution.py --version 0.1.0` 生成完整包。
ZIP 根目录直接包含 `interface.json`，不要额外套一层文件夹。

## 源码与许可证

MXU 基于 AGPL-3.0，许可证见 `licenses/MXU-LICENSE.txt`。
上游源码：https://github.com/MistEO/MXU/tree/115fcb39d75718f8bd53e76511322660b8af00ec
AI 版修改在随包附带的 `mxu-source/tools/`。
分发定制 EXE 时请保留许可证与上述对应源码信息。
