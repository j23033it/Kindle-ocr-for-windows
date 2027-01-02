"""UTF-8 JSON Lines worker. Run with python -m src.worker."""

import os
import sys
from pathlib import Path

if __name__ == '__main__':
  if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
  proto_in_fd = os.dup(0)
  devnull_fd = os.open(os.devnull, os.O_RDONLY)
  try:
    os.dup2(devnull_fd, 0)
  finally:
    os.close(devnull_fd)
  protocol_input = os.fdopen(proto_in_fd, 'r', encoding='utf-8')
  proto_fd = os.dup(1)
  os.dup2(2, 1)
  protocol_output = os.fdopen(proto_fd, 'w', encoding='utf-8', buffering=1)
  sys.stdout = sys.stderr

from src.dpi import enable_per_monitor_dpi

enable_per_monitor_dpi()

import base64
import ctypes
import json
import logging
import threading
import traceback
from ctypes import wintypes
from dataclasses import asdict
from uuid import UUID

import mss
import mss.tools

from src import ocr_yomitoku, settings
from src.kindle_capture import CaptureConfig, CaptureStopped
from src.monitors import get_monitor_scale, list_monitors, resolve_monitor
from src.ocr import get_default_engine, list_available_engines
from src.pipeline import MODES, preflight, run_pipeline
from src.upscale import UPSCALE_MODES, get_upscale_device
from src.window_activator import (activate_kindle, is_kindle_running,
                                  recover_kindle_window_backup, temporary_kindle_monitor)

DEFAULTS = dict(input_source='kindle', upscale_mode='auto', monitor='',
                output_mode='ocr_and_md', spread='auto', ocr_model='fast',
                google_vision_api_key='', python_path='')
ALLOWED = DEFAULTS.keys() | {'output_dir', 'delay_sec', 'countdown_sec', 'page_key'}


class _GUID(ctypes.Structure):
  _fields_ = [('Data1', wintypes.DWORD), ('Data2', wintypes.WORD),
              ('Data3', wintypes.WORD), ('Data4', ctypes.c_ubyte * 8)]


_FOLDERID_DESKTOP = _GUID.from_buffer_copy(UUID('B4BFCC3A-DB2C-424C-B029-7FE99A87C641').bytes_le)


def preferences():
  data = settings.load()
  values = DEFAULTS | {k: v for k, v in data.items() if k in ALLOWED}
  values['has_google_api_key'] = bool(settings.get_google_api_key().strip())
  return dict(settings=values, engines=[dict(id=k, label=v) for k, v in list_available_engines()])


def _default_output_dir() -> str:
  path = ctypes.c_wchar_p()
  try:
    lookup = ctypes.windll.shell32.SHGetKnownFolderPath
    lookup.argtypes = [ctypes.POINTER(_GUID), wintypes.DWORD, wintypes.HANDLE,
                       ctypes.POINTER(ctypes.c_wchar_p)]
    lookup.restype = ctypes.c_long
    free = ctypes.windll.ole32.CoTaskMemFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    try:
      if lookup(ctypes.byref(_FOLDERID_DESKTOP), 0, None, ctypes.byref(path)) == 0:
        if path.value and Path(path.value).is_dir():
          return path.value
    finally:
      if path:
        free(path)
  except (AttributeError, OSError):
    pass
  desktop = Path.home() / 'Desktop'
  return str(desktop if desktop.is_dir() else Path.home())


def status():
  device, label = ocr_yomitoku.get_device_info()
  _, upscale_label = get_upscale_device()
  return dict(
    upscale_device_label=upscale_label,
    **preferences(), default_engine=get_default_engine(),
    yomitoku_available=ocr_yomitoku.is_available(), yomitoku_device=device,
    yomitoku_device_label=label, kindle_running=is_kindle_running(),
    default_output_dir=_default_output_dir(),
  )


def monitor_info(monitor):
  return dict(**asdict(monitor), scale_factor=get_monitor_scale(monitor))


def validate_job(p):
  options = {key: p[key] for key in ('input_source', 'input_pdf', 'upscale_mode') if key in p}
  if options.get('upscale_mode', 'auto') not in UPSCALE_MODES:
    raise ValueError('高解像度化の設定が不正です')
  preflight(p['book_name'], Path(p['output_dir']), p['engine'], p.get('input_source', 'kindle'),
            p.get('input_pdf'), p.get('mode', p.get('output_mode', 'ocr_and_md')))
  return options


