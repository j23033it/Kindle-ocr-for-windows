import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
const finish = (cancelled: boolean) =>
  invoke("finish_countdown", { cancelled, runId: new URLSearchParams(location.search).get("runId") });
export default function CountdownView() {
  const [timer, set] = useState<{ seconds: number; message: string }>();
  useEffect(() => {
    invoke<NonNullable<typeof timer>>("get_countdown_data").then(set);
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") void finish(true);
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, []);
  useEffect(() => {
    if (!timer) return;
    const id = setTimeout(
      () =>
        timer.seconds
          ? set({ ...timer, seconds: timer.seconds - 1 })
          : void finish(false),
      timer.seconds ? 1000 : 500,
    );
    return () => clearTimeout(id);
  }, [timer]);
  return (
    timer && (
      <div className="timer">
        {timer.message}
        <strong>{timer.seconds || "開始！"}</strong>
        <p>緊急停止はマウスを画面の左上端へ</p>
        <button onClick={() => finish(true)}>キャンセル （Esc）</button>
      </div>
    )
  );
}
