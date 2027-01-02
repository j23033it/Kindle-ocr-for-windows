#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

#[cfg(not(windows))]
compile_error!("Kindle OCR supports Windows only.");

mod env;
mod job;
use tauri::Manager;
mod overlays;
mod worker;
mod updater;
type Result<T> = std::result::Result<T, String>;
fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.show();
                let _ = w.set_focus();
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(updater::UpdaterState::default())
        .manage(worker::Service::default())
        .manage(env::Setup::default())
        .manage(overlays::Data::default())
        .invoke_handler(tauri::generate_handler![
            updater::get_app_version,
            updater::check_for_update,
            updater::install_update,
            env::cancel_setup,
            worker::open_output_path,
            env::get_environment_info,
            env::install_environment,
            env::setup_cuda,
            env::set_python_path,
            worker::worker_get_status,
            worker::worker_list_monitors,
            worker::worker_activate_kindle,
            worker::worker_save_settings,
            worker::worker_preflight,
            worker::worker_start_run,
            worker::worker_stop_run,
            overlays::open_region_selector,
            overlays::get_region_selector_data,
            overlays::complete_region_selection,
            overlays::open_countdown_overlay,
            overlays::get_countdown_data,
            overlays::finish_countdown,
            overlays::close_countdown_overlay
        ])
        .build(tauri::generate_context!())
        .expect("Kindle OCR 起動失敗")
        .run(|app, event| {
            if matches!(event, tauri::RunEvent::Exit) {
                env::cancel_setup(app.clone());
                tauri::async_runtime::block_on(worker::stop(app));
            }
        });
}