class Worker:
  def __init__(self, output):
    try:
      recover_kindle_window_backup()
    except Exception:
      logging.exception('Kindleの配置バックアップを復元できませんでした')
    self.output = output
    self.write_lock = threading.Lock()
    self.state_lock = threading.Lock()
    self.stop = None
    self.thread = None

  def send(self, **frame):
    with self.write_lock:
      print(json.dumps(frame, ensure_ascii=False), file=self.output, flush=True)

  def serve(self, stream):
    try:
      for line in stream:
        request_id = None
        try:
          request = json.loads(line)
          request_id = request['id']
          cmd = request['cmd']
          params = request.get('params', {})
          if not isinstance(params, dict):
            raise ValueError('params must be an object')
          if cmd == 'start_run':
            self.start(request_id, params)
            continue
          result = self.command(cmd, params)
          self.send(id=request_id, ok=True, result=result)
          if cmd == 'shutdown':
            break
        except Exception as exc:
          self.send(id=request_id, ok=False, error=str(exc))
    finally:
      self.stop_run()
      if self.thread:
        self.thread.join(timeout=8.0)

  def stop_run(self):
    with self.state_lock:
      if self.stop is None:
        return False
      self.stop.set()
      return True

  def command(self, cmd, params):
    if cmd == 'ping':
      return dict(pong=True)
    if cmd == 'shutdown':
      return dict(bye=True)
    if cmd == 'get_status':
      return status()
    if cmd == 'list_monitors':
      return [monitor_info(m) for m in list_monitors()]
    if cmd == 'activate_kindle':
      ok, message = activate_kindle()
      return dict(ok=ok, message=message)
    if cmd == 'grab_monitor_screenshot':
      monitor = resolve_monitor(params.get('monitor'))
      move = params.get('monitor') and params.get('auto_move_kindle', True)
      with temporary_kindle_monitor(monitor if move else None, 0.5), mss.mss() as screen:
        shot = screen.grab(monitor.region_dict())
        png = mss.tools.to_png(shot.rgb, shot.size)
      return dict(monitor=monitor_info(monitor),
                  image_data_url='data:image/png;base64,' + base64.b64encode(png).decode('ascii'))
    if cmd == 'save_settings':
      settings.save(settings.load() | {k: v for k, v in params.items() if k in ALLOWED})
      return preferences()
    if cmd == 'preflight':
      validate_job(params)
      return dict(valid=True)
    if cmd == 'stop_run':
      return dict(stopping=self.stop_run())
    raise ValueError(f'Unknown command: {cmd}')

  def start(self, request_id, p):
    # The reader is the only thread that starts jobs. Acknowledge before any event.
    with self.state_lock:
      if self.stop is not None:
        raise ValueError('既に実行中です。')
      run_id = p['run_id']
      if p['mode'] not in MODES:
        raise ValueError('出力モードが不正です。')
      folder = Path(p['output_dir'])
      options = validate_job(p)
      config = None
      if p.get('input_source') != 'pdf':
        config = CaptureConfig(delay_sec=float(p['delay_sec']), countdown_sec=0,
                               monitor=p.get('monitor') or None, page_key=p['page_key'],
                               region=tuple(p['region']) if p.get('region') is not None else None)
      args = (config, p['mode'], p['book_name'], folder, p['engine'], p['spread'], p['ocr_model'])
      stop = threading.Event()
      thread = threading.Thread(target=self.run, args=(run_id, args, stop, options), daemon=True)
      thread.start()
      self.thread = thread
      self.stop = stop
      self.send(id=request_id, ok=True, result=dict(started=True, run_id=run_id))

  def run(self, run_id, args, stop, options):
    warning = None

    def progress(current, total, message):
      nonlocal warning
      if 'ページでOCR失敗' in message:
        warning = message.split('⚠️')[-1].strip()
      self.send(event='progress', run_id=run_id, current=current, total=total, message=message)
      self.send(event='log', run_id=run_id, message=message)

    with self.state_lock:
      self.send(event='log', run_id=run_id, message='処理を開始しました。')
    try:
      pdf, md = run_pipeline(*args, progress_cb=progress, stop_cb=stop.is_set, **options)
      if stop.is_set() and not (pdf or md):
        result = dict(event='cancelled')
      else:
        result = dict(event='finished', pdf=str(pdf) if pdf else None,
                      md=str(md) if md else None, warning=warning)
    except Exception as exc:
      if stop.is_set() or isinstance(exc, CaptureStopped):
        result = dict(event='cancelled', message=str(exc))
      else:
        result = dict(event='failed', error=str(exc), traceback=traceback.format_exc())
    with self.state_lock:
      self.stop = None
      self.send(run_id=run_id, **result)


if __name__ == '__main__':
  with protocol_input:
    Worker(protocol_output).serve(protocol_input)
