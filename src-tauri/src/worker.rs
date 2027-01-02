use crate::{env, Result};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, VecDeque},
    process::Stdio,
    sync::Arc,
    time::Duration,
};
use tauri::{AppHandle, Emitter, Manager};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    process::{Child, ChildStdin},
    sync::{oneshot, Mutex},
    time::timeout,
};

type Requests = Arc<Mutex<HashMap<String, oneshot::Sender<Result<Value>>>>>;
struct Worker {
    child: Child,
    _job: crate::job::Job,
    input: ChildStdin,
    pending: Requests,
    active: Arc<std::sync::Mutex<Option<String>>>,
    seq: u64,
}
#[derive(Default)]
pub struct Service {
    worker: Mutex<Option<Worker>>,
    outputs: std::sync::Mutex<Vec<std::path::PathBuf>>,
}
impl Service {
    pub async fn is_run_active(&self) -> bool {
        self.worker
            .lock()
            .await
            .as_ref()
            .is_some_and(|w| w.active.lock().unwrap().is_some())
    }
    pub async fn shutdown(&self) {
        if let Some(w) = self.worker.lock().await.take() {
            w.stop().await;
        }
    }
}
impl Worker {
    fn spawn(app: AppHandle) -> Result<Self> {
        let root = env::root(&app)?;
        let (mut child, job) = crate::job::spawn(
            env::command(env::python(&root))
                .args(["-u", "-m", "src.worker"])
                .current_dir(&root)
                .env("PYTHONPATH", &root)
                .env("PYTHONDONTWRITEBYTECODE", "1")
                .env("PYTHONIOENCODING", "utf-8")
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .kill_on_drop(true),
        )
        .map_err(|e| format!("Python を起動できません: {e}"))?;
        let input = child.stdin.take().unwrap();
        let mut stdout = BufReader::new(child.stdout.take().unwrap());
        let mut stderr = BufReader::new(child.stderr.take().unwrap());
        let pending = Requests::default();
        let requests = pending.clone();
        let active = Arc::new(std::sync::Mutex::new(None::<String>));
        let run = active.clone();
        tauri::async_runtime::spawn(async move {
            let errors = tokio::spawn(async move {
                let mut lines = VecDeque::new();
                let mut buf = Vec::new();
                while let Ok(1..) = stderr.read_until(b'\n', &mut buf).await {
                    let line = String::from_utf8_lossy(&buf).trim_end().to_owned();
                    buf.clear();
                    if lines.len() == 40 {
                        lines.pop_front();
                    }
                    lines.push_back(line);
                }
                lines.into_iter().collect::<Vec<_>>().join("\n")
            });
            let mut shutdown = false;
            let mut buf = Vec::new();
            while let Ok(1..) = stdout.read_until(b'\n', &mut buf).await {
                let line = String::from_utf8_lossy(&buf).trim_end().to_owned();
                buf.clear();
                let Ok(frame) = serde_json::from_str::<Value>(&line) else {
                    continue;
                };
                if let Some(id) = frame["id"].as_str() {
                    if frame["ok"] != true {
                        let mut active = run.lock().unwrap();
                        if active.as_deref() == Some(id) {
                            *active = None;
                        }
                    }
                    shutdown = frame["result"]["bye"] == true;
                    if let Some(tx) = requests.lock().await.remove(id) {
                        let _ = tx.send(if frame["ok"] == true {
                            Ok(frame["result"].clone())
                        } else {
                            Err(frame["error"].as_str().unwrap_or("Python エラー").into())
                        });
                    }
                } else if let Some(
                    event @ ("progress" | "log" | "finished" | "failed" | "cancelled"),
                ) = frame["event"].as_str()
                {
                    if matches!(event, "finished" | "failed" | "cancelled") {
                        *run.lock().unwrap() = None;
                    }
                    if event == "finished" {
                        let service = app.state::<Service>();
                        let mut paths = service.outputs.lock().unwrap();
                        paths.clear();
                        for (field, ext) in [("pdf", "pdf"), ("md", "md")] {
                            if let Some(path) = frame[field].as_str().map(std::path::Path::new) {
                                if path.extension().and_then(|e| e.to_str()) == Some(ext)
                                    && path.is_file()
                                {
                                    paths.push(path.into());
                                    if let Some(parent) = path.parent() {
                                        paths.push(parent.into());
                                    }
                                }
                            }
                        }
                    }
                    let _ = app.emit_to("main", &format!("pipeline-{event}"), &frame);
                }
            }
            let service = app.state::<Service>();
            let mut guard = service.worker.lock().await;
            if guard
                .as_ref()
                .is_some_and(|w| Arc::ptr_eq(&w.pending, &requests))
            {
                let mut w = guard.take().unwrap();
                let _ = w.child.kill().await;
                let _ = w.child.wait().await;
            } else {
                shutdown = true;
            }
            drop(guard);
            let detail = timeout(Duration::from_secs(1), errors)
                .await
                .ok()
                .and_then(|r| r.ok())
                .unwrap_or_default();
            let error =
                format!("Python ワーカーが終了しました。環境設定を確認してください。\n{detail}");
            let mut pending = requests.lock().await;
            for (_, tx) in pending.drain() {
                let _ = tx.send(Err(error.clone()));
            }
            if !shutdown {
                let _ = app.emit_to("main", "pipeline-failed", json!({"error":error}));
            }
        });
        Ok(Self {
            child,
            _job: job,
            input,
            pending,
            active,
            seq: 0,
        })
    }
    async fn stop(mut self) {
        let _ = timeout(Duration::from_secs(10), async {
            self.input
                .write_all(b"{\"id\":\"exit\",\"cmd\":\"shutdown\",\"params\":{}}\n")
                .await?;
            self.child.wait().await
        })
        .await;
        let _ = self.child.kill().await;
    }
}
pub async fn stop(app: &AppHandle) {
    app.state::<Service>().shutdown().await;
}
pub async fn call(app: &AppHandle, cmd: &str, params: Value) -> Result<Value> {
    request(app, cmd, params, false).await
}
pub async fn ping(app: &AppHandle) -> Result<Value> {
    request(app, "ping", json!({}), true).await
}
async fn request(app: &AppHandle, cmd: &str, params: Value, internal: bool) -> Result<Value> {
    let service = app.state::<Service>();
    let mut guard = service.worker.lock().await;
    if !internal && app.state::<env::Setup>().0.try_lock().is_err() {
        return Err("環境の更新中です".into());
    }
    if !guard
        .as_mut()
        .is_some_and(|w| matches!(w.child.try_wait(), Ok(None)))
    {
        *guard = Some(Worker::spawn(app.clone())?);
    }
    let w = guard.as_mut().unwrap();
    w.seq += 1;
    let id = w.seq.to_string();
    // Reserve before writing so a fast terminal event cannot race the reply.
    if cmd == "start_run" {
        let mut active = w.active.lock().unwrap();
        if active.is_some() {
            return Err("処理がすでに実行中です".into());
        }
        *active = Some(id.clone());
    }
    let (tx, rx) = oneshot::channel();
    w.pending.lock().await.insert(id.clone(), tx);
    if matches!(
        cmd,
        "activate_kindle" | "grab_monitor_screenshot" | "start_run"
    ) {
        unsafe {
            windows_sys::Win32::UI::WindowsAndMessaging::AllowSetForegroundWindow(u32::MAX);
        }
    }
    let line = format!("{}\n", json!({"id":id,"cmd":cmd,"params":params}));
    if let Err(e) = w.input.write_all(line.as_bytes()).await {
        w.pending.lock().await.remove(&id);
        if cmd == "start_run" {
            *w.active.lock().unwrap() = None;
        }
        return Err(e.to_string());
    }
    let pending = w.pending.clone();
    drop(guard);
    match timeout(Duration::from_secs(120), rx).await {
        Ok(response) => response.map_err(|_| "ワーカーとの接続が切れました".to_string())?,
        Err(_) => {
            pending.lock().await.remove(&id);
            Err("Python 応答タイムアウト".into())
        }
    }
}
macro_rules! commands{($($name:ident),*)=>{$(
#[tauri::command]
pub async fn $name(app:AppHandle,params:Option<Value>)->Result<Value>{
call(&app,stringify!($name).trim_start_matches("worker_"),params.unwrap_or(json!({}))).await
}
)*}}
commands!(
    worker_get_status,
    worker_list_monitors,
    worker_activate_kindle,
    worker_save_settings,
    worker_preflight,
    worker_start_run,
    worker_stop_run
);

#[tauri::command]
pub fn open_output_path(app: AppHandle, path: String) -> Result<()> {
    use tauri_plugin_opener::OpenerExt;
    let state = app.state::<Service>();
    let paths = state.outputs.lock().unwrap();
    fn normalize(path: &std::path::Path) -> std::path::PathBuf {
        std::fs::canonicalize(path).unwrap_or_else(|_| path.components().collect())
    }
    let requested = normalize(std::path::Path::new(&path));
    let allowed = paths
        .iter()
        .find(|p| normalize(p) == requested)
        .ok_or("直近の出力先のみ開けます")?;
    app.opener()
        .open_path(allowed.to_string_lossy().into_owned(), None::<&str>)
        .map_err(|e| e.to_string())
}
