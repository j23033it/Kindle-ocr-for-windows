use crate::{worker, Result};
use serde_json::{json, Value};
use std::{
    ffi::OsStr,
    fs,
    path::{Path, PathBuf},
    process::Stdio,
};
use tauri::{AppHandle, Emitter, Manager};
use tokio::{
    io::{AsyncBufReadExt, AsyncRead, BufReader},
    process::Command,
    sync::Mutex,
};
impl Setup {
    pub fn is_setup_running(&self) -> bool {
        self.0.try_lock().is_err()
    }
}
impl Default for Setup {
    fn default() -> Self {
        Self(Mutex::new(()), tokio::sync::watch::channel(false).0)
    }
}
pub struct Setup(pub Mutex<()>, tokio::sync::watch::Sender<bool>);

#[tauri::command]
pub fn cancel_setup(app: AppHandle) {
    app.state::<Setup>().1.send_replace(true);
}

fn atomic_save(bytes: &[u8]) -> Result<()> {
    use std::io::Write;
    fs::create_dir_all(home()).map_err(err)?;
    let mut file = tempfile::NamedTempFile::new_in(home()).map_err(err)?;
    file.write_all(bytes).map_err(err)?;
    file.as_file().sync_all().map_err(err)?;
    file.persist(home().join("config.json")).map_err(err)?;
    Ok(())
}

