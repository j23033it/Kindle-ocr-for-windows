use crate::{worker, Result};
use serde_json::{json, Value};
use std::sync::Mutex;
use tauri::{
    AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, WebviewUrl, WebviewWindowBuilder,
};
const REGION: &str = "region-selector";
const TIMER: &str = "countdown-overlay";
#[derive(Default)]
pub struct Data {
    region: Mutex<Value>,
    timer: Mutex<Value>,
    transition: tokio::sync::Mutex<()>,
}
fn close(app: &AppHandle, label: &str) {
    if let Some(w) = app.get_webview_window(label) {
        let _ = w.destroy();
    }
}
fn restore(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.unminimize();
        let _ = w.show();
        let _ = w.set_focus();
    }
}
fn err(e: impl ToString) -> String {
    e.to_string()
}
fn main_monitor(app: &AppHandle) -> Result<tauri::Monitor> {
    app.get_webview_window("main")
        .and_then(|win| win.current_monitor().ok().flatten())
        .or_else(|| app.primary_monitor().ok().flatten())
        .ok_or_else(|| "画面がありません".to_string())
}
#[tauri::command]
pub async fn open_region_selector(app: AppHandle, monitor_key: Option<String>) -> Result<()> {
    let monitor = main_monitor(&app)?;
    let (x, y) = (monitor.position().x, monitor.position().y);
    let (w, h) = (monitor.size().width, monitor.size().height);
    close(&app, REGION);
    app.get_webview_window("main")
        .ok_or("main")?
        .minimize()
        .map_err(err)?;
    tokio::time::sleep(std::time::Duration::from_millis(500)).await;
    let result = async {
        let data = worker::call(
            &app,
            "grab_monitor_screenshot",
            json!({"monitor":monitor_key}),
        )
        .await?;
        *app.state::<Data>().region.lock().unwrap() = data;
        let win = WebviewWindowBuilder::new(
            &app,
            REGION,
            WebviewUrl::App("index.html?view=region-selector".into()),
        )
        .decorations(false)
        .shadow(false)
        .always_on_top(true)
        .skip_taskbar(true)
        .resizable(false)
        .visible(false)
        .build()
        .map_err(err)?;
        let handle = app.clone();
        win.on_window_event(move |event| {
            if matches!(event, tauri::WindowEvent::CloseRequested { .. }) {
                handle.state::<Data>().region.lock().unwrap().take();
                restore(&handle);
                let _ = handle.emit_to("main", "region-cancelled", ());
            }
        });
        win.set_position(PhysicalPosition::new(x, y)).map_err(err)?;
        win.set_size(PhysicalSize::new(w, h)).map_err(err)?;
        win.show().map_err(err)?;
        win.set_focus().map_err(err)
    }
    .await;
    if result.is_err() {
        app.state::<Data>().region.lock().unwrap().take();
        close(&app, REGION);
        restore(&app);
    }
    result
}
#[tauri::command]
pub fn get_region_selector_data(data: tauri::State<Data>) -> Value {
    data.region.lock().unwrap().clone()
}
#[tauri::command]
pub async fn complete_region_selection(app: AppHandle, region: Option<[i32; 4]>) -> Result<()> {
    close(&app, REGION);
    app.state::<Data>().region.lock().unwrap().take();
    restore(&app);
    app.emit_to(
        "main",
        if region.is_some() {
            "region-selected"
        } else {
            "region-cancelled"
        },
        region,
    )
    .map_err(err)
}
#[tauri::command]
pub async fn open_countdown_overlay(
    app: AppHandle,
    run_id: String,
    seconds: u32,
    message: String,
) -> Result<()> {
    let state = app.state::<Data>();
    let _guard = state.transition.lock().await;
    close(&app, TIMER);
    let m = main_monitor(&app)?;
    let (x, y) = (m.position().x, m.position().y);
    let (w, h) = (m.size().width, m.size().height);
    *app.state::<Data>().timer.lock().unwrap() =
        json!({"run_id":run_id,"seconds":seconds,"message":message});
    let win = WebviewWindowBuilder::new(
        &app,
        TIMER,
        WebviewUrl::App(format!("index.html?view=countdown&runId={run_id}").into()),
    )
    .decorations(false)
    .transparent(true)
    .shadow(false)
    .always_on_top(true)
    .skip_taskbar(true)
    .resizable(false)
    .focused(false)
    .visible(false)
    .inner_size(540., 300.)
    .build()
    .map_err(err)?;
    let scale = m.scale_factor();
    win.set_position(PhysicalPosition::new(
        x + (w as i32 - (540. * scale) as i32) / 2,
        y + (h as i32 - (300. * scale) as i32) / 2,
    ))
    .map_err(err)?;
    win.show().map_err(err)?;
    let id = run_id.clone();
    let handle = app.clone();
    win.on_window_event(move |event| {
        if matches!(event, tauri::WindowEvent::CloseRequested { .. }) {
            let _ = handle.emit_to("main", "countdown-cancelled", &id);
        }
    });
    drop(_guard);
    tauri::async_runtime::spawn(async move {
        use windows_sys::Win32::UI::Input::KeyboardAndMouse::{GetAsyncKeyState, VK_ESCAPE};
        while app.get_webview_window(TIMER).is_some()
            && app.state::<Data>().timer.lock().unwrap()["run_id"] == run_id
        {
            if unsafe { GetAsyncKeyState(VK_ESCAPE as i32) } < 0 {
                let _ = finish_countdown(app, true, run_id).await;
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(40)).await;
        }
    });
    Ok(())
}
#[tauri::command]
pub fn get_countdown_data(data: tauri::State<Data>) -> Value {
    data.timer.lock().unwrap().clone()
}
#[tauri::command]
pub async fn finish_countdown(app: AppHandle, cancelled: bool, run_id: String) -> Result<()> {
    let state = app.state::<Data>();
    let _guard = state.transition.lock().await;
    if state.timer.lock().unwrap()["run_id"] != run_id {
        return Ok(());
    }
    state.timer.lock().unwrap().take();
    close(&app, TIMER);
    app.emit_to(
        "main",
        if cancelled {
            "countdown-cancelled"
        } else {
            "countdown-finished"
        },
        run_id,
    )
    .map_err(err)
}
#[tauri::command]
pub async fn close_countdown_overlay(app: AppHandle, run_id: String) {
    let state = app.state::<Data>();
    let _guard = state.transition.lock().await;
    if state.timer.lock().unwrap()["run_id"] != run_id {
        return;
    }
    state.timer.lock().unwrap().take();
    close(&app, TIMER)
}
