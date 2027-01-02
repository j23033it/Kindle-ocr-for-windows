import { useUpdater } from "./useUpdater";
import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { open } from "@tauri-apps/plugin-dialog";

import { worker, useScroll, type Env, type Status, type Monitor } from "./api";
import SettingsModal from "./SettingsModal";
const openPath = (path: string) => invoke("open_output_path", { path });
type JobEvent = {
  run_id: string;
  message: string;
  current: number;
  total: number;
  pdf?: string;
  md?: string;
  warning?: string;
  error?: string;
};
const modes = {
  ocr_and_md: "OCR＋Markdown",
  ocr_only: "OCRのみ",
  md_only: "Markdown変換のみ",
};
const checklist = [
  "Kindle で本を開いた",
  "開始ページを表示した",
  "文字サイズ・余白を調整した",
  "通知や重なるウィンドウを閉じた",
];
const defaults = {
  input_source: "kindle",
  monitor: "",
  upscale_mode: "auto",
  engine: "",
  ocr_model: "fast",
  delay_sec: 1,
  countdown_sec: 5,
  page_key: "auto",
  spread: "auto",
  output_mode: "ocr_and_md",
  output_dir: "",
};
export default function MainView() {
  const [env, setEnv] = useState<Env>(),
    [status, setStatus] = useState<Status>(),
    [screens, setScreens] = useState<Monitor[]>([]);
  const [prefs, setPrefs] = useState(defaults),
    [inputPdf, setInputPdf] = useState(""),
    [region, crop] = useState<number[] | null>(null),
    [book, title] = useState("");
  const screen = prefs.monitor;
  const activeScreen = screens.some(m => m.key === screen) ? screen : null;
  const pdfMode = prefs.input_source === "pdf";
  const [checks, check] = useState<boolean[]>(checklist.map(() => false)),
    [modal, settings] = useState<"env" | "ocr">();
  const [busy, setting] = useState(false),
    [gpu, cuda] = useState(false),
    [logs, append] = useState<string[]>([]),
    [setupLog, output] = useState<string[]>([]);
  const [phase, stage] = useState(""),
    [message, say] = useState("待機中"),
    [progress, update] = useState<JobEvent>(),
    [result, summary] = useState<JobEvent & { folder: string }>();
  const activeRunId = useRef<string | null>(null);
  const initialized = useRef(false);
  const [envLoading, setEnvLoading] = useState(true);
  const [statusLoading, setStatusLoading] = useState(true);
  const job = useRef<(Omit<typeof prefs, "monitor"> & { monitor: string | null; run_id: string }) | null>(null);
  const logRef = useScroll(logs),
    setupRef = useScroll(setupLog);
  const log = (s: string) =>
    append((old) => [
      ...old.slice(-999),
      new Date().toLocaleTimeString() + "  " + s,
    ]);
  const error = (e: unknown) => {
    say(String(e));
    log(String(e));
  };
  function finish(s: string) {
    activeRunId.current = null;
    job.current = null;
    stage("");
    say(s);
    log(s);
  }
  async function monitors(selected = screen) {
    const list = await worker<Monitor[]>("list_monitors");
    setScreens(list);
    if (selected && !list.some((m) => m.key === selected)) {
      crop(null);
    }
    return list;
  }
  function correctEngine(engines: Status["engines"]) {
    setPrefs(old => engines.some(e => e.id === old.engine) ? old :
      { ...old, engine: engines[0]?.id || "" });
  }
  async function refresh(statusOnly = false) {
    setStatusLoading(true);
    if (!statusOnly) setEnvLoading(true);
    try {
      const info = statusOnly && env ? env : await invoke<Env>("get_environment_info");
      setEnv(info);
      setEnvLoading(false);
      if (!info.python_exists || !info.deps_ready) {
        setStatus(undefined);
        return;
      }
      const s = await worker<Status>("get_status");
      setStatus(s);
      if (initialized.current) {
        correctEngine(s.engines);
        await monitors();
        return;
      }
      initialized.current = true;
      const p = s.settings;
      setPrefs((old) => ({
        ...old,
        engine: s.engines.some((e) => e.id === old.engine)
          ? old.engine
          : s.default_engine,
        output_dir: p.output_dir || s.default_output_dir,
        input_source: p.input_source,
        monitor: p.monitor,
        upscale_mode: p.upscale_mode,
        output_mode: p.output_mode,
        ocr_model: p.ocr_model,
        spread: p.spread,
        page_key: p.page_key || "auto",
        delay_sec: p.delay_sec ?? 1,
        countdown_sec: p.countdown_sec ?? 5,
      }));
      await monitors(p.monitor);
    } catch (e) {
      setStatus(undefined);
      error(e);
    } finally {
      setEnvLoading(false);
      setStatusLoading(false);
    }
  }
  useEffect(() => {
    const subscriptions: Promise<() => void>[] = [];
    function on<T>(name: string, fn: (v: T) => void) {
      subscriptions.push(listen<T>(name, (e) => fn(e.payload)));
    }
    on<number[]>("region-selected", crop);
    on<{ message: string }>("setup-log", (e) =>
      output((lines) => [...lines.slice(-999), e.message]),
    );
    on<{ message: string }>("setup-status", (e) => say(e.message));
    on<JobEvent>("pipeline-progress", (e) => {
      if (activeRunId.current !== e.run_id) return;
      update(e);
      say(e.message);
    });
    on<JobEvent>("pipeline-log", (e) => { if (activeRunId.current === e.run_id) log(e.message); });
    on<JobEvent>("pipeline-finished", (e) => {
      if (!job.current || activeRunId.current !== e.run_id) return;
      const file = e.pdf || e.md || "";
      const end = Math.max(file.lastIndexOf("/"), file.lastIndexOf("\\"));
      const folder = end >= 0 ? file.slice(0, end + 1) : job.current.output_dir;
      summary({ ...e, folder });
      finish("完了しました");
    });
    on<JobEvent>("pipeline-failed", (e) => {
      if (!e.run_id || activeRunId.current === e.run_id) finish(e.error || "処理に失敗しました");
    });
    on<JobEvent>("pipeline-cancelled", (e) => {
      if (activeRunId.current === e.run_id) finish(e.message || "停止しました");
    });
    on<string>("countdown-cancelled", (id) => {
      if (activeRunId.current === id) finish("キャンセルしました");
    });
    on<string>("countdown-finished", (id) => {
      const current = job.current;
      if (!current || activeRunId.current !== id) return;
      stage("run");
      say("処理中…");
      worker("start_run", { ...current, mode: current.output_mode }).catch(
        (e) => { if (activeRunId.current === id) finish(String(e)); },
      );
    });
    void Promise.all(subscriptions).then(() => refresh()).catch(error);
    return () => subscriptions.forEach((p) => void p.then((off) => off()));
  }, []);
  async function save(values: object) {
    const s = await worker<Pick<Status, "settings" | "engines">>(
      "save_settings",
      values,
    );
    correctEngine(s.engines);
    setStatus((old) => old && { ...old, ...s });
  }
  function change(values: Partial<typeof defaults>) {
    setPrefs((old) => ({ ...old, ...values }));
    if (!("engine" in values)) void save(values).catch(error);
  }
  async function setup(cmd: string, args: object) {
    setting(true);
    output([]);
    try {
      await invoke(cmd, { ...args });
      say("環境を更新しました");
    } catch (e) {
      error(e);
      output((lines) => [...lines, String(e)]);
    } finally {
      await refresh();
      setting(false);
    }
  }
  async function choosePdf() {
    const path = await open({ multiple: false, filters: [{ name: "PDF", extensions: ["pdf"] }] });
    if (!path) return;
    setInputPdf(path);
    const base = path.split(/[\\/]/).pop()!.replace(/\.pdf$/i, "").replace(/_OCR$/i, "") || "書名";
    title(pdfTitle(path, base, prefs.output_mode));
  }
  function pdfTitle(path: string, base: string, mode: typeof prefs.output_mode) {
    const normalize = (p: string) => {
      const value = p.replace(/\\/g, "/").replace(/\/+/g, "/");
      return value.toLowerCase();
    };
    const collision = normalize(path) === normalize(prefs.output_dir + "/" + base + "_OCR.pdf");
    return mode !== "md_only" && collision ? base + "_高画質" : base;
  }
  async function start() {
    const current = {
      ...prefs,
      monitor: activeScreen,
      book_name: book,
      region,
      input_pdf: pdfMode ? inputPdf : null,
      run_id: crypto.randomUUID(),
    };
    activeRunId.current = current.run_id;
    job.current = current;
    stage("wait");
    summary(undefined);
    update(undefined);
    say("実行条件を確認中…");
    try {
      await worker("preflight", current);
      if (job.current !== current) return;
      if (pdfMode) {
        stage("run");
        say("PDF読み込み中…");
        await worker("start_run", { ...current, mode: current.output_mode });
        return;
      }
      say("カウントダウン中…");
      await invoke("open_countdown_overlay", {
        runId: current.run_id,
        seconds: prefs.countdown_sec,
        message: "Kindle を前面にしてください",
      });
      if (job.current !== current) await invoke("close_countdown_overlay", {runId: current.run_id});
    } catch (e) {
      if (activeRunId.current === current.run_id) finish(String(e));
    }
  }
  async function stop() {
    if (phase === "wait") {
      const runId = activeRunId.current;
      finish("キャンセルしました");
      await invoke("close_countdown_overlay", {runId});
    } else {
      const runId = activeRunId.current;
      stage("stopping");
      try {
        await worker("stop_run");
      } catch (e) {
        if (activeRunId.current === runId) stage("run");
        throw e;
      }
    }
  }
  const updateBlocked = busy || !!phase || envLoading || statusLoading;
  const updater = useUpdater(updateBlocked);
  const locked = updater.updating || updateBlocked;
  const select = (
    k: keyof typeof defaults,
    options: Record<string, string>,
  ) => (
    <select value={prefs[k]} onChange={(e) => change({ [k]: e.target.value })}>
      {Object.entries(options).map(([v, label]) => (
        <option key={v} value={v}>
          {label}
        </option>
      ))}
    </select>
  );
  const number = (
    k: "delay_sec" | "countdown_sec",
    min: number,
    max: number,
    step: number,
  ) => (
    <input
      type="number"
      min={min}
      max={max}
      step={step}
      required
      value={Number.isNaN(prefs[k]) ? "" : prefs[k]}
      onChange={(e) => setPrefs({ ...prefs, [k]: e.target.valueAsNumber })}
      onBlur={(e) => {
        if (e.target.validity.valid) change({ [k]: prefs[k] });
      }}
    />
  );
  const name = book || "書名";
  return (
    <main>
      <header className="row wrap">
        <h1>Kindle OCR</h1>
        {updater.badge}
        {updater.button}
        <span className={status?.kindle_running ? "ok" : ""}>
          Kindle{" "}
          {status ? (status.kindle_running ? "起動中" : "未起動") : "未確認"}
        </span>
        <button disabled={locked} onClick={() => refresh(true)} title="起動状態を更新">
          ↻ 更新
        </button>
        <span className="push">
          {envLoading || statusLoading
            ? "環境確認中…"
            : status?.yomitoku_available
              ? "Yomitoku · " + status.yomitoku_device.toUpperCase()
              : "環境未構築"}
        </span>
        <button disabled={updater.updating || !!phase || statusLoading} onClick={() => settings("env")}>
          設定・環境
        </button>
      </header>
      {updater.card()}
      {!envLoading && env && !env.deps_ready && (
        <section className="banner">
          <h2>Python OCR環境がまだ準備されていません</h2>
          <div className="row">
            <button
              className="primary"
              disabled={locked}
              onClick={() => setup("install_environment", { useCuda: gpu })}
            >
              {busy
                ? "セットアップ中…"
                : "ワンクリックで環境を自動セットアップ"}
            </button>
            {busy && <button onClick={() => invoke("cancel_setup").catch(error)}>中止</button>}
            <button disabled={locked} onClick={() => open({ multiple: false, directory: false, filters: [{ name: "Python", extensions: ["exe"] }] })
              .then(path => { if (path) return setup("set_python_path", { path }); }).catch(error)}>
              既存の python.exe を選択…
            </button>
            {env.nvidia_gpu && (
              <label>
                <input
                  type="checkbox"
                  checked={gpu}
                  onChange={(e) => cuda(e.target.checked)}
                />{" "}
                CUDA を有効化（{env.nvidia_gpu}）
              </label>
            )}
          </div>
          {!!setupLog.length && <pre ref={setupRef}>{setupLog.join("\n")}</pre>}
        </section>
      )}
      <fieldset disabled={locked || !status}>
        <nav aria-label="入力">
          <button aria-pressed={!pdfMode} onClick={() => change({ input_source: "kindle" })}>Kindle を新規キャプチャ</button>
          <button aria-pressed={pdfMode} onClick={() => change({ input_source: "pdf" })}>既存の PDF を読み込み</button>
        </nav>
        <nav aria-label="出力">
          {Object.entries(modes).map(([id, label]) => (
            <button
              key={id}
              aria-pressed={prefs.output_mode === id}
              onClick={() => {
                if (pdfMode && inputPdf && id !== "md_only") {
                  const adjusted = pdfTitle(inputPdf, name, id);
                  if (adjusted !== name) title(adjusted);
                }
                change({ output_mode: id });
              }}
            >
              {label}
            </button>
          ))}
        </nav>
        {pdfMode ? <section>
          <div className="row">
            <h2><small>STEP 1</small>PDF ファイルを選択</h2>
            <button className="push" onClick={() => choosePdf().catch(error)}>PDF を選ぶ…</button>
          </div>
          <p style={{overflowWrap: "anywhere"}}>{inputPdf || "読み込む PDF を選択してください"}</p>
        </section> : <section>
          <div className="row">
            <h2>
              <small>STEP 1</small>Kindle の準備
            </h2>
            <button
              className="push"
              onClick={() =>
                worker<{ message: string }>("activate_kindle")
                  .then((r) => log(r.message))
                  .catch(error)
              }
            >
              Kindle を最前面にする
            </button>
          </div>
          <div className="grid">
            {checklist.map((s, i) => (
              <label key={s}>
                <input
                  type="checkbox"
                  checked={checks[i]}
                  onChange={() =>
                    check(checks.map((v, j) => (i === j ? !v : v)))
                  }
                />
                {s}
              </label>
            ))}
          </div>
          <p className="warn">
            緊急停止するには、マウスを画面の左上端へ移動してください。
          </p>
        </section>}
        <section>
          <h2>
            <small>STEP 2</small>{pdfMode ? "OCR 設定" : "キャプチャ・OCR 設定"}
          </h2>
          <div className="grid">
            <label>
              OCR エンジン
              <div className="row">
                {select(
                  "engine",
                  Object.fromEntries(
                    status?.engines.map((e) => [e.id, e.label]) || [],
                  ),
                )}
                <button onClick={() => settings("ocr")}>詳細設定…</button>
              </div>
            </label>
            <label>
              Yomitoku モデル
              {select("ocr_model", { fast: "速度優先", accurate: "精度優先" })}
            </label>
            <label>
              高解像度化（AI超解像）
              {select("upscale_mode", { auto: "自動（おすすめ）", on: "常にオン（2倍）", off: "オフ" })}
              <small>{prefs.output_mode === "md_only" ? "Markdown のみの場合は適用しません。" :
                "自動では GPU がある場合、新規撮影は画面解像度、既存 PDF はページごとの解像度でフルHD・2K相当かを判定します。PDF の表示画像だけを2倍にし、OCR は元画像で実行します。"}
                {status && " 現在の環境 " + status.upscale_device_label}</small>
            </label>
            {!pdfMode && <>
            <label>
              ページめくり間隔（秒）{number("delay_sec", 0.3, 10, 0.1)}
            </label>
            <label>
              ページめくりの向き
              {select("page_key", {
                auto: "自動判定",
                left: "← 左へ進む",
                right: "→ 右へ進む",
              })}
            </label>
            </>}
            <label>
              ページ表示
              {select("spread", {
                auto: "自動判定",
                none: "単ページ",
                spread: "見開き自動",
                left_first: "見開き 左 → 右",
                right_first: "見開き 右 → 左",
              })}
            </label>
            {!pdfMode && <>
            <label>
              開始までの猶予（秒）{number("countdown_sec", 3, 30, 1)}
            </label>
            <label>
              撮影する画面
              <div className="row">
                <select
                  value={screen}
                  onChange={(e) => {
                    change({ monitor: e.target.value });
                    crop(null);
                  }}
                >
                  <option value="">自動（Kindle のある画面）</option>
                  {screen && !activeScreen && <option value={screen}>保存された画面（未接続・自動で撮影）</option>}
                  {screens.map((m) => (
                    <option key={m.key} value={m.key}>
                      {m.name} · {m.width} × {m.height} ·{" "}
                      {Math.round(m.scale_factor * 100)}%{" "}
                      {m.is_primary ? "メイン" : ""}
                    </option>
                  ))}
                </select>
                <button
                  onClick={() =>
                    monitors()
                      .catch(error)
                  }
                >
                  更新
                </button>
              </div>
            </label>
            <div>
              キャプチャ範囲
              <div className="row">
                <span>{region ? region.join(", ") + " px" : "画面全体"}</span>
                <button
                  className="push"
                  onClick={() =>
                    invoke("open_region_selector", {
                      monitorKey: activeScreen,
                    }).catch(error)
                  }
                >
                  範囲を選ぶ…
                </button>
                <button onClick={() => crop(null)}>リセット</button>
              </div>
            </div>
            {activeScreen &&
              <p>開始時に自動でこの画面へ移動し、終了後に元の画面へ戻します。</p>}
            </>}
            <label>
              書名
              <input
                placeholder="書名を入力"
                value={book}
                onChange={(e) => title(e.target.value)}
              />
            </label>
            <label>
              保存先フォルダ
              <div className="row">
                <input
                  value={prefs.output_dir}
                  onChange={(e) =>
                    setPrefs({ ...prefs, output_dir: e.target.value })
                  }
                  onBlur={() => change({ output_dir: prefs.output_dir })}
                />
                <button
                  onClick={() =>
                    open({ directory: true })
                      .then((p) => {
                        if (p) change({ output_dir: p });
                      })
                      .catch(error)
                  }
                >
                  参照…
                </button>
              </div>
            </label>
          </div>
          <p>
            出力予定　
            {[
              prefs.output_mode !== "md_only" && name + "_OCR.pdf",
              prefs.output_mode !== "ocr_only" && name + ".md",
            ]
              .filter(Boolean)
              .join("　/　")}
          </p>
        </section>
      </fieldset>
      <section>
        <div className="row">
          <h2>
            <small>STEP 3</small>実行・進捗
          </h2>
          <button
            className="primary push"
            disabled={
              locked ||
              !status ||
              (pdfMode ? !inputPdf : !checks.every(Boolean)) ||
              !book.trim() ||
              !prefs.output_dir ||
              (!pdfMode && !(
                prefs.countdown_sec >= 3 &&
                prefs.countdown_sec <= 30 &&
                Number.isInteger(prefs.countdown_sec) &&
                prefs.delay_sec >= 0.3 &&
                prefs.delay_sec <= 10
              ))
            }
            onClick={start}
          >
            実行する
          </button>
          <button disabled={!phase || phase === "stopping"} onClick={() => stop().catch(error)}>
            停止
          </button>
        </div>
        <progress
          max={phase ? progress?.total || 1 : 1}
          value={
            !phase
              ? result
                ? 1
                : 0
              : progress?.total
                ? progress.current
                : undefined
          }
        />
        <div role="status">
          {phase === "stopping"
            ? "停止リクエストを送信しました（現在の処理が終わり次第停止します…）"
            : message}
        </div>
        {result && (
          <article>
            {result.warning && <p className="warn">{result.warning}</p>}
            {[result.pdf, result.md].map(
              (path, i) =>
                path && (
                  <p className="row" key={path}>
                    {path}
                    <button
                      className="push"
                      onClick={() => openPath(path).catch(error)}
                    >
                      {i ? "Markdown" : "PDF"}を開く
                    </button>
                  </p>
                ),
            )}
            <button onClick={() => openPath(result.folder).catch(error)}>
              フォルダを開く
            </button>
          </article>
        )}
        <div className="row">
          <h3>実行ログ</h3>
          <button className="push" onClick={() => append([])}>
            クリア
          </button>
        </div>
        <pre ref={logRef}>{logs.join("\n") || "ログはありません"}</pre>
      </section>
      {modal && (
        <SettingsModal
          updater={updater}
          env={env}
          status={status}
          environment={modal === "env"}
          busy={busy}
          logs={setupLog}
          close={() => settings(undefined)}
          setup={setup}
          save={(key) => save({ google_vision_api_key: key })}
        />
      )}
    </main>
  );
}
