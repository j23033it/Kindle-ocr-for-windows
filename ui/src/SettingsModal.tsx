import { invoke } from "@tauri-apps/api/core";
import { useEffect, useState } from "react";
import { open } from "@tauri-apps/plugin-dialog";
import { type Status, type Env, useScroll } from "./api";
import type { useUpdater } from "./useUpdater";
type Props = {
  updater: ReturnType<typeof useUpdater>;
  env?: Env;
  status?: Status;
  busy: boolean;
  logs: string[];
  environment: boolean;
  close: () => void;
  save: (key: string) => Promise<void>;
  setup: (cmd: string, args: object) => Promise<void>;
};
export default function SettingsModal({
  updater,
  env,
  status,
  busy,
  logs,
  environment,
  close,
  save,
  setup,
}: Props) {
  const [tab, switchTab] = useState(environment),
    [key, setKey] = useState(status?.settings.google_vision_api_key || ""),
    [show, toggle] = useState(false),
    [url, setUrl] = useState(""),
    [feedback, report] = useState("");
  const currentCuda = status?.yomitoku_device.toLowerCase().startsWith("cuda") ?? false;
  const [useCuda, setCuda] = useState(currentCuda);
  useEffect(() => setCuda(currentCuda), [currentCuda]);
  useEffect(() => setKey(status?.settings.google_vision_api_key || ""), [status?.settings.google_vision_api_key]);
  const ref = useScroll(logs);
  const change = (path: string) => setup("set_python_path", { path });
  const cudaIndexUrl = url.trim() || null;
  return (
    <div
      className="veil"
      onKeyDown={(e) => {
        if (e.key === "Escape") close();
      }}
    >
      <section role="dialog" aria-modal="true" className="modal">
        <div className="row">
          <h2>設定・環境</h2>
          <button autoFocus className="push" onClick={close}>
            閉じる
          </button>
        </div>
        <div className="row wrap update-settings">
          Kindle OCR {updater.badge}
          <button disabled={updater.busy || updater.checking || updater.updating} onClick={() => void updater.check()}>
            {updater.checking ? "確認中…" : "更新を確認"}
          </button>
          {updater.release && <button className="update-action" onClick={() => { updater.show(true); close(); }}>
            v{updater.release.version} の更新を表示
          </button>}
          <span role="status">{updater.notice}</span>
        </div>
        <nav>
          <button aria-pressed={!tab} onClick={() => switchTab(false)}>
            OCR詳細設定
          </button>
          <button aria-pressed={tab} onClick={() => switchTab(true)}>
            Python環境・GPU設定
          </button>
        </nav>
        {tab ? (
          <>
            <dl>
              {Object.entries({
                Python: env?.python_path,
                バージョン: env?.python_version,
                仮想環境: env?.venv ? "venv" : "未検出",
                依存パッケージ: env?.deps_ready ? "準備完了" : "未準備",
                "NVIDIA GPU": env?.nvidia_gpu || "未検出",
              }).map(([k, v]) => (
                <div key={k}>
                  <dt>{k}</dt>
                  <dd>{v || "—"}</dd>
                </div>
              ))}
            </dl>
            {busy && <button onClick={() => invoke("cancel_setup").catch(e => report(String(e)))}>中止</button>}
            <fieldset disabled={busy}>
              <label>
                <input type="checkbox" checked={useCuda} onChange={e => setCuda(e.target.checked)} />
                NVIDIA GPU (CUDA) を有効化してセットアップ
                {currentCuda ? "（現在 CUDA を使用中）" : env?.nvidia_gpu && "（検出済み " + env.nvidia_gpu + "）"}
              </label>
              <div className="row wrap">
                <button
                  className="primary"
                  onClick={() =>
                    setup("install_environment", {
                      useCuda,
                      cudaIndexUrl,
                    })
                  }
                >
                  環境を自動セットアップ / 修復
                </button>
                <button
                  onClick={async () => {
                    const path = await open({
                      multiple: false,
                      filters: [{ name: "Python", extensions: ["exe"] }],
                      directory: false,
                    });
                    if (path) void change(path);
                  }}
                >
                  既存の python.exe を選択…
                </button>
                <button onClick={() => change("")}>自動検出に戻す</button>
              </div>
              <label>
                CUDA インデックス URL（任意）
                <input
                  type="url"
                  value={url}
                  onChange={(e) => setUrl(e.target.value)}
                  placeholder="https://download.pytorch.org/whl/cu128"
                />
              </label>
              <div className="row">
                <button
                  disabled={!env?.python_exists}
                  onClick={() =>
                    setup("setup_cuda", { enableCuda: true, cudaIndexUrl })
                  }
                >
                  NVIDIA GPU (CUDA) を有効化
                </button>
                <button
                  disabled={!env?.python_exists}
                  onClick={() =>
                    setup("setup_cuda", { enableCuda: false, cudaIndexUrl })
                  }
                >
                  CPU版に戻す
                </button>
              </div>
            </fieldset>
            <pre ref={ref}>
              {logs.join("\n") || "セットアップログがここに表示されます"}
            </pre>
          </>
        ) : (
          <>
            <h3>Google Cloud Vision</h3>
            <label>
              API キー
              <div className="row">
                <input
                  type={show ? "text" : "password"}
                  disabled={!status || busy}
                  value={key}
                  onChange={(e) => setKey(e.target.value)}
                />
                <button onClick={() => toggle(!show)}>
                  {show ? "隠す" : "表示"}
                </button>
                <button
                  disabled={busy || !status}
                  className="primary"
                  onClick={() =>
                    save(key.trim())
                      .then(() => report("保存しました"))
                      .catch((e) => report(String(e)))
                  }
                >
                  保存
                </button>
              </div>
            </label>
            {feedback}
            <details>
              <summary>API キーの取得手順</summary>Google Cloud
              コンソールでプロジェクトを選び、課金と Cloud Vision API
              を有効にします。「API とサービス」→「認証情報」から API
              キーを作成し、利用先を Cloud Vision API
              に制限してください。キーはこの PC
              の設定ファイルに平文で保存されます。
            </details>
            <h3>Yomitoku</h3>
            <p>
              {status?.yomitoku_available
                ? "導入済み · " + status.yomitoku_device_label
                : "未導入または未確認"}
            </p>
          </>
        )}
      </section>
    </div>
  );
}
