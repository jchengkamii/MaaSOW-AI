use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Write};
use std::process::{Child, Command, Stdio};
use std::sync::{mpsc, Arc, Mutex};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};
use tauri::{ipc::Channel, State};

use super::MaaState;

const DEFAULT_URL: &str = "https://api.openai.com/v1";
const DEFAULT_MODEL: &str = "gpt-6.2-sol";
const DEEPSEEK_URL: &str = "https://api.deepseek.com";
const GEMINI_URL: &str = "https://generativelanguage.googleapis.com/v1beta/openai";
const QWEN_URL: &str = "https://dashscope.aliyuncs.com/compatible-mode/v1";
const QWEN_INTL_URL: &str = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1";
const CLAUDE_URL: &str = "https://api.anthropic.com/v1";
const MAX_USD: f64 = 15.0;
const CANCEL_GRACE: Duration = Duration::from_secs(8);

#[derive(Deserialize, Serialize)]
struct Settings {
    base_url: String,
    model: String,
    api_key: String,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            base_url: DEFAULT_URL.into(),
            model: DEFAULT_MODEL.into(),
            api_key: String::new(),
        }
    }
}

#[derive(Serialize)]
pub struct PublicSettings {
    base_url: String,
    model: String,
    has_key: bool,
}

impl From<&Settings> for PublicSettings {
    fn from(settings: &Settings) -> Self {
        Self {
            base_url: settings.base_url.clone(),
            model: settings.model.clone(),
            has_key: !settings.api_key.is_empty(),
        }
    }
}

#[cfg(windows)]
mod credentials {
    use super::Settings;
    use std::ffi::c_void;
    use std::ptr;
    use std::slice;

    const NAME: &str = "MaaSOW-AI/OpenAI";
    const CRED_TYPE_GENERIC: u32 = 1;
    const CRED_PERSIST_LOCAL_MACHINE: u32 = 2;
    const ERROR_NOT_FOUND: i32 = 1168;
    const MAX_BLOB: usize = 2560;

    #[repr(C)]
    struct Credential {
        flags: u32,
        kind: u32,
        target_name: *mut u16,
        comment: *mut u16,
        last_written: [u32; 2],
        blob_size: u32,
        blob: *mut u8,
        persist: u32,
        attribute_count: u32,
        attributes: *mut c_void,
        target_alias: *mut u16,
        user_name: *mut u16,
    }

    #[link(name = "Advapi32")]
    extern "system" {
        fn CredReadW(name: *const u16, kind: u32, flags: u32, result: *mut *mut Credential) -> i32;
        fn CredWriteW(credential: *const Credential, flags: u32) -> i32;
        fn CredFree(buffer: *mut c_void);
    }

    pub(super) fn read() -> Result<Settings, String> {
        let name: Vec<u16> = NAME.encode_utf16().chain([0]).collect();
        let mut credential = ptr::null_mut::<Credential>();
        // CredReadW allocates the credential and its blob as one block.
        if unsafe { CredReadW(name.as_ptr(), CRED_TYPE_GENERIC, 0, &mut credential) } == 0 {
            if std::io::Error::last_os_error().raw_os_error() == Some(ERROR_NOT_FOUND) {
                return Ok(Settings::default());
            }
            return Err("credentialRead".into());
        }
        if credential.is_null() {
            return Err("credentialRead".into());
        }
        unsafe {
            let value = &*credential;
            let parsed = if value.blob.is_null() || !(1..=MAX_BLOB).contains(&(value.blob_size as usize)) {
                Err("credentialRead".into())
            } else {
                serde_json::from_slice(slice::from_raw_parts(value.blob, value.blob_size as usize))
                    .map_err(|_| "credentialRead".into())
            };
            CredFree(credential.cast());
            parsed
        }
    }

