import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image
import pymupdf
import sys
import subprocess
import threading
try:
  import torch
except Exception:
  torch = None

from src import ocr, pdf_input, pipeline, upscale, window_activator as windows, worker
from src.kindle_capture import CaptureStopped


class PdfUpscaleTests(unittest.TestCase):
  def setUp(self):
    temp = tempfile.TemporaryDirectory()
    self.addCleanup(temp.cleanup)
    self.root = Path(temp.name)
    backup = patch.object(windows, '_BACKUP', self.root / 'backup.json')
    backup.start()
    self.addCleanup(backup.stop)
    self.png = self.root / 'original.png'
    self.jpg = self.root / 'display.jpg'
    Image.new('RGB', (600, 400), 'white').save(self.png)
    Image.new('RGB', (1200, 800), 'gray').save(self.jpg)
    self.pdf = self.root / 'book_OCR.pdf'
    with pymupdf.open() as doc:
      page = doc.new_page(width=300, height=200)
      page.insert_image(page.rect, filename=str(self.png))
      doc.new_page(width=800, height=500)
      doc.save(self.pdf)

  def test_native_and_vector(self):
    progress = Mock()
    pages = pdf_input.extract_pdf_pages(self.pdf, self.root / 'out', progress)
    self.assertEqual([p.name for p in pages], ['0000.png', '0001.png'])
    for path, size in zip(pages, [(600, 400), (3334, 2084)]):
      with Image.open(path) as image:
        self.assertEqual(image.size, size)
    progress.assert_called_with(2, 2, 'PDF読み込み中: 2/2 ページ')

  def test_invalid_and_cancel(self):
    with self.assertRaises(ValueError):
      pdf_input.extract_pdf_pages(self.png, self.root)
    with self.assertRaises(CaptureStopped):
      pdf_input.extract_pdf_pages(self.pdf, self.root, stop_cb=lambda: True)

  def test_preflight(self):
    with self.assertRaisesRegex(ValueError, '入力PDFと'):
      pipeline.preflight('book', self.root, 'auto', 'pdf', self.pdf)
    with self.assertRaisesRegex(ValueError, '選択'):
      pipeline.preflight('book', self.root, 'auto', 'pdf')
    with patch.object(pipeline, 'list_available_engines', return_value=[('dummy', '')]):
      pipeline.preflight('book', self.root, 'dummy', 'pdf', self.pdf, 'md_only')

  def test_decision(self):
    large = self.root / 'large.png'
    Image.new('RGB', (2600, 10)).save(large)
    decide = upscale.should_upscale
    for device in ('cuda', 'cpu'):
      with patch.object(upscale, 'is_torch_available', return_value=True), patch.object(upscale, 'get_upscale_device', return_value=(device, device)):
        self.assertEqual(decide([self.png], 'auto', 'ocr_only')[0], device != 'cpu')
        self.assertFalse(decide([large], 'auto', 'ocr_only')[0])
        self.assertFalse(decide([large], 'on', 'md_only')[0])
        self.assertTrue(decide([large], 'on', 'ocr_only')[0])
        self.assertFalse(decide([self.png], 'off', 'ocr_only')[0])

  @unittest.skipUnless(torch, 'PyTorch未導入')
  def test_tiled_odd_dimensions(self):
    image = Image.frombytes('RGB', (11, 9), os.urandom(11*9*3))
    net = torch.nn.Upsample(scale_factor=2, mode='nearest')
    result = upscale._infer(image, net, 'cpu', None, tile_size=4, tile_pad=2)
    self.assertEqual(result.size, (22, 18))
    self.assertEqual(result.tobytes(), image.resize(result.size, Image.Resampling.NEAREST).tobytes())

  def test_interrupted_download(self):
    dest = self.root / 'model' / 'test.pth'
    response = io.BytesIO(b'partial')
    response.headers = {}
    with patch.dict(os.environ, KINDLE_OCR_UPSCALE_MODEL_PATH=str(dest)), \
         patch.object(upscale, 'urlopen', return_value=response), self.assertRaises(CaptureStopped):
      upscale._weights(Mock(), Mock(side_effect=[False, True]))
    self.assertEqual(list(dest.parent.iterdir()), [])

  def test_original_ocr_and_display(self):
    target = self.root / 'out.pdf'
    def insert(page, path, *args):
      self.assertEqual(path, self.png)
      page.insert_text((30, 30), 'original')
    with patch('src.settings.get_google_api_key', return_value='test'), \
         patch('src.ocr_google_vision.insert_page', side_effect=insert):
      ocr.run_ocr_from_images([self.png], target, engine=ocr.ENGINE_GOOGLE_VISION,
                              display_images=[self.jpg])
    with pymupdf.open(target) as doc:
      self.assertEqual(doc[0].rect, pymupdf.Rect(0, 0, 600, 400))
      self.assertEqual(doc[0].get_images()[0][2:4], (1200, 800))
      self.assertIn('original', doc[0].get_text())

  def test_tesseract_replacement(self):
    target = self.root / 'out.pdf'
    def recognize(raw, dest, **options):
      self.assertTrue(options['high_quality'])
      self.assertFalse(options['deskew'])
      with pymupdf.open(raw) as doc:
        doc[0].insert_text((20, 20), 'recognized')
        doc.save(dest)
      return dest
    with patch.object(ocr, 'run_ocr', side_effect=recognize):
      ocr.run_ocr_from_images([self.png], target, engine=ocr.ENGINE_TESSERACT, language='eng',
                              display_images=[self.jpg])
    with pymupdf.open(target) as doc:
      self.assertIn('recognized', doc[0].get_text())
      self.assertEqual(doc[0].get_images()[0][2:4], (1200, 800))

  def test_pdf_cleanup_on_error(self):
    with patch.object(pipeline, '_preflight'), patch.object(pipeline, 'analyze_book_layout'), \
         patch.object(pipeline, 'run_ocr_from_images', side_effect=CaptureStopped()) as run, \
         self.assertRaises(CaptureStopped):
      pipeline.run_pipeline(None, 'ocr_only', 'out', self.root, 'auto', 'auto', 'fast',
                            Mock(), None, 'pdf', self.pdf, 'off')
    self.assertFalse(run.call_args.args[0][0].parent.parent.exists())
    self.assertTrue(self.pdf.exists())

  def test_restore_on_exception(self):
    state = dict(hwnd=42, placement=windows._Placement())
    with patch('src.monitors.find_kindle_monitor', return_value=None), \
         patch.object(windows, 'get_kindle_window_state', return_value=state), \
         patch.object(windows, 'move_kindle_to_monitor', return_value=(True, 'ok')), \
         patch.object(windows, 'restore_kindle_window_state') as restore, self.assertRaises(CaptureStopped):
      with windows.temporary_kindle_monitor(Mock(), 0):
        raise CaptureStopped()
    restore.assert_called_once_with(state)

  def test_pdf_worker_needs_no_capture_params(self):
    service = worker.Worker(io.StringIO())
    params = dict(input_source='pdf', input_pdf=str(self.pdf), output_dir=str(self.root),
                  mode='ocr_only', book_name='out', run_id='test', engine='auto',
                  spread='auto', ocr_model='fast', upscale_mode='off')
    with patch.object(worker, 'preflight'), patch.object(worker.threading, 'Thread') as thread:
      service.start('id', params)
    _, args, _, options = thread.call_args.kwargs['args']
    self.assertIsNone(args[0])
    self.assertEqual(options['input_pdf'], str(self.pdf))

  def test_without_torch(self):
    subprocess.run([sys.executable, '-c', """
import sys
sys.modules['torch'] = None
from src import upscale, pipeline, worker
assert upscale.get_upscale_device()[0] == 'cpu'
assert not upscale.should_upscale([], 'auto', 'ocr_only')[0]
try:
  upscale.should_upscale([], 'on', 'ocr_only')
except RuntimeError as exc:
  assert 'PyTorch' in str(exc)
else:
  raise AssertionError
"""], check=True)

  def test_shutdown_joins(self):
    service = worker.Worker(io.StringIO())
    service.stop = threading.Event()
    restored = threading.Event()
    def run():
      try:
        service.stop.wait(2)
      finally:
        threading.Event().wait(.03)
        restored.set()
    service.thread = threading.Thread(target=run)
    service.thread.start()
    service.serve([])
    self.assertTrue(restored.is_set())

  def test_auto_mixed_and_fallback(self):
    pages = []
    for i, size in enumerate([(1920, 1080), (1500, 2600), (2560, 1440), (1600, 2000)]):
      path = self.root / f'{i}.png'
      Image.new('L', size).save(path)
      pages.append(path)
    services = Mock()
    progress = Mock()
    args = (None, 'ocr_only', 'out', self.root, 'auto', 'auto', 'fast', progress, None, 'pdf', self.pdf)
    with patch.object(upscale, 'is_torch_available', return_value=True), \
         patch.object(upscale, 'get_upscale_device', return_value=('cuda', 'CUDA')), \
         patch.object(pipeline, 'extract_pdf_pages', return_value=pages) as extract, \
         patch.object(pipeline, 'upscale_images', return_value=[self.jpg, self.jpg]) as enhance:
      self.assertFalse(upscale.should_upscale([self.png], 'auto', 'ocr_only', (3840, 2160))[0])
      self.assertTrue(upscale.should_upscale([self.png], 'auto', 'ocr_only', (2560, 1440))[0])
      run = pipeline.Pipeline(services).run_pipeline
      run(*args)
      self.assertEqual(enhance.call_args.args[0], pages[::2])
      self.assertEqual(services.run_ocr_from_images.call_args.kwargs['display_images'],
                       [self.jpg, pages[1], self.jpg, pages[3]])
      enhance.side_effect = OSError('offline')
      run(*args)
      self.assertIsNone(services.run_ocr_from_images.call_args.kwargs['display_images'])
      self.assertIn('offline', str(progress.call_args_list))
      enhance.side_effect = CaptureStopped()
      with self.assertRaises(CaptureStopped):
        run(*args)
      extract.reset_mock()
      with patch.object(pipeline, 'ensure_model', side_effect=RuntimeError('model')), self.assertRaises(RuntimeError):
        run(*args, 'on')
      extract.assert_not_called()

  def test_model_cache(self):
    import hashlib
    path = self.root / '.kindle-ocr/models/RealESRGAN_x2plus.pth'
    path.parent.mkdir(parents=True)
    def download(*args, **kwargs):
      response = io.BytesIO(b'good')
      response.headers = {}
      return response
    with patch.dict(os.environ, KINDLE_OCR_UPSCALE_MODEL_PATH=''), patch.object(Path, 'home', return_value=self.root), \
         patch.object(upscale, 'MODEL_SHA256', hashlib.sha256(b'good').hexdigest()), \
         patch.object(upscale, 'urlopen', side_effect=download) as fetch, \
         patch.object(upscale, 'is_torch_available', return_value=True), \
         patch.object(upscale, 'get_upscale_device', return_value=('cpu', 'CPU')), \
         patch.object(upscale, '_model') as load:
      path.write_bytes(b'bad')
      upscale.ensure_model()
      fetch.assert_called_once()
      self.assertEqual(path.read_bytes(), b'good')
      fetch.reset_mock()
      load.side_effect = ValueError('invalid state')
      with self.assertRaises(ValueError):
        upscale.ensure_model()
      fetch.assert_not_called()
      self.assertEqual(path.read_bytes(), b'good')
      path.unlink(missing_ok=True)
      with patch.object(upscale, 'MODEL_SHA256', 'wrong'), self.assertRaisesRegex(RuntimeError, 'SHA-256'):
        upscale._weights(None, None)
      self.assertFalse(list(path.parent.iterdir()))

  def test_mixed_pages(self):
    def png(w, h):
      buf = io.BytesIO()
      Image.new('L', (w, h), 128).save(buf, 'PNG')
      return buf.getvalue()

    source = self.root / 'mixed.pdf'
    with pymupdf.open() as doc:
      for fraction, dpi in [(.35, 100), (.01, 100), (1, 72)]:
        page = doc.new_page(width=595, height=842)
        rect = pymupdf.Rect(0, 0, 595, 842 * fraction)
        page.insert_image(rect, stream=png(round(595*dpi/72), round(rect.height*dpi/72)),
                          keep_proportion=False)
        page.insert_text((10, 50), 'Title')
      page = doc.new_page(width=595, height=842)
      xref = page.insert_image(page.rect, stream=png(826, 1169), keep_proportion=False)
      mask = doc.get_new_xref()
      doc.update_object(mask, '<< /Type /XObject /Subtype /Image /Width 2480 /Height 3508 '
                              '/ColorSpace /DeviceGray /BitsPerComponent 8 >>')
      doc.update_stream(mask, bytes(2480 * 3508))
      doc.xref_set_key(xref, 'SMask', f'{mask} 0 R')
      page = doc.new_page(width=960, height=540)
      page.insert_image(page.rect, stream=png(1920, 1080))
      page.insert_text((10, 50), 'OCR', render_mode=3)
      page = doc.new_page(width=595, height=842)
      page.insert_image(page.rect, stream=png(1240, 1754), keep_proportion=False)
      page.insert_image((0, 0, 36, 36), stream=png(600, 600))
      for dpi in (100, 150):
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=png(round(595*dpi/72), round(842*dpi/72)),
                          keep_proportion=False)
        tile = png(400, 500)
        for i in range(20):
          x, y = (i % 4) * 144, (i // 4) * 156
          page.insert_image((x, y, x + 96, y + 120), stream=tile)
      doc.save(source)
    pages = pdf_input.extract_pdf_pages(source, self.root)
    self.assertEqual(len(pages), 8)
    for path, expected in zip(pages, [3508]*4 + [1920, 1754, 3508, 3508]):
      with self.subTest(page=path.name), Image.open(path) as image:
        self.assertAlmostEqual(max(image.size), expected, delta=2)

  def test_indirect_smask_dimensions(self):
    source = self.root / 'indirect-mask.pdf'
    with pymupdf.open() as doc:
      page = doc.new_page(width=432, height=576)
      buf = io.BytesIO()
      Image.new('L', (600, 800)).save(buf, 'PNG')
      xref = page.insert_image(page.rect, stream=buf.getvalue())
      width = doc.get_new_xref()
      doc.update_object(width, '1800')
      height = doc.get_new_xref()
      doc.update_object(height, '2400')
      mask = doc.get_new_xref()
      doc.update_object(mask, f'<< /Type /XObject /Subtype /Image /Width {width} 0 R '
                              f'/Height {height} 0 R /ColorSpace /DeviceGray /BitsPerComponent 8 >>')
      doc.update_stream(mask, bytes(1800 * 2400))
      doc.xref_set_key(xref, 'SMask', f'{mask} 0 R')
      doc.save(source)
    with pymupdf.open(source) as doc:
      self.assertEqual(pdf_input._smask_size(doc, mask), (1800, 2400))
    path, = pdf_input.extract_pdf_pages(source, self.root)
    with Image.open(path) as image:
      self.assertEqual(image.size, (1800, 2400))

  def test_restore_twice(self):
    user = Mock()
    with patch.object(windows, '_is_kindle_hwnd', return_value=True), \
         patch.object(windows.ctypes, 'windll', Mock(user32=user)):
      windows.restore_kindle_window_state(dict(hwnd=42, placement=windows._Placement()))
    self.assertEqual(user.SetWindowPlacement.call_count, 2)

  def test_same_monitor_and_broken_backup(self):
    state = dict(hwnd=42, placement=windows._Placement(showCmd=1))
    monitor = Mock(region=(0, 0, 1920, 1080))
    with patch('src.monitors.find_kindle_monitor', return_value=monitor), \
         patch.object(windows, 'get_kindle_window_state', return_value=state), \
         patch.object(windows, '_covers_monitor', return_value=False) as covers, \
         patch.object(windows, 'move_kindle_to_monitor', return_value=(True, 'ok')) as move, \
         patch.object(windows, 'restore_kindle_window_state') as restore:
      with windows.temporary_kindle_monitor(monitor, 0):
        move.assert_called_once()
      restore.assert_called_once_with(state)
      covers.return_value = True
      for data in ['', '{', '{}', '[]']:
        windows._BACKUP.write_text(data)
        with self.assertLogs(level='WARNING'), windows.temporary_kindle_monitor(monitor, 0):
          self.assertFalse(windows._BACKUP.exists())
      move.assert_called_once()

  def test_load_oom_preserves_model(self):
    import hashlib
    path = self.root / 'model.pth'
    path.write_bytes(b'good')
    fake = Mock()
    fake.load.side_effect = RuntimeError('OOM')
    with patch.dict(sys.modules, torch=fake), patch.dict(os.environ, KINDLE_OCR_UPSCALE_MODEL_PATH=''), \
         patch.object(upscale, '_model_path', return_value=path), \
         patch.object(upscale, 'MODEL_SHA256', hashlib.sha256(b'good').hexdigest()), \
         patch.object(upscale, 'is_torch_available', return_value=True), \
         patch.object(upscale, 'get_upscale_device', return_value=('cpu', 'CPU')), \
         patch.object(upscale, 'urlopen') as fetch:
      with self.assertRaisesRegex(RuntimeError, 'OOM'):
        upscale.ensure_model()
      fetch.assert_not_called()
      self.assertEqual(path.read_bytes(), b'good')

  def test_scan_resolution(self):
    source = self.root / 'scan.pdf'
    with pymupdf.open() as doc:
      for dpi, pieces in [(300, 1), (600, 1), (300, 2)]:
        w, h = 2480 * 72 / dpi, 3508 * 72 / dpi
        page = doc.new_page(width=w, height=h)
        buf = io.BytesIO()
        Image.new('L', (2480, 3508 // pieces)).save(buf, 'PNG')
        for j in range(pieces):
          page.insert_image((0, j*h/pieces, w, (j+1)*h/pieces), stream=buf.getvalue())
      doc.save(source)
    for path in pdf_input.extract_pdf_pages(source, self.root):
      with Image.open(path) as image:
        self.assertGreaterEqual(image.width, 2480)
        self.assertGreaterEqual(image.height, 3508)
    with patch.object(pdf_input, '_scale', side_effect=[1, ValueError()]), self.assertRaisesRegex(RuntimeError, '2ページ目'):
      pdf_input.extract_pdf_pages(self.pdf, self.root)

  def test_restore_failure(self):
    state = dict(hwnd=42, placement=windows._Placement(length=windows.ctypes.sizeof(windows._Placement), showCmd=2))
    monitor = Mock()
    warning = Mock()
    with patch('src.monitors.find_kindle_monitor', return_value=monitor), \
         patch.object(windows, 'get_kindle_window_state', return_value=state), \
         patch.object(windows, '_is_kindle_hwnd', return_value=True), \
         patch.object(windows, 'move_kindle_to_monitor', return_value=(True, 'ok')) as move, \
         patch.object(windows, 'restore_kindle_window_state', side_effect=OSError()) as restore:
      def capture():
        with windows.temporary_kindle_monitor(monitor, 0, warning):
          return 42
      self.assertEqual(capture(), 42)
      move.assert_called_once()
      self.assertEqual(restore.call_count, 3)
      warning.assert_called_once()
      self.assertTrue(windows._BACKUP.exists())
      restore.side_effect = None
      worker.Worker(io.StringIO())
      self.assertFalse(windows._BACKUP.exists())
      self.assertEqual(restore.call_args.args[0]['placement'].showCmd, 2)
      restore.side_effect = OSError()
      with self.assertRaises(CaptureStopped), windows.temporary_kindle_monitor(monitor, 0, warning):
        raise CaptureStopped()

  @unittest.skipUnless(torch, 'PyTorch未導入')
  def test_precision_and_oom(self):
    net = Mock(side_effect=[torch.tensor([float('nan')]), torch.ones(1), torch.ones(1)])
    net._force_fp32 = False
    with patch.object(torch.amp, 'autocast') as autocast:
      for _ in range(2):
        self.assertEqual(upscale._predict(net, None, 'cuda').item(), 1)
      autocast.assert_called_once()
    with patch.object(upscale, '_tiles', side_effect=[RuntimeError('out of memory'),
                      torch.cuda.OutOfMemoryError(), 'ok']) as tiles, patch.object(torch.cuda, 'empty_cache') as clear:
      self.assertEqual(upscale._infer(None, net, 'cuda', None), 'ok')
      self.assertEqual([c.args[4] for c in tiles.call_args_list], [512, 256, 128])
      self.assertEqual(clear.call_count, 2)

  def test_jpeg_retry(self):
    with patch.object(upscale, 'ensure_model'), patch.object(upscale, '_infer', return_value=Image.new('RGB', (2, 2))), \
         patch.object(Image.Image, 'save', side_effect=[OSError(), None]) as save:
      upscale.upscale_images([self.png], self.root)
      self.assertEqual([c.kwargs['optimize'] for c in save.call_args_list], [True, False])

  def test_ocr_flags(self):
    with patch.object(ocr, 'find_ocrmypdf', return_value='ocrmypdf'), \
         patch.object(subprocess, 'Popen', return_value=Mock(returncode=0, stdout=[])) as start:
      ocr.run_ocr(self.pdf, self.root / 'out.pdf', language='eng', deskew=False)
      cmd = start.call_args.args[0]
      self.assertNotIn('--deskew', cmd)
      self.assertEqual(cmd[cmd.index('--oversample')+1], '400')

  def test_window_process_filter(self):
    from types import SimpleNamespace
    browser = SimpleNamespace(title='Kindle store', _hWnd=123)
    kindle = SimpleNamespace(title='Amazon Kindle', _hWnd=456)
    gw = Mock()
    with patch.dict(sys.modules, pygetwindow=gw), patch.object(windows, '_is_kindle_hwnd', side_effect=lambda h: h == 456):
      gw.getAllWindows.return_value = [browser, kindle]
      self.assertIs(windows.find_kindle_window(), kindle)
      gw.getAllWindows.return_value = [browser, SimpleNamespace(title='Kindle')]
      self.assertIsNone(windows.find_kindle_window())

  def test_move_normalizes_then_maximizes(self):
    user = Mock()
    def rect(hwnd, ptr):
      ptr._obj.right, ptr._obj.bottom = 1920, 1080
      return True
    user.GetWindowRect.side_effect = rect
    with patch.object(windows, 'find_kindle_window', return_value=Mock(_hWnd=42)), \
         patch.object(windows.ctypes, 'windll', Mock(user32=user)), \
         patch.object(windows, 'activate_kindle', return_value=(True, 'ok')):
      monitor = Mock(region=(0, 0, 1920, 1080))
      self.assertTrue(windows.move_kindle_to_monitor(monitor)[0])
      self.assertEqual([c.args[1] for c in user.ShowWindow.call_args_list], [1, 3])
      monitor.region = (1920, 0, 1920, 1080)
      self.assertFalse(windows.move_kindle_to_monitor(monitor)[0])

  def test_rotated_and_pixel_limit(self):
    with pymupdf.open() as doc:
      page = doc.new_page(width=200, height=300)
      page.insert_image(page.rect, filename=str(self.png), rotate=90)
      self.assertAlmostEqual(pdf_input._scale(page), 2)
      page.set_rotation(90)
      self.assertAlmostEqual(pdf_input._scale(page), 2)
      with patch.object(pdf_input, 'MAX_PIXELS', 123457):
        scale = pdf_input._scale(page)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale))
        self.assertLessEqual(pix.width * pix.height, 123457)

  def test_kindle_preparation_fails_before_capture(self):
    services = Mock()
    with patch.object(pipeline, 'ensure_model', side_effect=RuntimeError('offline')), self.assertRaisesRegex(RuntimeError, 'offline'):
      pipeline.Pipeline(services).run_pipeline(Mock(), 'ocr_only', 'out', self.root, 'auto',
                                              'auto', 'fast', Mock(), None, upscale_mode='on')
    services.capture_kindle.assert_not_called()
