import { useEffect, useRef, useState } from "react";
import { listen } from "@tauri-apps/api/event";
import { checkForUpdate, getAppVersion, installUpdate, type UpdateCheckResult, type UpdateProgress } from "./api";

export function useUpdater(busy: boolean) {
  const [version, setVersion] = useState("");
  const [release, setRelease] = useState<UpdateCheckResult>();
  const [visible, show] = useState(false);
  const [checking, setChecking] = useState(false);
  const [updating, setUpdating] = useState(false);
  const [notice, report] = useState("");
  const [progress, setProgress] = useState<UpdateProgress>();
  const startup = useRef(false);

  async function check(silent = false) {
    setChecking(true);
    report("");
    try {
      const result = await checkForUpdate();
      setVersion(result.current_version);
      setRelease(result.available ? result : undefined);
      show(result.available);
      if (!silent && !result.available) report(`最新バージョン（v${result.current_version}）です`);
    } catch (error) {
      if (!silent) report(`更新を確認できませんでした。 ${error}`);
    } finally {
      setChecking(false);
    }
  }

  useEffect(() => {
    if (!startup.current) {
      startup.current = true;
      void getAppVersion().then(setVersion).catch(() => {});
      void check(true);
    }
    const subscription = listen<UpdateProgress>("update-progress", e => setProgress(e.payload));
    return () => { void subscription.then(off => off()); };
  }, []);

  async function install() {
    setUpdating(true);
    setProgress(undefined);
    report("");
    try {
      await installUpdate();
    } catch (error) {
      report(`更新できませんでした。 ${error}`);
      setUpdating(false);
    }
  }

  const badge = version && <span className="version">v{version}</span>;
  const button = <button disabled={busy || checking || updating} className={release ? "update-action" : ""}
    onClick={() => release ? show(true) : void check()}>
    {checking ? "確認中…" : release ? `v${release.version} に更新` : "更新を確認"}
  </button>;

  function card() {
    return <>
      {notice && <p className="update-notice" role="status">{notice}</p>}
      {release && visible && <section className="update-card">
        <h2>新しいバージョン v{release.version} が利用可能です（現在: v{version}）</h2>
        {release.body && <p className="release-notes">{release.body}</p>}
        {busy && <p className="warn">キャプチャ・OCR処理や環境セットアップが完了してから更新できます。</p>}
        {updating && <Download progress={progress} />}
        <div className="row wrap">
          <button className="update-action" disabled={busy || updating || checking} onClick={install}>
            今すぐアップデートして再起動
          </button>
          <button disabled={updating} onClick={() => show(false)}>あとで</button>
        </div>
      </section>}
    </>;
  }
  return { busy, badge, button, card, updating, checking, notice, release, show, check };
}

function Download({ progress }: { progress?: UpdateProgress }) {
  if (progress?.stage === "installing") return <p role="status">インストール中…まもなく再起動します</p>;
  const { downloaded = 0, total } = progress ?? {};
  const mb = (bytes: number) => (bytes / 1048576).toFixed(1);
  const percent = total ? Math.min(100, Math.floor(downloaded * 100 / total)) : undefined;
  return <div>
    <p>ダウンロード中… {mb(downloaded)} MB{total ? ` / ${mb(total)} MB（${percent}%）` : ""}</p>
    <progress aria-label="ダウンロード進捗" max={100} value={percent} />
  </div>;
}
