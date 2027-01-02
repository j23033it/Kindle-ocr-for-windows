"""Windows で、画面ごとに違う拡大率を正しく扱うための設定."""

from __future__ import annotations



def enable_per_monitor_dpi():
  """座標を実ピクセルで扱うモードにする。pyautogui の import より前に呼ぶこと.

  pyautogui は import 時に「全画面がメインと同じ拡大率」とみなすモードに固定する。
  先にこちらを設定しないと、拡大率が違う画面の位置と大きさがずれる。
  """
  import ctypes
  user32 = ctypes.WinDLL('user32')
  try:
    set_context = user32.SetProcessDpiAwarenessContext
  except AttributeError:  # Windows 10 1703 より前
    return
  set_context.argtypes = [ctypes.c_void_p]
  set_context(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
