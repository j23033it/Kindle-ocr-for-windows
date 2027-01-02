import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import type { Monitor } from "./api";
type Point = { x: number; y: number };
const finish = (region: number[] | null) =>
  invoke("complete_region_selection", { region });
function box(a: Point, b: Point, m: Monitor, bounds: DOMRect) {
  const x = Math.min(a.x, b.x),
    y = Math.min(a.y, b.y),
    width = Math.abs(a.x - b.x),
    height = Math.abs(a.y - b.y);
  const X = (v: number) => Math.round((v * m.width) / bounds.width),
    Y = (v: number) => Math.round((v * m.height) / bounds.height);
  return {
    style: { left: bounds.left + x, top: bounds.top + y, width, height },
    region: [
      m.left + X(x),
      m.top + Y(y),
      X(x + width) - X(x),
      Y(y + height) - Y(y),
    ],
  };
}
export default function RegionSelectorView() {
  const imgRef = useRef<HTMLImageElement>(null);
  const [data, set] = useState<{ monitor: Monitor; image_data_url: string }>();
  const [start, begin] = useState<Point>(),
    [end, move] = useState<Point>();
  useEffect(() => {
    invoke<NonNullable<typeof data>>("get_region_selector_data")
      .then(set)
      .catch(() => finish(null));
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") void finish(null);
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, []);
  if (!data) return null;
  const bounds = () => imgRef.current!.getBoundingClientRect();
  const rect = start && end && box(start, end, data.monitor, bounds());
  function point(e: React.PointerEvent) {
    const bounds = imgRef.current!.getBoundingClientRect();
    return {
      x: Math.max(0, Math.min(bounds.width, e.clientX - bounds.left)),
      y: Math.max(0, Math.min(bounds.height, e.clientY - bounds.top)),
    };
  }
  return (
    <div
      className="selector"
      onPointerDown={(e) => {
        if (e.button !== 0 || !imgRef.current?.naturalWidth) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        begin(point(e));
        move(point(e));
      }}
      onPointerMove={(e) => {
        if (start) move(point(e));
      }}
      onPointerUp={(e) => {
        if (!start) return;
        const r = box(start, point(e), data.monitor, bounds()).region;
        begin(undefined);
        if (r[2] > 20 && r[3] > 20) void finish(r);
      }}
    >
      <img ref={imgRef} draggable={false} src={data.image_data_url}
        style={{ width: "min(100vw, " + (100 * data.monitor.width / data.monitor.height) + "vh)" }} />
      {rect ? (
        <div className="crop" style={rect.style}>
          <b>
            {rect.region[2]} × {rect.region[3]} px
          </b>
        </div>
      ) : (
        <div className="shade" />
      )}
      <aside>マウスドラッグで本文エリアを選択 ｜ ESCで取消</aside>
    </div>
  );
}