    pub(super) fn write(settings: &Settings) -> Result<(), String> {
        let mut name: Vec<u16> = NAME.encode_utf16().chain([0]).collect();
        let mut user: Vec<u16> = "MaaSOW-AI".encode_utf16().chain([0]).collect();
        let mut blob = serde_json::to_vec(settings).map_err(|_| "credentialWrite")?;
        if blob.len() > MAX_BLOB {
            return Err("credentialTooLong".into());
        }
        let credential = Credential {
            flags: 0,
            kind: CRED_TYPE_GENERIC,
            target_name: name.as_mut_ptr(),
            comment: ptr::null_mut(),
            last_written: [0; 2],
            blob_size: blob.len() as u32,
            blob: blob.as_mut_ptr(),
            persist: CRED_PERSIST_LOCAL_MACHINE,
            attribute_count: 0,
            attributes: ptr::null_mut(),
            target_alias: ptr::null_mut(),
            user_name: user.as_mut_ptr(),
        };
        // Windows reads both UTF-16 names and the credential blob before returning.
        if unsafe { CredWriteW(&credential, 0) } == 0 {
            return Err("credentialWrite".into());
        }
        Ok(())
    }
}

#[cfg(not(windows))]
mod credentials {
    use super::Settings;

    pub(super) fn read() -> Result<Settings, String> {
        Err("windowsOnly".into())
    }

    pub(super) fn write(_: &Settings) -> Result<(), String> {
        Err("windowsOnly".into())
    }
}

#[tauri::command]
pub fn ai_get_settings() -> Result<PublicSettings, String> {
    Ok(PublicSettings::from(&credentials::read()?))
}

fn official_endpoint(input: &str) -> Option<&'static str> {
    match input.trim().trim_end_matches('/') {
        DEFAULT_URL => Some(DEFAULT_URL),
        DEEPSEEK_URL | "https://api.deepseek.com/v1" => Some(DEEPSEEK_URL),
        GEMINI_URL => Some(GEMINI_URL),
        QWEN_URL => Some(QWEN_URL),
        QWEN_INTL_URL => Some(QWEN_INTL_URL),
        CLAUDE_URL => Some(CLAUDE_URL),
        _ => None,
    }
}

fn update_settings(
    mut settings: Settings,
    base_url: &str,
    model: &str,
    api_key: Option<&str>,
    clear_key: bool,
) -> Result<Settings, String> {
    let endpoint = official_endpoint(base_url).ok_or("invalidEndpoint")?;
    let model = model.trim();
    if model.is_empty() || model.len() > 128 {
        return Err("invalidModel".into());
    }
    if clear_key || official_endpoint(&settings.base_url) != Some(endpoint) {
        settings.api_key.clear();
    }
    if let Some(new_key) = api_key.filter(|_| !clear_key) {
        let new_key = new_key.trim();
        if new_key.is_empty() || new_key.len() > 512 {
            return Err("invalidKey".into());
        }
        settings.api_key = new_key.into();
    }
    settings.base_url = endpoint.into();
    settings.model = model.into();
    Ok(settings)
}

#[tauri::command]
pub fn ai_save_settings(
    base_url: String,
    model: String,
    api_key: Option<String>,
    clear_key: bool,
) -> Result<PublicSettings, String> {
    let settings = update_settings(
        credentials::read()?,
        &base_url,
        &model,
        api_key.as_deref(),
        clear_key,
    )?;
    credentials::write(&settings)?;
    Ok(PublicSettings::from(&settings))
}

struct SteeringState {
    ready: bool,
    remaining_bytes: usize,
    queued: Vec<Value>,
}

struct Session {
    run_id: Option<String>,
    steering: Mutex<SteeringState>,
    uses_window: bool,
    cancelled: AtomicBool,
}

struct Activity {
    current: Option<Arc<Session>>,
    normal_submissions: usize,
}

static ACTIVITY: Mutex<Activity> = Mutex::new(Activity {
    current: None,
    normal_submissions: 0,
});

pub(crate) struct NormalRunGuard;

impl Drop for NormalRunGuard {
    fn drop(&mut self) {
        if let Ok(mut activity) = ACTIVITY.lock() {
            activity.normal_submissions -= 1;
        }
    }
}

pub(crate) fn begin_normal_run() -> Result<NormalRunGuard, String> {
    let mut activity = ACTIVITY.lock().map_err(|_| "activityLock")?;
    if activity.current.as_ref().is_some_and(|session| session.uses_window) {
        return Err("AI 任务正在使用游戏窗口，请等待结束或停止任务。".into());
    }
    activity.normal_submissions += 1;
    Ok(NormalRunGuard)
}

