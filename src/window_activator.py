"""Windows で Kindle を最前面に移動する。

これがないと、矢印キーが別アプリ（オーバーレイ表示中のPython自身など）に
送られてしまい、Kindleのページが進まない。
"""

from __future__ import annotations

import ctypes
import json
import logging
from pathlib import Path
from ctypes import wintypes
from contextlib import contextmanager
import time
from typing import Optional


class PROCESSENTRY32W(ctypes.Structure):
  _fields_ = [
    ('dwSize', wintypes.DWORD),
    ('cntUsage', wintypes.DWORD),
    ('th32ProcessID', wintypes.DWORD),
    ('th32DefaultHeapID', ctypes.c_size_t),
    ('th32ModuleID', wintypes.DWORD),
    ('cntThreads', wintypes.DWORD),
    ('th32ParentProcessID', wintypes.DWORD),
    ('pcPriClassBase', wintypes.LONG),
    ('dwFlags', wintypes.DWORD),
    ('szExeFile', wintypes.WCHAR * wintypes.MAX_PATH),
  ]


def is_kindle_running() -> bool:
  kernel = ctypes.windll.kernel32
  snapshot = kernel.CreateToolhelp32Snapshot
  snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
  snapshot.restype = wintypes.HANDLE
  for walk in (kernel.Process32FirstW, kernel.Process32NextW):
    walk.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    walk.restype = wintypes.BOOL
  TH32CS_SNAPPROCESS = 0x2
  INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
  handle = snapshot(TH32CS_SNAPPROCESS, 0)
  if handle in (None, 0, INVALID_HANDLE_VALUE):
    return False
  try:
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    more = kernel.Process32FirstW(handle, ctypes.byref(entry))
    while more:
      if entry.szExeFile.lower() == 'kindle.exe':
        return True
      more = kernel.Process32NextW(handle, ctypes.byref(entry))
    return False
  finally:
    kernel.CloseHandle(wintypes.HANDLE(handle))


def _is_kindle_hwnd(handle):
  kernel = ctypes.windll.kernel32
  pid = wintypes.DWORD()
  if not ctypes.windll.user32.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(pid)):
    return False
  kernel.OpenProcess.restype = wintypes.HANDLE
  process = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
  if not process:
    return False
  try:
    path = ctypes.create_unicode_buffer(32768)
    length = wintypes.DWORD(len(path))
    return bool(kernel.QueryFullProcessImageNameW(wintypes.HANDLE(process), 0, path, ctypes.byref(length))
                and Path(path.value).name.casefold() == 'kindle.exe')
  finally:
    kernel.CloseHandle(wintypes.HANDLE(process))


def find_kindle_window():
  """Windows でKindleのウィンドウを探す（pygetwindow のウィンドウ、なければ None）."""
  import pygetwindow as gw
  # このアプリ自身（タイトルが 'Kindle OCR'）は除外する
  all_windows = [w for w in gw.getAllWindows() if not (w.title or '').startswith('Kindle OCR')]
  verified = [w for w in all_windows if w.title and isinstance(getattr(w, '_hWnd', None), int)
              and _is_kindle_hwnd(w._hWnd)]
  # タイトル先頭が "Kindle" or "Amazon Kindle" のウィンドウを優先
  candidates = [w for w in verified if w.title and (
    w.title.startswith('Kindle') or w.title.startswith('Amazon Kindle')
    or ' - Kindle' in w.title  # "BookTitle - Kindle" 形式
  )]
  if not candidates:
    # フォールバック: タイトルに Kindle を含む（誤マッチもあり得る）
    candidates = [w for w in verified if w.title and 'Kindle' in w.title]
  return candidates[0] if candidates else (verified[0] if verified else None)


class _Placement(ctypes.Structure):
  _fields_ = [('length', wintypes.UINT), ('flags', wintypes.UINT), ('showCmd', wintypes.UINT),
              ('ptMinPosition', wintypes.POINT), ('ptMaxPosition', wintypes.POINT),
              ('rcNormalPosition', wintypes.RECT)]


def get_kindle_window_state() -> Optional[dict]:
  if not is_kindle_running():
    return None
  window = find_kindle_window()
  if window is None:
    return None
  placement = _Placement(length=ctypes.sizeof(_Placement))
  if not ctypes.windll.user32.GetWindowPlacement(wintypes.HWND(window._hWnd), ctypes.byref(placement)):
    raise ctypes.WinError()
  return dict(hwnd=window._hWnd, placement=placement)


def restore_kindle_window_state(state) -> None:
  if not state:
    return
  user = ctypes.windll.user32
  hwnd = wintypes.HWND(state['hwnd'])
  if user.IsWindow(hwnd) and _is_kindle_hwnd(state['hwnd']):
    user.ShowWindow(hwnd, 9)  # SW_RESTORE before restoring maximized placement
    # Reapply the bounds after the first placement changes monitor DPI.
    for _ in range(2):
      if not user.SetWindowPlacement(hwnd, ctypes.byref(state['placement'])):
        raise ctypes.WinError()


def _covers_monitor(hwnd, monitor):
  rect = wintypes.RECT()
  if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
    return False
  x, y, w, h = monitor.region
  width = max(0, min(x+w, rect.right) - max(x, rect.left))
  height = max(0, min(y+h, rect.bottom) - max(y, rect.top))
  return width * height >= .85 * w * h


