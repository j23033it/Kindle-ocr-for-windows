import { invoke } from "@tauri-apps/api/core";
import { useEffect, useRef } from "react";
export type Monitor = {
  key: string;
  name: string;
  is_primary: boolean;
  scale_factor: number;
  width: number;
  height: number;
  left: number;
  top: number;
};
export type Env = {
  python_path: string;
  python_version: string;
  python_exists: boolean;
  venv: boolean;
  nvidia_gpu: string | null;
  deps_ready: boolean;
};
export type Prefs = {
  input_source: string;
  monitor: string;
  upscale_mode: string;
  output_mode: string;
  spread: string;
  ocr_model: string;
  google_vision_api_key: string;
  output_dir?: string;
  page_key?: string;
  countdown_sec?: number;
  delay_sec?: number;
};
export type Status = {
  settings: Prefs;
  engines: { id: string; label: string }[];
  default_engine: string;
  default_output_dir: string;
  kindle_running: boolean;
  upscale_device_label: string;
  yomitoku_available: boolean;
  yomitoku_device: string;
  yomitoku_device_label: string;
};
export const worker = <T = void>(name: string, params: object = {}) =>
  invoke<T>("worker_" + name, { params });
export function useScroll(lines: string[]) {
  const ref = useRef<HTMLPreElement>(null);
  useEffect(() => {
    if (ref.current) ref.current.scrollTop = ref.current.scrollHeight;
  }, [lines]);
  return ref;
}

export type UpdateCheckResult = {
  available: boolean;
  current_version: string;
  version: string | null;
  body: string | null;
  date: string | null;
};
export type UpdateProgress = {
  stage: "downloading" | "installing";
  downloaded: number;
  total: number | null;
};
export const getAppVersion = () => invoke<string>("get_app_version");
export const checkForUpdate = () => invoke<UpdateCheckResult>("check_for_update");
export const installUpdate = () => invoke<void>("install_update");
