use crate::{env::Setup, worker::Service, Result};
use serde::Serialize;
use std::time::Duration;
use tauri::{AppHandle, Emitter, State, Window};
use tauri_plugin_updater::{Update, UpdaterExt};
use tokio::sync::Mutex;

#[derive(Default)]
pub struct UpdaterState {
    cached: Mutex<Option<Update>>,
    installing: Mutex<()>,
}

#[derive(Serialize)]
pub struct UpdateCheckResult {
    available: bool,
    current_version: String,
    version: Option<String>,
    body: Option<String>,
    date: Option<String>,
}

fn authorize(window: &Window) -> Result<()> {
    if window.label() != "main" {
        return Err("メイン画面からのみ操作できます".into());
    }
    Ok(())
}

#[tauri::command]
pub fn get_app_version(window: Window, app: AppHandle) -> Result<String> {
    authorize(&window)?;
    Ok(app.package_info().version.to_string())
}

async fn check(app: &AppHandle) -> Result<Option<Update>> {
    app.updater_builder()
        .timeout(Duration::from_secs(30))
        .configure_client(|client| {
            client
                .connect_timeout(Duration::from_secs(15))
                .read_timeout(Duration::from_secs(60))
        })
        .build()
        .map_err(|e| e.to_string())?
        .check()
        .await
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn check_for_update(
    window: Window,
    app: AppHandle,
    state: State<'_, UpdaterState>,
) -> Result<UpdateCheckResult> {
    authorize(&window)?;
    let mut cached = state.cached.lock().await;
    *cached = check(&app).await?;
    let update = cached.as_ref();
    Ok(UpdateCheckResult {
        available: update.is_some(),
        current_version: app.package_info().version.to_string(),
        version: update.map(|u| u.version.clone()),
        body: update.and_then(|u| u.body.clone()),
        date: update.and_then(|u| u.date.map(|d| d.to_string())),
    })
}

#[tauri::command]
pub async fn install_update(
    window: Window,
    app: AppHandle,
    state: State<'_, UpdaterState>,
    worker: State<'_, Service>,
    setup_state: State<'_, Setup>,
) -> Result<()> {
    authorize(&window)?;
    const BUSY: &str = "キャプチャ・OCR処理または環境セットアップの実行中はアップデートできません。完了または停止してから再度お試しください。";
    let _install = state
        .installing
        .try_lock()
        .map_err(|_| "アップデート中です")?;
    if setup_state.is_setup_running() {
        return Err(BUSY.into());
    }
    // Worker requests check this same lock before launching a job.
    let _setup = setup_state.0.try_lock().map_err(|_| BUSY)?;
    if worker.is_run_active().await {
        return Err(BUSY.into());
    }
    let cached = state.cached.lock().await.take();
    let mut update = match cached {
        Some(update) => update,
        None => check(&app).await?.ok_or("利用可能な更新がありません")?,
    };
    update.timeout = Some(Duration::from_secs(300));
    let mut downloaded = 0u64;
    let mut total = None;
    let progress = |stage: &str, downloaded: u64, total: Option<u64>| {
        let _ = window.emit_to(
            "main",
            "update-progress",
            serde_json::json!({
                "stage": stage, "downloaded": downloaded, "total": total
            }),
        );
    };
    let bytes = update
        .download(
            |size, length| {
                downloaded += size as u64;
                total = length;
                progress("downloading", downloaded, total);
            },
            || {},
        )
        .await
        .map_err(|e| format!("ダウンロードまたは署名の検証に失敗しました。{e}"))?;
    worker.shutdown().await;
    progress("installing", downloaded, total);
    update
        .install(bytes)
        .map_err(|e| format!("インストールに失敗しました。{e}"))?;
    app.restart()
}