pub fn command(program: impl AsRef<OsStr>) -> Command {
    let mut c = Command::new(program);
    c.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
    c.env("PYTHONUTF8", "1").kill_on_drop(true);
    c
}
fn clean(p: &Path) -> PathBuf {
    let s = p.to_string_lossy();
    if let Some(rest) = s.strip_prefix(r"\\?\UNC\") {
        return format!(r"\\{rest}").into();
    }
    s.strip_prefix(r"\\?\").unwrap_or(&s).into()
}
pub fn root(app: &AppHandle) -> Result<PathBuf> {
    if cfg!(debug_assertions) {
        for dir in [std::env::current_dir(), std::env::current_exe()]
            .into_iter()
            .flatten()
        {
            if let Some(root) = dir.ancestors().find(|p| p.join("src/worker.py").is_file()) {
                return Ok(clean(root));
            }
        }
    }
    let r = clean(&app.path().resource_dir().map_err(err)?).join("python");
    if r.join("src/worker.py").is_file() {
        Ok(r)
    } else {
        Err(format!("ワーカーが見つかりません: {}", r.display()))
    }
}
fn err(e: impl ToString) -> String {
    e.to_string()
}
fn home() -> PathBuf {
    clean(&dirs::home_dir().unwrap()).join(".kindle-ocr")
}
fn managed() -> PathBuf {
    clean(&dirs::data_local_dir().unwrap())
        .join("KindleOCR")
        .join("venv")
}
fn exe(dir: PathBuf) -> PathBuf {
    dir.join("Scripts/python.exe")
}
fn config() -> Result<Value> {
    match fs::read(home().join("config.json")) {
        Ok(b) => serde_json::from_slice(b.strip_prefix(b"\xEF\xBB\xBF").unwrap_or(&b)).map_err(err),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(json!({})),
        Err(e) => Err(err(e)),
    }
}
fn save(path: Option<&Path>) -> Result<()> {
    let mut data = config()?;
    let map = data.as_object_mut().ok_or("設定ファイルが不正です")?;
    if let Some(p) = path {
        map.insert("python_path".into(), json!(p));
    } else {
        map.remove("python_path");
    }
    atomic_save(&serde_json::to_vec_pretty(&data).map_err(err)?)
}
pub fn python(root: &Path) -> PathBuf {
    if let Some(p) = config()
        .ok()
        .and_then(|v| v["python_path"].as_str().map(PathBuf::from))
        .filter(|p| p.is_file())
    {
        return clean(&p);
    }
    let dev = exe(root.join("venv"));
    if dev.is_file() {
        dev
    } else {
        exe(managed())
    }
}
async fn probe(program: impl AsRef<OsStr>, args: &[&str]) -> Option<String> {
    let out = tokio::time::timeout(std::time::Duration::from_secs(90), async {
        let (child, _job) = crate::job::spawn(
            command(program)
                .args(args)
                .stdout(Stdio::piped())
                .stderr(Stdio::piped()),
        )?;
        child.wait_with_output().await
    })
    .await
    .ok()?
    .ok()?;
    out.status.success().then(|| {
        String::from_utf8_lossy(&out.stdout)
            .lines()
            .next()
            .unwrap_or("")
            .to_string()
    })
}
async fn find_uv() -> Option<PathBuf> {
    let mut paths = vec![PathBuf::from("uv")];
    for (key, rel) in [
        ("USERPROFILE", ".local/bin/uv.exe"),
        ("CARGO_HOME", "bin/uv.exe"),
        ("USERPROFILE", ".cargo/bin/uv.exe"),
        ("LOCALAPPDATA", "uv/uv.exe"),
    ] {
        if let Some(base) = std::env::var_os(key) {
            paths.push(PathBuf::from(base).join(rel));
        }
    }
    for path in paths {
        if probe(&path, &["--version"]).await.is_some() {
            return Some(path);
        }
    }
    None
}
async fn system() -> Option<String> {
    let check="import sys;sys.exit(1) if not (3,10)<=sys.version_info[:2]<=(3,13) else print(sys.executable)";
    for (p, args) in [
        ("py", &["-3.12", "-c", check][..]),
        ("py", &["-3.13", "-c", check]),
        ("py", &["-3.11", "-c", check]),
        ("py", &["-3.10", "-c", check]),
        ("py", &["-3", "-c", check]),
        ("python", &["-c", check]),
    ] {
        if let Some(path) = probe(p, args).await.filter(|s| Path::new(s).is_file()) {
            return Some(path);
        }
    }
    None
}
fn managed_python(root: &Path, py: &Path) -> bool {
    let Ok(actual) = py.canonicalize() else {
        return false;
    };
    [managed(), root.join("venv")].into_iter().any(|dir| {
        dir.join("pyvenv.cfg").is_file() && exe(dir).canonicalize().is_ok_and(|p| p == actual)
    })
}
#[tauri::command]
pub async fn get_environment_info(app: AppHandle) -> Result<Value> {
    let r = root(&app)?;
    let py = python(&r);
    let (deps, gpu, version) = tokio::join!(
        probe(
            &py,
            &[
                "-W",
                "ignore",
                "-c",
                "import importlib.util, sys; mods=('pymupdf','pyautogui','mss','yomitoku'); sys.exit(0 if all(importlib.util.find_spec(m) for m in mods) else 1)"
            ]
        ),
        probe("nvidia-smi", &["--query-gpu=name", "--format=csv,noheader"]),
        probe(&py, &["--version"])
    );
    Ok(
        json!({"python_path":py,"python_exists":py.is_file(),"python_version":version,"deps_ready":deps.is_some(),"nvidia_gpu":gpu.filter(|s|!s.is_empty()),"venv":py.parent().and_then(Path::parent).is_some_and(|p|p.join("pyvenv.cfg").exists())}),
    )
}
fn log(app: &AppHandle, message: &str) {
    let _ = app.emit("setup-log", json!({"message":message}));
}
async fn stream(app: &AppHandle, reader: impl AsyncRead + Unpin) {
    let mut lines = BufReader::new(reader).split(b'\n');
    while let Ok(Some(line)) = lines.next_segment().await {
        log(app, String::from_utf8_lossy(&line).trim_end());
    }
}
async fn run(app: &AppHandle, c: &mut Command) -> Result<()> {
    let (mut child, _job) = crate::job::spawn(
        c.env("PYTHONIOENCODING", "utf-8")
            .stdout(Stdio::piped())
            .stderr(Stdio::piped()),
    )
    .map_err(err)?;
    let (_, _, status) = tokio::join!(
        stream(app, child.stdout.take().unwrap()),
        stream(app, child.stderr.take().unwrap()),
        child.wait()
    );
    let status = status.map_err(err)?;
    if status.success() {
        Ok(())
    } else {
        Err(format!(
            "セットアップ失敗 ({status})。ログを確認してください。"
        ))
    }
}
async fn sync(app: &AppHandle, uv: &Path, py: &Path, lock: &Path) -> Result<()> {
    run(
        app,
        command(uv)
            .args(["pip", "sync", "--python"])
            .arg(py)
            .arg("--require-hashes")
            .arg(lock),
    )
    .await
}
async fn install(app: &AppHandle, new_env: bool, cuda: bool, url: Option<String>) -> Result<()> {
    let r = root(app)?;
    let py = if new_env { exe(managed()) } else { python(&r) };
    let lock = r.join("requirements-windows-lock.txt");
    let req = r.join("requirements.txt");
    let uv = find_uv().await;
    if new_env {
        log(app, "Python 仮想環境を準備しています…");
        if let Some(uv) = uv.as_ref() {
            run(
                app,
                command(uv)
                    .args(["venv", "--python", "3.12", "--allow-existing"])
                    .arg(managed()),
            )
            .await?;
            if lock.exists() {
                sync(app, uv, &py, &lock).await?
            } else {
                run(
                    app,
                    command(uv)
                        .args(["pip", "install", "--python"])
                        .arg(&py)
                        .arg("-r")
                        .arg(req)
                        .arg("yomitoku"),
                )
                .await?
            }
        } else {
            let sys = system()
                .await
                .ok_or("対応する Python (3.10～3.13) がありません。https://docs.astral.sh/uv/ の手順で uv を導入するか、Python 3.12 をインストールしてアプリを再起動してください。")?;
            run(app, command(sys).args(["-m", "venv"]).arg(managed())).await?;
            run(
                app,
                command(&py).args(["-m", "pip", "install", "-r"]).arg(req),
            )
            .await?;
            run(app, command(&py).args(["-m", "pip", "install", "yomitoku"])).await?;
        }
    }
    if cuda || !new_env {
        log(app, "PyTorch を更新しています…");
        if let Some(uv) = uv
            .as_ref()
            .filter(|_| !cuda && lock.exists() && managed_python(&r, &py))
        {
            sync(app, uv, &py, &lock).await?
        } else {
            if probe(&py, &["-m", "pip", "--version"]).await.is_none() {
                run(app, command(&py).args(["-m", "ensurepip"])).await?
            }
            let mut c = command(&py);
            c.args(["-m", "pip", "install", "--upgrade", "--force-reinstall"]);
            if cuda {
                c.arg("--index-url").arg(
                    url.filter(|s| !s.trim().is_empty())
                        .unwrap_or_else(|| "https://download.pytorch.org/whl/cu128".into()),
                );
            } else {
                c.args(["--index-url", "https://pypi.org/simple"]);
            }
            run(app, c.args(["torch", "torchvision"])).await?;
        }
        if cuda {
            run(app,command(&py).args(["-c","import torch,sys;sys.exit(0 if torch.cuda.is_available() else 'CUDA GPU が利用できません')"])).await?
        }
    }
    if new_env {
        run(
            app,
            command(&py).args([
                "-W",
                "ignore",
                "-c",
                "import importlib.util, sys; mods=('pymupdf','pyautogui','mss','yomitoku'); sys.exit(0 if all(importlib.util.find_spec(m) for m in mods) else 1)",
            ]),
        )
        .await?;
        save(Some(&py))?
    }
    Ok(())
}
async fn setup(app: AppHandle, new_env: bool, cuda: bool, url: Option<String>) -> Result<()> {
    let state = app.state::<Setup>();
    let guard = state.0.try_lock().map_err(err)?;
    if !config()?.is_object() {
        return Err("設定ファイルが不正です".into());
    }
    state.1.send_replace(false);
    let mut cancel = state.1.subscribe();
    let status = |state: &str, message: &str| {
        let _ = app.emit("setup-status", json!({"state":state,"message":message}));
        log(&app, message);
    };
    status("running", "セットアップ開始");
    worker::stop(&app).await;
    let mut result = tokio::select! {
        biased;
        _=cancel.changed()=>Err("セットアップを中止しました".into()),
        r=install(&app,new_env,cuda,url)=>r,
    };
    if result.is_ok() {
        result = worker::ping(&app).await.map(|_| ());
    }
    drop(guard);
    match &result {
        Ok(_) => status("done", "セットアップ完了"),
        Err(e) => status("error", e),
    }
    result
}
#[tauri::command]
pub async fn install_environment(
    app: AppHandle,
    use_cuda: bool,
    cuda_index_url: Option<String>,
) -> Result<()> {
    setup(app, true, use_cuda, cuda_index_url).await
}
#[tauri::command]
pub async fn setup_cuda(
    app: AppHandle,
    enable_cuda: bool,
    cuda_index_url: Option<String>,
) -> Result<()> {
    setup(app, false, enable_cuda, cuda_index_url).await
}
#[tauri::command]
pub async fn set_python_path(app: AppHandle, path: String) -> Result<()> {
    let state = app.state::<Setup>();
    let guard = state.0.try_lock().map_err(err)?;
    let p = clean(Path::new(path.trim()));
    if !path.trim().is_empty()
        && (!p.is_file()
            || probe(&p, &["-c", "import sys;print(sys.version_info.major)"])
                .await
                .as_deref()
                != Some("3"))
    {
        return Err("Python 3 の実行ファイルを指定してください".into());
    }
    let file = home().join("config.json");
    let previous = match fs::read(&file) {
        Ok(bytes) => Some(bytes),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
        Err(e) => return Err(err(e)),
    };
    worker::stop(&app).await;
    save((!path.trim().is_empty()).then_some(p.as_path()))?;
    if let Err(e) = worker::ping(&app).await {
        worker::stop(&app).await;
        if let Some(bytes) = previous {
            atomic_save(&bytes)?
        } else {
            fs::remove_file(file).map_err(err)?
        }
        return Err(e);
    }
    drop(guard);
    Ok(())
}
