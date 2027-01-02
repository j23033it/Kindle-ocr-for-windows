"""Windows のモニター一覧と撮影画面を実ピクセル座標で扱う。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from typing import Optional

import mss

from src.window_activator import find_kindle_window


class _MonitorInfo(ctypes.Structure):
  _fields_ = [
    ('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT),
    ('rcWork', wintypes.RECT), ('dwFlags', wintypes.DWORD),
  ]


@dataclass(frozen=True)
class Monitor:
  key: str  # 画面を見分けるID。つなぎ直しても同じ画面なら変わらない
  name: str
  left: int
  top: int
  width: int
  height: int
  is_primary: bool

  @property
  def region(self) -> tuple[int, int, int, int]:
    return self.left, self.top, self.width, self.height

  def label(self) -> str:
    """ログやエラーに出す名前."""
    return f'メイン画面（{self.name}）' if self.is_primary else self.name

  def region_dict(self) -> dict:
    return {'left': self.left, 'top': self.top, 'width': self.width, 'height': self.height}

  def contains(self, region: tuple[int, int, int, int]) -> bool:
    x, y, w, h = region
    return (
      self.left <= x and self.top <= y
      and x + w <= self.left + self.width and y + h <= self.top + self.height
    )


def list_monitors() -> list[Monitor]:
  """接続中の画面を左から順に返す."""
  with mss.mss() as sct:
    found = sct.monitors[1:]  # 先頭は全画面をつなげた仮想画面
  monitors = []
  for m in found:
    left, top = m['left'], m['top']
    monitors.append(Monitor(
      key=m.get('unique_id') or f'{left},{top}',
      name=m.get('name') or '画面',
      left=left, top=top, width=m['width'], height=m['height'],
      is_primary=m.get('is_primary', left == 0 and top == 0),
    ))
  return sorted(monitors, key=lambda m: (m.left, m.top))


def find_kindle_monitor() -> Optional[Monitor]:
  """Kindleのウィンドウがある画面を返す。分からなければ None.

  2つの画面にまたがっているときは、広く映っているほうの画面になる。
  """
  monitors = list_monitors()  # 先に呼ぶと、mss が座標を実ピクセルに統一する
  window = find_kindle_window()
  if window is None:
    return None

  user32 = ctypes.WinDLL('user32')
  user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
  user32.MonitorFromWindow.restype = wintypes.HMONITOR
  user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MonitorInfo)]
  info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
  handle = user32.MonitorFromWindow(window._hWnd, 2)  # 2 = 最も近い画面
  if not user32.GetMonitorInfoW(handle, ctypes.byref(info)):
    return None
  origin = (info.rcMonitor.left, info.rcMonitor.top)
  return next((m for m in monitors if (m.left, m.top) == origin), None)


def resolve_monitor(key: Optional[str] = None) -> Monitor:
  """撮影する画面を決める.

  Args:
    key: Monitor.key。None なら自動（Kindleがある画面、分からなければメイン画面）

  Raises:
    RuntimeError: 指定された画面が接続されていない
  """
  if key is None:
    found = find_kindle_monitor()
    if found:
      return found
  monitors = list_monitors()
  if key is None:
    return next((m for m in monitors if m.is_primary), monitors[0])
  for m in monitors:
    if m.key == key:
      return m
  raise RuntimeError('選んだ画面が見つかりません。接続を確認して、「撮影する画面」を選び直してください。')


def get_monitor_scale(monitor: Monitor) -> float:
  """Windows の実効 DPI を倍率に換算する。"""
  try:
    lookup = ctypes.windll.user32.MonitorFromPoint
    lookup.argtypes = (wintypes.POINT, wintypes.DWORD)
    lookup.restype = wintypes.HANDLE
    point = wintypes.POINT(monitor.left + monitor.width // 2, monitor.top + monitor.height // 2)
    handle = lookup(point, 0)
    if handle:
      dpi = ctypes.windll.shcore.GetDpiForMonitor
      uint_ptr = ctypes.POINTER(wintypes.UINT)
      dpi.argtypes = (wintypes.HANDLE, ctypes.c_int, uint_ptr, uint_ptr)
      dpi.restype = ctypes.c_long
      x, y = wintypes.UINT(), wintypes.UINT()
      if dpi(handle, 0, ctypes.byref(x), ctypes.byref(y)) == 0 and x.value:
        return x.value / 96.0
  except (AttributeError, OSError, ctypes.ArgumentError):
    pass
  return 1.0