struct SessionGuard(Arc<Session>);

impl Drop for SessionGuard {
    fn drop(&mut self) {
        if let Ok(mut activity) = ACTIVITY.lock() {
            activity.current = None;
        }
    }
}

fn begin_session(
    state: &MaaState,
    uses_window: bool,
    run_id: Option<String>,
    steering_bytes: usize,
) -> Result<SessionGuard, String> {
    let mut activity = ACTIVITY.lock().map_err(|_| "activityLock")?;
    if activity.current.is_some() {
        return Err("aiBusy".into());
    }
    if uses_window {
        let instances = state.instances.lock().map_err(|_| "activityLock")?;
        if activity.normal_submissions > 0
            || instances.values().any(|instance| {
                instance.stop_in_progress || instance.tasker.as_ref().is_some_and(|tasker| tasker.running())
            })
        {
            return Err("maaBusy".into());
        }
    }
    let session = Arc::new(Session {
        uses_window,
        cancelled: AtomicBool::new(false),
        run_id,
        steering: Mutex::new(SteeringState {
            ready: false,
            remaining_bytes: steering_bytes,
            queued: Vec::new(),
        }),
    });
    activity.current = Some(session.clone());
    Ok(SessionGuard(session))
}

#[tauri::command]
pub fn ai_cancel_session(run_id: Option<String>) -> Result<(), String> {
    cancel_session(run_id.as_deref())
}

fn cancel_session(run_id: Option<&str>) -> Result<(), String> {
    let activity = ACTIVITY.lock().map_err(|_| "activityLock")?;
    let session = activity.current.as_ref().ok_or("aiNotRunning")?;
    if run_id.is_some() && session.run_id.as_deref() != run_id {
        return Err("aiNotRunning".into());
    }
    session.cancelled.store(true, Ordering::Release);
    Ok(())
}

#[tauri::command]
pub fn ai_send_followup(run_id: String, id: String, text: String) -> Result<(), String> {
    let text = text.trim();
    if text.is_empty() || text.chars().count() > 800 || id.is_empty() || id.len() > 64 {
        return Err("followUpInvalid".into());
    }
    let activity = ACTIVITY.lock().map_err(|_| "activityLock")?;
    let session = activity.current.as_ref().ok_or("followUpUnavailable")?;
    if session.run_id.as_deref() != Some(run_id.as_str())
        || session.cancelled.load(Ordering::Acquire)
    {
        return Err("followUpUnavailable".into());
    }
    let mut steering = session.steering.lock().map_err(|_| "activityLock")?;
    if !steering.ready {
        return Err("followUpUnavailable".into());
    }
    let bytes = serde_json::to_vec(text).map_err(|_| "followUpInvalid")?.len() + 2;
    if bytes > steering.remaining_bytes {
        return Err("followUpLimit".into());
    }
    steering.remaining_bytes -= bytes;
    steering.queued.push(json!({"type": "followup", "id": id, "text": text}));
    Ok(())
}

