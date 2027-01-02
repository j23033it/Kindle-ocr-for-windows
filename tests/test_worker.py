import base64
import os
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from src import worker
from src.monitors import Monitor


class WorkerTests(unittest.TestCase):
  def setUp(self):
    self.output = io.StringIO()
    self.worker = worker.Worker(self.output)
    self.params = dict(run_id='r', mode='ocr_only', book_name='本', output_dir='.',
                       engine='auto', spread='auto', ocr_model='fast', delay_sec=1,
                       page_key='auto', monitor=None, region=[1, 2, 3, 4])

  def frames(self):
    return [json.loads(line) for line in self.output.getvalue().splitlines()]

  def request(self, cmd, **params):
    return json.dumps(dict(id=cmd, cmd=cmd, params=params)) + '\n'

  def test_settings_bom(self):
    from src import settings
    with tempfile.TemporaryDirectory() as tmp:
      config = Path(tmp, 'config.json')
      config.write_text('{"output_dir":"本"}', encoding='utf-8-sig')
      with patch.object(settings, 'CONFIG_FILE', config):
        self.assertEqual(settings.load(), {'output_dir': '本'})

  def test_default_output_dir(self):
    self.assertTrue(Path(worker._default_output_dir()).is_dir())

  def test_foreground(self):
    from types import SimpleNamespace
    from src import window_activator as wa
    window = SimpleNamespace(_hWnd=42)
    with patch.object(wa.ctypes.windll, 'user32') as user:
      self.assertFalse(wa._foreground(SimpleNamespace()))
      for invalid in (0, True, '42'):
        self.assertFalse(wa._foreground(SimpleNamespace(_hWnd=invalid)))
      user.GetForegroundWindow.assert_not_called()
      user.GetForegroundWindow.side_effect = [0, None, OSError(), AttributeError(), 42]
      for _ in range(4):
        self.assertFalse(wa._foreground(window))
      self.assertTrue(wa._foreground(window))
      user.GetWindowThreadProcessId.assert_not_called()
      user.GetWindowThreadProcessId.return_value = 0
      user.GetForegroundWindow.side_effect = [43, 42]
      with patch.object(wa.time, 'sleep'):
        self.assertTrue(wa._wait_foreground(window))

  def test_foreground_different_handles(self):
    from types import SimpleNamespace
    from src import window_activator as wa
    window = SimpleNamespace(_hWnd=42)
    pids = {42: 100, 43: 100}
    negative = SimpleNamespace(_hWnd=-2147483648)
    pids[wa.wintypes.HWND(negative._hWnd).value] = 100
    failed_handle = None

    def get_pid(handle, pid):
      pid._obj.value = pids[handle.value]
      return int(handle.value != failed_handle)

    with patch.object(wa.ctypes.windll, 'user32') as user:
      user.GetForegroundWindow.return_value = 43
      user.GetWindowThreadProcessId.side_effect = get_pid
      self.assertTrue(wa._foreground(window))
      self.assertTrue(wa._foreground(negative))
      failed_handle = wa.wintypes.HWND(negative._hWnd).value
      self.assertFalse(wa._foreground(negative))
      failed_handle = 42
      self.assertFalse(wa._foreground(window))
      failed_handle = None
      pids[43] = 101
      self.assertFalse(wa._foreground(window))
      pids[42] = pids[43] = 0
      self.assertFalse(wa._foreground(window))
      for failure in (OSError(), AttributeError(), [0]):
        user.GetWindowThreadProcessId.side_effect = failure
        self.assertFalse(wa._foreground(window))

  def test_kindle_process_snapshot(self):
    from src import window_activator as wa
    self.assertIsInstance(wa.is_kindle_running(), bool)

    def next_process(handle, entry):
      entry._obj.szExeFile = 'KINDLE.EXE'
      return True

    with patch.object(wa.ctypes.windll, 'kernel32') as kernel:
      kernel.CreateToolhelp32Snapshot.return_value = 42
      kernel.Process32FirstW.return_value = True
      kernel.Process32NextW.side_effect = next_process
      self.assertTrue(wa.is_kindle_running())
      kernel.CreateToolhelp32Snapshot.assert_called_once_with(2, 0)
      self.assertEqual(kernel.CloseHandle.call_args.args[0].value, 42)
      kernel.Process32FirstW.return_value = False
      self.assertFalse(wa.is_kindle_running())
      self.assertEqual(kernel.CloseHandle.call_count, 2)
      kernel.CloseHandle.reset_mock()
      for invalid in (None, 0, wa.ctypes.c_void_p(-1).value):
        with self.subTest(handle=invalid):
          kernel.CreateToolhelp32Snapshot.return_value = invalid
          self.assertFalse(wa.is_kindle_running())
          kernel.CloseHandle.assert_not_called()

  @patch('src.ocr.find_ocrmypdf', return_value='ocrmypdf')
  @patch('src.ocr._count_pdf_pages', return_value=0)
  @patch('src.ocr.subprocess.Popen')
  def test_stop_silent_ocrmypdf(self, process, *_):
    from src.ocr import run_ocr
    proc = process.return_value
    proc.wait.side_effect = [subprocess.TimeoutExpired('ocr', 3), 0]
    with patch('src.ocr.subprocess.run', side_effect=OSError) as taskkill, self.assertRaises(worker.CaptureStopped):
      run_ocr('in.pdf', 'out.pdf', language='jpn', stop_cb=lambda: True)
    self.assertEqual(process.call_args.kwargs['stdin'], subprocess.DEVNULL)
    taskkill.assert_called_once_with(
      ['taskkill', '/PID', str(proc.pid), '/T', '/F'],
      stdin=subprocess.DEVNULL, capture_output=True,
      creationflags=subprocess.CREATE_NO_WINDOW, timeout=5)
    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()

  def test_stop_during_ocr(self):
    from src import pipeline
    entered = threading.Event()
    done = threading.Event()
    send = self.worker.send
    def emit(**frame):
      send(**frame)
      if frame.get('event') == 'cancelled':
        done.set()
    self.worker.send = emit
    def ocr(*args, progress, stop_cb, **kwargs):
      entered.set()
      self.assertTrue(self.worker.stop.wait(3))
      self.assertTrue(stop_cb())
      progress(1, 2, 'OCR')
    def commands():
      yield self.request('start_run', **self.params)
      self.assertTrue(entered.wait(3))
      yield self.request('stop_run')
      self.assertTrue(done.wait(3))
    with patch.object(worker, 'preflight'), patch.object(pipeline, '_preflight'), patch.object(pipeline, 'capture_kindle', return_value=[1]), patch.object(pipeline, 'analyze_book_layout'), patch.object(pipeline, 'run_ocr_from_images', side_effect=ocr):
      self.worker.serve(commands())
    self.assertEqual(self.frames()[-1]['event'], 'cancelled')

  def test_child_stdin_is_eof_with_protocol_pipe_open(self):
    # Inject a child that reads to EOF while the worker handles ping.
    hook = """
import json, subprocess, sys
loads = json.loads
def probe(data, *args, **kwargs):
  frame = loads(data, *args, **kwargs)
  if isinstance(frame, dict) and frame.get('cmd') == 'ping':
    subprocess.run([sys.executable, '-S', '-c',
                    'import sys; assert sys.stdin.read() == ""'],
                   stdout=subprocess.PIPE, check=True, timeout=3)
    frame['id'] = 'child-exited'
  return frame
json.loads = probe
"""
    with tempfile.TemporaryDirectory() as folder:
      Path(folder, 'sitecustomize.py').write_text(hook, encoding='utf-8')
      env = dict(os.environ, PYTHONPATH=folder)
      with subprocess.Popen([sys.executable, '-m', 'src.worker'], env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            encoding='utf-8') as proc:
        try:
          proc.stdin.write(self.request('ping') + self.request('shutdown'))
          proc.stdin.flush()
          self.assertEqual(proc.wait(timeout=8), 0)
          replies = [json.loads(line) for line in proc.stdout]
          self.assertEqual([r['id'] for r in replies], ['child-exited', 'shutdown'])
          self.assertTrue(all(r['ok'] for r in replies))
        finally:
          if proc.poll() is None:
            proc.kill()

  def test_stdio(self):
    code = """
import runpy, sys, os
from src import dpi
def noisy():
  print('library noise')
  os.write(1, b'native noise')
dpi.enable_per_monitor_dpi = noisy
runpy.run_module('src.worker', run_name='__main__')
"""
    proc = subprocess.run([sys.executable, '-c', code], capture_output=True, timeout=30,
                          input=self.request('ping') + self.request('shutdown') + self.request('ping'),
                          encoding='utf-8', check=True)
    self.assertIn('native noise', proc.stderr)
    self.assertIn('library noise', proc.stderr)
    self.assertEqual([json.loads(line) for line in proc.stdout.splitlines()], [
      dict(id='ping', ok=True, result=dict(pong=True)),
      dict(id='shutdown', ok=True, result=dict(bye=True))])

  def test_preferences(self):
    data = {'existing': 1}
    with patch.object(worker.settings, 'load', return_value=data), \
         patch.object(worker.settings, 'save', side_effect=data.update), \
         patch.object(worker.settings, 'get_google_api_key', return_value='key'), \
         patch.object(worker, 'list_available_engines', return_value=[('x', 'X')]), \
         patch.object(worker, 'get_default_engine', return_value='x'), \
         patch.object(worker, 'is_kindle_running', return_value=False), \
         patch.object(worker.ocr_yomitoku, 'get_device_info', return_value=('cpu', 'CPU')), \
         patch.object(worker.ocr_yomitoku, 'is_available', return_value=False):
      self.worker.serve([self.request('get_status'), self.request('save_settings',
                         output_mode='md_only', unknown=1)])
    status, saved = [f['result'] for f in self.frames()]
    self.assertEqual(status['settings']['output_mode'], 'ocr_and_md')
    self.assertTrue(status['settings']['has_google_api_key'])
    self.assertEqual(status['default_engine'], 'x')
    self.assertEqual(saved['engines'], [dict(id='x', label='X')])
    self.assertEqual(saved['settings']['output_mode'], 'md_only')
    self.assertEqual(data, dict(existing=1, output_mode='md_only'))

  def test_validation(self):
    with patch.object(worker, 'preflight', side_effect=[None, ValueError('invalid'), ValueError('bad')]):
      self.worker.serve(['{', self.request('preflight', **self.params),
                         self.request('preflight', **self.params), self.request('start_run', **self.params)])
    error, valid, invalid, start = self.frames()
    self.assertFalse(error['ok'])
    self.assertTrue(valid['result']['valid'])
    self.assertEqual(invalid['error'], 'invalid')
    self.assertEqual(start['error'], 'bad')

  def test_monitor(self):
    monitor = Monitor('a', '画面', -1, 0, 1, 1, False)
    with patch.object(worker, 'list_monitors', return_value=[monitor]), \
         patch.object(worker, 'resolve_monitor', return_value=monitor) as resolve, \
         patch.object(worker, 'get_monitor_scale', return_value=1.5), \
         patch.object(worker, 'activate_kindle', return_value=(True, 'OK')), \
         patch.object(worker.mss, 'mss') as screen:
      grab = screen.return_value.__enter__.return_value.grab
      grab.return_value.rgb = bytes(3)
      grab.return_value.size = (1, 1)
      self.worker.serve([self.request('list_monitors'), self.request('grab_monitor_screenshot', monitor='a'),
                         self.request('activate_kindle')])
    monitors, shot, activation = [f['result'] for f in self.frames()]
    resolve.assert_called_once_with('a')
    grab.assert_called_once_with(monitor.region_dict())
    self.assertEqual(monitors[0]['scale_factor'], 1.5)
    self.assertEqual(shot['monitor'], monitors[0])
    self.assertTrue(base64.b64decode(shot['image_data_url'].split(',')[1]).startswith(b'\x89PNG'))
    self.assertTrue(activation['ok'])

  def job(self, outcome, cancel=False):
    done = threading.Event()
    send = self.worker.send

    def emit(**frame):
      send(**frame)
      if frame.get('event') in ('failed', 'finished', 'cancelled'):
        done.set()

    def pipeline(*args, progress_cb, stop_cb):
      progress_cb(1, 2, '⚠️ 1ページでOCR失敗')
      if cancel:
        self.assertTrue(stopped.wait(3))
        self.assertTrue(stop_cb())
      if isinstance(outcome, Exception):
        raise outcome
      return outcome

    stopped = threading.Event()

    def commands():
      yield self.request('start_run', **self.params)
      if cancel:
        yield self.request('start_run', **self.params)
        yield self.request('stop_run')
        stopped.set()
      self.assertTrue(done.wait(5))
      yield self.request('stop_run')

    with patch.object(self.worker, 'send', side_effect=emit), patch.object(worker, 'preflight'), \
         patch.object(worker, 'run_pipeline', side_effect=pipeline) as run:
      self.worker.serve(commands())
    config = run.call_args.args[0]
    self.assertEqual(config.region, (1, 2, 3, 4))
    self.assertEqual(config.countdown_sec, 0)
    frames = self.frames()
    self.assertTrue(frames[0]['result']['started'])
    self.assertFalse(frames[-1]['result']['stopping'])
    if cancel:
      self.assertFalse([f for f in frames if f.get('id') == 'start_run'][1]['ok'])
      self.assertTrue([f for f in frames if f.get('id') == 'stop_run'][0]['result']['stopping'])
    events = [f for f in frames if 'event' in f]
    self.assertTrue(all(f['run_id'] == 'r' and 'id' not in f for f in events))
    self.assertIn('progress', [f['event'] for f in events])
    self.assertIn('log', [f['event'] for f in events])
    return events[-1]

  def test_finished(self):
    result = self.job((Path('本.pdf'), None))
    self.assertEqual(result, dict(event='finished', run_id='r', pdf='本.pdf', md=None, warning='1ページでOCR失敗'))

  def test_failed(self):
    result = self.job(RuntimeError('boom'))
    self.assertEqual(result['event'], 'failed')
    self.assertIn('RuntimeError: boom', result['traceback'])

  def test_cancelled(self):
    self.assertEqual(self.job(RuntimeError('停止'), True)['event'], 'cancelled')

  def test_partial(self):
    result = self.job((None, Path('本.md')), True)
    self.assertEqual(result['event'], 'finished')
    self.assertEqual(result['md'], '本.md')
