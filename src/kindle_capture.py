"""Kindleアプリの自動スクリーンショット.

pyautogui + mss を使用。
- スクショ撮影 → 右キー送信 → 待機 のループ
- 直前画像と差分比較し、同一なら最終ページ判定で停止
- 画面左上端へのマウス移動で緊急停止（pyautogui FailSafe）
"""

from __future__ import annotations

import cv2
import numpy as np
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import mss
import mss.tools
import pyautogui

from src.monitors import find_kindle_monitor, resolve_monitor
from src.window_activator import temporary_kindle_monitor, activate_kindle, is_kindle_running


# 自動判定で「→」のまま進まないとき、この枚数以内なら向きが逆とみなして「←」に切り替える。
# 右綴じの本を2〜3ページ目から始めると、表紙まで戻ってから止まるので少し余裕を持たせる
AUTO_FLIP_WITHIN = 5


@dataclass
class CaptureConfig:
  total_pages: Optional[int] = None
  delay_sec: float = 1.0
  countdown_sec: int = 3
  monitor: Optional[str] = None  # Monitor.key。None は自動（Kindleがある画面）
  region: Optional[tuple[int, int, int, int]] = None  # 実ピクセル。None は画面全体
  page_key: str = 'right'  # 'auto' は「→」で始め、進まなければ「←」に切り替える
  auto_activate_kindle: bool = True
  reactivate_every_n: int = 10  # N枚ごとにKindleを再アクティベート（フォーカス奪取対策）
  max_pages: int = 10000
  retry_wait_sec: Optional[float] = None
  monitor_size: Optional[tuple[int, int]] = None


class CaptureStopped(Exception):
  """ユーザー中断."""


def _decide_capture_area(config: CaptureConfig, notify: Callable[[str], None]) -> dict:
  """撮影する画面と範囲を決めて、mss に渡す形で返す."""
  monitor = resolve_monitor(config.monitor)
  config.monitor_size = monitor.region[2:]
  region = config.region or monitor.region
  if not monitor.contains(region):
    raise RuntimeError(
      f'選んだ範囲が、撮影する画面「{monitor.label()}」の外にあります。\n'
      'Kindleを別の画面に動かしたか、画面の配置が変わった可能性があります。\n'
      '「範囲を選ぶ」で選び直すか、「リセット」で画面全体に戻してください。'
    )
  if config.monitor is not None:
    kindle_monitor = find_kindle_monitor()
    if kindle_monitor and kindle_monitor.key != monitor.key:
      notify(f'⚠️ Kindleは別の画面「{kindle_monitor.label()}」にあります')
  x, y, w, h = region
  notify(f'撮影する画面: {monitor.label()}（{w}×{h}px）')
  return {'left': x, 'top': y, 'width': w, 'height': h}


