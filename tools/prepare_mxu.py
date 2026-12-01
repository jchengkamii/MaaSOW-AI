"""Build the MaaSOW AI frontend from pinned upstream MXU source."""
from pathlib import Path
import argparse
import json
import shutil
import subprocess

MXU_REVISION = "115fcb39d75718f8bd53e76511322660b8af00ec"  # v2.4.5
ROOT = Path(__file__).resolve().parents[1]


def prepare(source: Path) -> None:
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    if revision != MXU_REVISION:
        raise ValueError(f"Expected MXU {MXU_REVISION}, got {revision}")

    def replace(relative: str, old: str, new: str) -> None:
        path = source / relative
        text = path.read_text(encoding="utf-8-sig")
        if new in text:
            return
        if text.count(old) != 1:
            raise ValueError(f"Unexpected upstream content: {relative}: {old[:80]}")
        path.write_text(text.replace(old, new), encoding="utf-8")

    # Match the Codex desktop system font stack across the client.
    replace(
        "src/index.css",
        (
            "font-family:\n"
            "    'Segoe UI',\n"
            "    -apple-system,\n"
            "    BlinkMacSystemFont,\n"
            "    'Roboto',\n"
            "    'Oxygen',\n"
            "    'Ubuntu',\n"
            "    sans-serif;"
        ),
        (
            "font-family:\n"
            "    -apple-system-body, ui-sans-serif, -apple-system, system-ui, 'Segoe UI',\n"
            "    'Helvetica', 'Apple Color Emoji', 'Arial', sans-serif, 'Segoe UI Emoji',\n"
            "    'Segoe UI Symbol';"
        ),
    )
    for relative in ("package.json", "src-tauri/tauri.conf.json"):
        path = source / relative
        config = json.loads(path.read_text(encoding="utf-8"))
        config["version"] = "2.4.5"
        if relative.startswith("src-tauri/"):
            config["productName"] = "九霄小助手 AI"
            config["identifier"] = "com.maasow.ai"
        path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    replace("src-tauri/Cargo.toml", 'version = "0.1.0"', 'version = "2.4.5"')

    # The interface icon is loaded at runtime; the executable needs build-time icons too.
    for extension in ("png", "ico"):
        shutil.copyfile(ROOT / f"resource/app_icon.{extension}",
                        source / f"src-tauri/icons/icon.{extension}")

    for name in ("mainRelease.ts", "mainUpdate.ts", "mainRelease.test.mjs"):
        shutil.copyfile(ROOT / "tools/mxu" / name, source / "src/services" / name)
    shutil.copyfile(ROOT / "tools/mxu/UpdateSection.tsx", source / "src/components/settings/UpdateSection.tsx")
    replace("src/services/updateService.ts", "// MirrorChyan 更新检查服务",
            "import { useAiAutomation } from './aiAutomation';\n"
            "import { checkMainUpdate } from './mainUpdate';\n// MirrorChyan 更新检查服务")
    replace("src/services/updateService.ts",
            "  const { githubUrl, cdk, channel, githubPat, projectName, proxyUrl, ...checkOptions } = options;",
            "  if (options.githubUrl && !options.resourceId) return checkMainUpdate(options);\n\n"
            "  const { githubUrl, cdk, channel, githubPat, projectName, proxyUrl, ...checkOptions } = options;")
    replace("src/services/updateService.ts", "  isInstalling = true;",
            "  if (useAiAutomation.getState().active || useAppStore.getState().instances.some((instance) => instance.isRunning)) {\n"
            "    throw new Error('请等待所有任务结束后再安装更新');\n  }\n  isInstalling = true;")
    # Use a separate import, keeping the upstream import blocks intact.
    path = source / "src/App.tsx"
    text = path.read_text(encoding="utf-8")
    if "import { autoUpdateEnabled }" not in text:
        path.write_text("import { autoUpdateEnabled } from '@/services/mainRelease';\n" + text, encoding="utf-8")
    replace("src/App.tsx", "if (result.interface.mirrorchyan_rid && result.interface.version)",
            "if (result.interface.github && result.interface.version && autoUpdateEnabled())")
    replace("src/App.tsx", "resourceId: result.interface.mirrorchyan_rid,", "resourceId: '',")
    replace("src/components/SettingsPage.tsx", "if (projectInterface?.mirrorchyan_rid)", "if (projectInterface?.github)")
    replace("src/components/SettingsPage.tsx", "[projectInterface?.mirrorchyan_rid, settingsSections.length]",
            "[projectInterface?.github, settingsSections.length]")
    replace("src/services/maaService.ts", "const log = loggers.maa;",
            "async function ensureTaskStartAllowed() {\n"
            "  const { useAppStore } = await import('@/stores/appStore');\n"
            "  if (useAppStore.getState().installStatus === 'installing') {\n"
            "    throw new Error('正在安装更新，请等待重启后再运行任务');\n"
            "  }\n}\n\nconst log = loggers.maa;")
    replace("src/services/maaService.ts", "    log.info(\n      '运行任务, 实例:',",
            "    await ensureTaskStartAllowed();\n    log.info(\n      '运行任务, 实例:',")
    replace("src/services/maaService.ts", "    log.info('启动任务, 实例:', instanceId, ', 任务数:', tasks.length, ', cwd:', cwd || '.');",
            "    await ensureTaskStartAllowed();\n    log.info('启动任务, 实例:', instanceId, ', 任务数:', tasks.length, ', cwd:', cwd || '.');")
    replace("src-tauri/src/commands/update.rs",
            '    info!("apply_full_update called");',
            '    if std::path::Path::new(&target_dir).join(".git").exists() {\n'
            '        return Err("开发目录禁止覆盖更新，请在独立发行目录使用自动更新".to_string());\n'
            '    }\n    info!("apply_full_update called");')
    replace("src-tauri/src/commands/download.rs",
            '    let url = format!("https://api.github.com/repos/{}/{}/releases", owner, repo);',
            '    let suffix = if target_version == "latest" { "/latest" } else { "" };\n'
            '    let url = format!("https://api.github.com/repos/{}/{}/releases{}", owner, repo, suffix);')
    replace("src-tauri/src/commands/download.rs", "    let releases: Vec<GitHubRelease> = response",
            '    if target_version == "latest" {\n'
            '        return response.json::<GitHubRelease>().await.map(Some)\n'
            '            .map_err(|e| format!("解析 GitHub 更新失败: {}", e));\n'
            '    }\n\n    let releases: Vec<GitHubRelease> = response')


    custom_files = {
        "AiAutomation.tsx": "src/components/AiAutomation.tsx",
        "aiAutomation.ts": "src/services/aiAutomation.ts",
        "aiTranslations.ts": "src/i18n/locales/aiTranslations.ts",
        "ai_automation.rs": "src-tauri/src/commands/ai_automation.rs",
    }
    for name, relative in custom_files.items():
        shutil.copyfile(ROOT / "tools/mxu" / name, source / relative)

    replace("src/i18n/index.ts", "import zhCN from './locales/zh-CN';",
            "import { aiEnUS, aiZhCN } from './locales/aiTranslations';\n"
            "import zhCN from './locales/zh-CN';")
    replace("src/i18n/index.ts", "'zh-CN': { translation: zhCN },",
            "'zh-CN': { translation: { ...zhCN, ai: aiZhCN } },")
    replace("src/i18n/index.ts", "'en-US': { translation: enUS },",
            "'en-US': { translation: { ...enUS, ai: aiEnUS } },")
    replace("src/components/SettingsPage.tsx", "import { OptionEditor } from './OptionEditor';",
            "import { OptionEditor } from './OptionEditor';\n"
            "import { isTauri } from '@tauri-apps/api/core';\n"
            "import { AiSettingsSection } from './AiAutomation';")
    replace("src/components/SettingsPage.tsx",
            "    items.push({ id: 'general', icon: Settings2, labelKey: 'settings.general' });",
            "    items.push({ id: 'general', icon: Settings2, labelKey: 'settings.general' });\n"
            "    if (isTauri()) items.push({ id: 'ai', icon: Key, labelKey: 'ai.settingsTitle' });")
    replace("src/components/SettingsPage.tsx", "            <GeneralSection />",
            "            <GeneralSection />\n            <AiSettingsSection />")
    app = source / "src/App.tsx"
    text = app.read_text(encoding="utf-8")
    old_panel = "import { AiTaskPanel } from '@/components/AiAutomation';\n"
    if old_panel in text:
        app.write_text(text.replace(old_panel, "").replace("              <AiTaskPanel />\n", ""), encoding="utf-8")
    replace("src/App.tsx", "import { autoUpdateEnabled } from '@/services/mainRelease';",
            "import { autoUpdateEnabled } from '@/services/mainRelease';\n"
            "import { AiWorkspace } from '@/components/AiAutomation';")
    for add_panel, toolbar, props in (
        ("{/* 添加任务面板 */}", "{/* 工具栏（任务列表下方） */}", " compact"),
        ("{/* 添加任务面板 - 使用 grid 动画实现平滑展开/折叠 */}", "{/* 底部工具栏 */}", ""),
    ):
        replace("src/App.tsx",
                f"              <TaskList />\n\n              {add_panel}",
                f"              <AiWorkspace{props}>\n              <TaskList />\n\n              {add_panel}")
        end = (
            f"              {toolbar}\n"
            "              <Toolbar\n"
            "                showAddPanel={showAddTaskPanel}\n"
            "                onToggleAddPanel={() => setShowAddTaskPanel(!showAddTaskPanel)}\n"
            "              />"
        )
        replace("src/App.tsx", end, end + "\n              </AiWorkspace>")
    replace("src/components/Toolbar.tsx",
            "    const handleStartTasks = async (evt: Event) => {\n      if (hotkeyStartingRef.current) return;",
            "    const handleStartTasks = async (evt: Event) => {\n"
            "      if (hotkeyStartingRef.current || useAiAutomation.getState().active) return;")
    replace("src/components/Toolbar.tsx",
            "    const handleStopTasks = async (evt: Event) => {\n      const storeState = useAppStore.getState();",
            "    const handleStopTasks = async (evt: Event) => {\n"
            "      const ai = useAiAutomation.getState();\n"
            "      if (ai.active && ai.active !== 'probe') {\n"
            "        await ai.stop();\n        return;\n      }\n"
            "      const storeState = useAppStore.getState();")
    replace("src/components/Toolbar.tsx", "import { useAppStore",
            "import { useAiAutomation } from '@/services/aiAutomation';\nimport { useAppStore")
    replace("src-tauri/src/commands/mod.rs", "pub mod app_config;",
            "pub mod ai_automation;\npub mod app_config;")
    replace("src-tauri/src/lib.rs", "        .invoke_handler(tauri::generate_handler![",
            "        .invoke_handler(tauri::generate_handler![\n"
            "            commands::ai_automation::ai_get_settings,\n"
            "            commands::ai_automation::ai_save_settings,\n"
            "            commands::ai_automation::ai_run_session,\n"
            "            commands::ai_automation::ai_cancel_session,")
    replace(
        "src-tauri/src/lib.rs",
        "            commands::ai_automation::ai_cancel_session,",
        "            commands::ai_automation::ai_cancel_session,            commands::ai_automation::ai_send_followup,",
    )
    replace(
        "src-tauri/src/lib.rs",
        "            commands::ai_automation::ai_cancel_session,            commands::ai_automation::ai_send_followup,",
        "            commands::ai_automation::ai_cancel_session,            commands::ai_automation::ai_send_followup,            commands::ai_automation::ai_cancel_session,            commands::ai_automation::ai_get_usage,",
    )
    replace("src-tauri/src/lib.rs", "                commands::telemetry::on_app_exit();",
            "                commands::ai_automation::stop_before_exit();\n"
            "                commands::telemetry::on_app_exit();")
    replace("src-tauri/src/commands/maa_agent.rs", '    info!("start_tasks_impl called");',
            '    let _automation = super::ai_automation::begin_normal_run()?;\n'
            '    info!("start_tasks_impl called");')
    replace("src-tauri/src/commands/maa_core.rs",
            "    selected_task_id: Option<&str>,\n) -> Result<i64, String> {\n    let mut instances",
            "    selected_task_id: Option<&str>,\n) -> Result<i64, String> {\n"
            "    let _automation = super::ai_automation::begin_normal_run()?;\n    let mut instances")
    replace("src-tauri/src/commands/maa_core.rs",
            "pub fn post_click_impl(state: &MaaState, instance_id: &str, x: i32, y: i32) -> Result<i64, String> {",
            "pub fn post_click_impl(state: &MaaState, instance_id: &str, x: i32, y: i32) -> Result<i64, String> {\n"
            "    let _automation = super::ai_automation::begin_normal_run()?;")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    prepare(parser.parse_args().source.resolve())