pub(crate) fn stop_before_exit() {
    let _ = cancel_session(None);
    let deadline = Instant::now() + CANCEL_GRACE + Duration::from_secs(1);
    while Instant::now() < deadline {
        if !ACTIVITY.lock().is_ok_and(|activity| activity.current.is_some()) {
            break;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}

struct Worker(Child);

impl Drop for Worker {
    fn drop(&mut self) {
        if !matches!(self.0.try_wait(), Ok(Some(_))) {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }
}

fn remove_key(value: &mut Value, key: &str) {
    if key.is_empty() {
        return;
    }
    match value {
        Value::String(text) => *text = text.replace(key, "[redacted]"),
        Value::Array(values) => values.iter_mut().for_each(|value| remove_key(value, key)),
        Value::Object(map) => map.values_mut().for_each(|value| remove_key(value, key)),
        _ => {}
    }
}

#[derive(Deserialize, Serialize)]
pub struct TaskContext {
    goal: String,
    status: TaskStatus,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum TaskStatus {
    Completed,
    Failed,
    Cancelled,
    Interrupted,
}

fn project_python(module: &str) -> Result<Command, String> {
    let folder = super::utils::get_exe_directory().map_err(|_| "workerMissing")?;
    let python = folder.join(".runtime/python/python.exe");
    if !python.is_file() {
        return Err("workerMissing".into());
    }

    let mut command = Command::new(python);
    command
        .args(["-X", "utf8", "-u", "-m", module])
        .current_dir(folder)
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    Ok(command)
}

#[tauri::command]
pub async fn ai_get_usage() -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(|| {
        let output = project_python("agent.ai.usage")?
            .stdin(Stdio::null())
            .output()
            .map_err(|_| "usageFailed")?;
        if !output.status.success() {
            return Err("usageFailed".into());
        }
        serde_json::from_slice(&output.stdout).map_err(|_| "usageFailed".into())
    })
    .await
    .map_err(|_| "usageFailed")?
}

fn worker_loop(
    session: SessionGuard,
    mode: &str,
    goal: Option<String>,
    preset_id: Option<String>,
    options: Option<serde_json::Map<String, Value>>,
    budget_usd: Option<f64>,
    settings: Settings,
    output: Channel<Value>,
    conversation: Vec<TaskContext>,
) -> Result<Value, String> {
    if session.0.cancelled.load(Ordering::Acquire) {
        return Ok(cancelled_result());
    }

    let mut command = project_python("agent.ai_radar")?;
    let folder = command.get_current_dir().ok_or("workerMissing")?;
    let has_runner = folder.join("agent/ai_radar/__main__.py").is_file()
        || folder.join("agent/ai_radar.py").is_file();
    if !has_runner {
        return Err("workerMissing".into());
    }
    command.stdin(Stdio::piped()).stdout(Stdio::piped());
    let mut worker = Worker(command.spawn().map_err(|_| "workerStart")?);
    let mut stdin = worker.0.stdin.take().ok_or("workerStart")?;
    let stdout = worker.0.stdout.take().ok_or("workerStart")?;
    let mut request = json!({
        "mode": mode,
        "base_url": settings.base_url,
        "model": settings.model,
        "api_key": settings.api_key,
        "budget_usd": budget_usd,
    });
    if let Some(goal) = goal {
        request["goal"] = json!(goal);
    }
    if let Some(preset_id) = preset_id {
        request["preset_id"] = json!(preset_id);
    }
    if let Some(options) = options {
        request["options"] = json!(options);
    }
    if !conversation.is_empty() {
        request["conversation"] = json!(conversation);
    }
    serde_json::to_writer(&mut stdin, &request).map_err(|_| "workerInput")?;
    stdin.write_all(b"\n").map_err(|_| "workerInput")?;
    stdin.flush().map_err(|_| "workerInput")?;
    drop(request);

    let (tx, rx) = mpsc::sync_channel::<Value>(16);
    std::thread::spawn(move || {
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            let Ok(event) = serde_json::from_str::<Value>(&line) else { continue };
            if tx.send(event).is_err() {
                break;
            }
        }
    });

    let started = Instant::now();
    let limit = match mode {
        "presets" => Duration::from_secs(20),
        "probe" => Duration::from_secs(60),
        _ => Duration::from_secs(900),
    };
    let mut cancellation = None;
    let mut result = None;
    loop {
        if cancellation.is_none()
            && (session.0.cancelled.load(Ordering::Acquire) || started.elapsed() >= limit)
        {
            let _ = stdin.write_all(b"{\"type\":\"cancel\"}\n").and_then(|_| stdin.flush());
            cancellation = Some(Instant::now());
        }
        if cancellation.is_some_and(|requested: Instant| requested.elapsed() >= CANCEL_GRACE) {
            return Ok(cancelled_result());
        }
        if cancellation.is_none() && mode == "run" {
            let queued = {
                let mut steering = session.0.steering.lock().map_err(|_| "activityLock")?;
                std::mem::take(&mut steering.queued)
            };
            // The worker may finish while a follow-up is queued. Its result still takes priority.
            for followup in queued {
                if session.0.cancelled.load(Ordering::Acquire)
                    || writeln!(stdin, "{followup}").and_then(|_| stdin.flush()).is_err()
                {
                    break;
                }
            }
        }
        match rx.recv_timeout(Duration::from_millis(50)) {
            Ok(mut event) => {
                remove_key(&mut event, &settings.api_key);
                match event.get("type").and_then(Value::as_str) {
                    Some("progress") => output.send(event).map_err(|_| "workerOutput")?,
                    Some("steering") => {
                        let mut steering = session.0.steering.lock().map_err(|_| "activityLock")?;
                        steering.ready = mode == "run" && event.get("enabled") == Some(&Value::Bool(true));
                        output.send(event).map_err(|_| "workerOutput")?;
                    }
                    Some("followup_applied") => output.send(event).map_err(|_| "workerOutput")?,
                    Some("result") => {
                        let mut steering = session.0.steering.lock().map_err(|_| "activityLock")?;
                        steering.ready = false;
                        steering.queued.clear();
                        result = Some(event);
                    }
                    _ => {}
                }
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                if let Some(status) = worker.0.try_wait().map_err(|_| "workerStart")? {
                    if let Some(result) = result {
                        return Ok(result);
                    }
                    if cancellation.is_some() {
                        return Ok(cancelled_result());
                    }
                    if status.success() {
                        return Err("workerNoResult".into());
                    }
                    return Err("workerFailed".into());
                }
                std::thread::sleep(Duration::from_millis(50));
            }
            Err(mpsc::RecvTimeoutError::Timeout) => {}
        }
    }
}

fn cancelled_result() -> Value {
    json!({"type": "result", "ok": false, "status": "cancelled"})
}

#[tauri::command]
pub async fn ai_run_session(
    state: State<'_, Arc<MaaState>>,
    mode: String,
    run_id: Option<String>,
    goal: Option<String>,
    model: Option<String>,
    preset_id: Option<String>,
    options: Option<serde_json::Map<String, Value>>,
    budget_usd: Option<f64>,
    output: Channel<Value>,
    conversation: Option<Vec<TaskContext>>,
) -> Result<Value, String> {
    if !matches!(mode.as_str(), "presets" | "probe" | "run" | "replay") {
        return Err("invalidMode".into());
    }
    if mode == "run" && goal.as_ref().is_some_and(|text| {
        text.chars().count() > 1000 || text.len() > 3200
    }) {
        return Err("invalidGoal".into());
    }
    let budget_usd = budget_usd.unwrap_or(1.0);
    if !budget_usd.is_finite() || !(0.01..=MAX_USD).contains(&budget_usd) {
        return Err("invalidBudget".into());
    }
    let uses_window = matches!(mode.as_str(), "run" | "replay");
    let mut settings = if matches!(mode.as_str(), "presets" | "replay") {
        Settings::default()
    } else {
        credentials::read()?
    };
    if mode == "probe" && settings.api_key.is_empty() {
        return Err("keyRequired".into());
    }
    if let Some(model) = model.as_deref().filter(|_| mode == "run") {
        let model = model.trim();
        if model.is_empty() || model.len() > 128 {
            return Err("invalidModel".into());
        }
        // The worker validates the model against the endpoint of the saved key.
        settings.model = model.into();
    }
    let conversation = conversation.unwrap_or_default();
    if conversation.len() > 4
        || serde_json::to_vec(&conversation).map_err(|_| "invalidGoal")?.len() > 1700
    {
        return Err("invalidGoal".into());
    }
    let goal_bytes = serde_json::to_vec(goal.as_deref().unwrap_or_default())
        .map_err(|_| "invalidGoal")?
        .len();
    // Leave space for screen metadata in Python's 5,200-byte model context.
    let steering_bytes = 4300usize.saturating_sub(goal_bytes).min(1800);
    let session = begin_session(&state, uses_window, run_id, steering_bytes)?;
    tauri::async_runtime::spawn_blocking(move || {
        worker_loop(
            session,
            &mode,
            goal,
            preset_id,
            options,
            Some(budget_usd),
            settings,
            output,
            conversation,
        )
    })
    .await
    .map_err(|_| "workerFailed")?
}