def _frame(img):
  w, h = img.size.width, img.size.height
  rgb = np.frombuffer(img.rgb, np.uint8).reshape(h, w, 3)
  gray = cv2.cvtColor(rgb[h//10:h-h//10, w//20:w-w//20], cv2.COLOR_RGB2GRAY)
  return cv2.resize(gray, (min(720, gray.shape[1]), min(480, gray.shape[0])),
                    interpolation=cv2.INTER_AREA)


def _is_same_frame(prev_frame, cur_frame):
  if prev_frame is None or prev_frame.shape != cur_frame.shape:
    return False
  diff = cv2.absdiff(prev_frame, cur_frame)
  return diff.mean() < 1 and np.count_nonzero(diff > 18) <= diff.size * .00012


def capture_kindle(
  output_dir: Path,
  config: CaptureConfig,
  progress: Optional[Callable[[int, int, str], None]] = None,
  should_stop: Optional[Callable[[], bool]] = None,
) -> list[Path]:
  """Kindleページを連続スクショ.

  Args:
    output_dir: PNG保存先
    config: キャプチャ設定
    progress: (current, total, message) を受け取るコールバック
    should_stop: True を返すとループ離脱（停止ボタン用）

  Returns:
    生成されたPNGファイルパス（順序保証）
  """
  target = resolve_monitor(config.monitor) if config.monitor else None
  warning = (lambda msg: progress(0, 0, msg)) if progress else None
  with temporary_kindle_monitor(target, 0.6, warning):
    return _capture_pages(output_dir, config, progress, should_stop)


def _capture_pages(output_dir, config, progress, should_stop):
  output_dir = Path(output_dir)
  output_dir.mkdir(parents=True, exist_ok=True)

  total = config.total_pages if config.total_pages is not None else 0
  limit = min(total, config.max_pages) if config.total_pages is not None else config.max_pages
  pyautogui.FAILSAFE = True

  # 事前チェック: Kindleが起動しているか
  if config.auto_activate_kindle:
    if not is_kindle_running():
      raise RuntimeError(
        'Kindleアプリが起動していません。\n'
        'Kindleを起動して読みたい本の1ページ目を開いてから、再度実行してください。'
      )

  if config.countdown_sec > 0:
    for i in range(config.countdown_sec, 0, -1):
      if progress:
        progress(0, total, f'{i}秒後に開始…')
      time.sleep(1.0)

  # Kindleを最前面にアクティベート（これが超重要）
  if config.auto_activate_kindle:
    ok, msg = activate_kindle()
    if progress:
      progress(0, total, msg)
    if not ok:
      raise RuntimeError(msg)
    time.sleep(0.5)  # ウィンドウ切り替え完了待ち

  def notify(message: str):
    if progress:
      progress(0, total, message)

  region = _decide_capture_area(config, notify)

  saved: list[Path] = []
  previous = None
  initial = []
  auto_key = config.page_key == 'auto'
  page_key = 'right' if auto_key else config.page_key

  with mss.mss() as sct:
    def read_turn(old, wait):
      # 変化を待ち、変化後は連続する2フレームが一致してから採用する。
      img = sct.grab(region)
      frame = _frame(img)
      if old is None:
        return img, frame
      while _is_same_frame(old, frame) and wait > 0:
        if should_stop and should_stop():
          return None
        step = min(.1, wait)
        time.sleep(step)
        wait = round(wait-step, 6)
        img = sct.grab(region)
        frame = _frame(img)
      if _is_same_frame(old, frame):
        return img, frame
      for _ in range(max(10, int(config.delay_sec*10))):
        if should_stop and should_stop():
          return None
        time.sleep(.1)
        img = sct.grab(region)
        current = _frame(img)
        if _is_same_frame(frame, current):
          return img, current
        frame = current
      raise RuntimeError('ページめくり後に画面が安定しません。撮影間隔を調整してください。')

    wait = config.retry_wait_sec
    if wait is None:
      wait = max(3.0, config.delay_sec*2)
    i = 0
    while i < limit:
      if should_stop and should_stop():
        if progress:
          progress(i, total, '中断されました')
        break

      # 定期的にKindleを再アクティベート（他アプリに奪われた場合の保険）
      if config.auto_activate_kindle and i > 0 and i % config.reactivate_every_n == 0:
        activate_kindle()
        time.sleep(0.2)

      result = read_turn(previous, wait)
      if result is None:
        return saved
      img, frame = result
      if _is_same_frame(previous, frame):
        if progress:
          progress(i, total, '最終ページ確認中…')
        if config.auto_activate_kindle:
          ok, msg = activate_kindle()
          if not ok:
            raise RuntimeError(msg)
          time.sleep(.2)
        pyautogui.press(page_key)
        time.sleep(config.delay_sec)
        result = read_turn(previous, wait)
        if result is None:
          return saved
        img, frame = result

      if _is_same_frame(previous, frame):
        if auto_key and page_key == 'right' and i <= AUTO_FLIP_WITHIN:
          if i == 1:
            page_key = 'left'
            previous = None
            initial.clear()
            saved.clear()
            i = 0
            notify('「→」で進まないため「←」に切り替えます')
            continue
          # 開始位置の1枚先まで戻り、既出ページだけなら短い左綴じ本。
          known = True
          for _ in range(len(saved)):
            if should_stop and should_stop():
              return saved
            old = frame
            pyautogui.press('left')
            time.sleep(config.delay_sec)
            result = read_turn(old, wait)
            if result is None:
              return saved
            img, frame = result
            known = any(_is_same_frame(item, frame) for item in initial)
            if not known or _is_same_frame(old, frame):
              break
          if not known:
            page_key = 'left'
            # 同じディレクトリ内で入れ替え、返却順と復旧時のファイル名を揃える。
            for first, last in zip(saved[:i//2], reversed(saved)):
              swap = first.with_suffix('.png.swap')
              if swap.exists():
                raise FileExistsError(swap)
              first.rename(swap)
              last.rename(first)
              swap.rename(last)
            notify('「←」に切り替えます')
          else:
            if progress:
              progress(i, total, f'最終ページ検出（{i}枚で停止）')
            break
        elif i == 1:
          raise RuntimeError('1ページでページめくりが効いていない可能性があります。めくりの向きやセキュリティソフトによるキー送信の制限を確認してください。')
        else:
          if progress:
            progress(i, total, f'最終ページ検出（{i}枚で停止）')
          break

      path = output_dir / f'{i:04d}.png'
      mss.tools.to_png(img.rgb, img.size, output=str(path))
      saved.append(path)
      previous = frame
      if auto_key and i < AUTO_FLIP_WITHIN:
        initial.append(frame)

      if progress:
        progress(i + 1, total, f'{i + 1}/{total} 枚キャプチャ' if total else f'{len(saved)} 枚キャプチャ済み')

      i += 1
      if i >= limit:
        break

      pyautogui.press(page_key)
      time.sleep(config.delay_sec)

  if len(saved) == config.max_pages and progress:
    progress(len(saved), total, f'⚠️ 撮影枚数の上限（{config.max_pages}枚）に到達しました')
  return saved