def move_kindle_to_monitor(monitor) -> tuple[bool, str]:
  try:
    window = find_kindle_window()
    if window is None:
      return False, 'Kindleが見つかりません'
    user = ctypes.windll.user32
    hwnd = wintypes.HWND(window._hWnd)
    x, y, w, h = monitor.region
    user.ShowWindow(hwnd, 1)  # SW_SHOWNORMAL
    if not user.MoveWindow(hwnd, x+w//8, y+h//8, 3*w//4, 3*h//4, True):
      raise ctypes.WinError()
    user.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
    ok, message = activate_kindle()
    if not ok:
      return False, message
    if not _covers_monitor(window._hWnd, monitor):
      return False, 'Kindleを指定画面に最大化できませんでした'
    return True, f'Kindleを{monitor.label()}に表示しました'
  except Exception as exc:
    return False, f'Kindleの画面移動に失敗しました: {exc}'


_BACKUP = Path.home() / '.kindle-ocr/kindle_window_backup.json'


def recover_kindle_window_backup():
  if not _BACKUP.exists():
    return
  try:
    data = json.loads(_BACKUP.read_text(encoding='utf-8'))
    if type(data['hwnd']) is not int or data['hwnd'] <= 0:
      raise ValueError('invalid HWND')
    raw = bytes.fromhex(data['placement'])
    if len(raw) != ctypes.sizeof(_Placement):
      raise ValueError('invalid placement size')
    placement = _Placement.from_buffer_copy(raw)
    if placement.length != len(raw):
      raise ValueError('invalid placement length')
  except (ValueError, TypeError, KeyError, OverflowError) as exc:
    logging.warning('Kindleの配置バックアップが破損しているため削除します: %s', exc)
    _BACKUP.unlink(missing_ok=True)
    return
  if _is_kindle_hwnd(data['hwnd']):
    restore_kindle_window_state(dict(hwnd=data['hwnd'], placement=placement))
  _BACKUP.unlink(missing_ok=True)


@contextmanager
def temporary_kindle_monitor(monitor, delay, warning=None):
  from src.monitors import find_kindle_monitor
  if monitor:
    recover_kindle_window_backup()
  state = get_kindle_window_state() if monitor else None
  if state:
    current = find_kindle_monitor()
    if (current and current.key == monitor.key and state['placement'].showCmd not in (2, 6, 7, 11)
        and _covers_monitor(state['hwnd'], monitor)):
      state = None
  if not state:
    yield
    return
  _BACKUP.parent.mkdir(parents=True, exist_ok=True)
  tmp = _BACKUP.with_suffix('.tmp')
  tmp.write_text(json.dumps(dict(hwnd=state['hwnd'], placement=bytes(state['placement']).hex())),
                 encoding='utf-8')
  tmp.replace(_BACKUP)
  try:
    ok, message = move_kindle_to_monitor(monitor)
    if not ok:
      raise RuntimeError(message)
    time.sleep(delay)
    yield
  finally:
    for attempt in range(3):
      try:
        restore_kindle_window_state(state)
        _BACKUP.unlink(missing_ok=True)
        break
      except Exception as exc:
        if attempt < 2:
          time.sleep(.1)
          continue
        message = f'⚠️ Kindleの配置を復元できませんでした: {exc}'
        if warning:
          try:
            warning(message)
            break
          except Exception:
            pass
        logging.warning(message)


def _foreground(w):
  try:
    hwnd = getattr(w, '_hWnd', None)
    if type(hwnd) is not int or not hwnd:
      return False
    user = ctypes.windll.user32
    user.GetForegroundWindow.restype = wintypes.HWND
    front = user.GetForegroundWindow()
    if not front:
      return False
    if front == hwnd:
      return True

    get_pid = user.GetWindowThreadProcessId
    front_pid = wintypes.DWORD()
    target_pid = wintypes.DWORD()
    if not get_pid(wintypes.HWND(front), ctypes.byref(front_pid)):
      return False
    if not get_pid(wintypes.HWND(hwnd), ctypes.byref(target_pid)):
      return False
    return front_pid.value != 0 and front_pid.value == target_pid.value
  except (AttributeError, OSError):
    return False


def _wait_foreground(w, timeout=0.3, interval=0.05):
  deadline = time.monotonic() + timeout
  while not _foreground(w):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
      return False
    time.sleep(min(interval, remaining))
  return True


def activate_kindle() -> tuple[bool, str]:
  """Kindle を前面に移動し、成否とメッセージを返す。"""
  try:
    w = find_kindle_window()
    if w is None:
      return False, (
        'Kindleウィンドウが見つかりません。\n'
        'Amazon Kindle for PC を起動して読みたい本を開いてください。'
      )
    try:
      if w.isMinimized:
        w.restore()
    except Exception:
      pass
    try:
      w.activate()
      if not _wait_foreground(w):
        raise RuntimeError('前面化失敗')
    except Exception:
      # pywin32 の SetForegroundWindow が失敗するケースがある（フォーカス窃取防止）
      # 代替: ウィンドウをいったん最小化→復元でフォーカスを取る
      try:
        w.minimize()
        w.restore()
      except Exception:
        pass
      if not _wait_foreground(w):
        return False, 'Kindleを手動で最前面にしてください'
    return True, f'Kindleウィンドウ「{w.title}」を最前面に切り替えました'
  except ImportError:
    return False, 'pygetwindow が未インストール。pip install pygetwindow を実行してください。'
  except Exception as e:
    return False, f'Kindleアクティベート失敗: {e}'
