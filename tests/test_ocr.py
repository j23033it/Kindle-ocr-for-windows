import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import call, patch

import pymupdf

from src import ocr
from src.ocr import run_ocr


class OcrTests(unittest.TestCase):
  def test_poll_renderer_progress(self):
    from unittest.mock import Mock
    with tempfile.TemporaryDirectory() as tmp, patch('tempfile.gettempdir', return_value=tmp):
      work = Path(tmp, 'ocrmypdf.io.test')
      work.mkdir()
      for name in ('000001_ocr_hocr.txt', '000002_ocr_tess.txt', '000001_ocr_tess.txt'):
        (work / name).touch()
      stop = Mock()
      stop.is_set.return_value = False
      stop.wait.return_value = True
      report = Mock()
      ocr._poll_ocr_progress(stop, set(), 3, report)
      report.assert_called_once_with(2, 3, 'OCR: 2/3 ページ完了')

  def test_unsupported_engines(self):
    for engine in ('apple_vision', 'mlx_qwen', 'unknown'):
      with self.subTest(engine=engine), self.assertRaisesRegex(ValueError, engine):
        ocr.run_ocr_from_images([], Path('unused.pdf'), engine=engine)

  def test_ghostscript(self):
    with patch('ocrmypdf._exec.ghostscript.version') as version:
      self.assertTrue(ocr.has_ghostscript())
      version.side_effect = OSError()
      self.assertFalse(ocr.has_ghostscript())
      version.side_effect = ImportError()
      with patch('shutil.which', side_effect=['gswin64c', None]) as which:
        self.assertTrue(ocr.has_ghostscript())
        self.assertFalse(ocr.has_ghostscript())
        self.assertEqual(which.call_args_list, [call('gswin64c')] * 2)

  def test_pdf_page_count(self):
    with tempfile.TemporaryDirectory() as tmp:
      path = Path(tmp) / 'pages.pdf'
      with pymupdf.open() as doc:
        doc.new_page()
        doc.new_page()
        doc.save(path)
      self.assertEqual(ocr._count_pdf_pages(path), 2)

  @patch('src.settings.get_google_api_key', return_value='key')
  def test_engines(self, _):
    for available in (True, False):
      with patch('src.ocr_yomitoku.is_available', return_value=available):
        expected = ['tesseract', 'google_vision']
        if available:
          expected.insert(0, 'yomitoku')
        self.assertEqual(ocr.get_default_engine(), expected[0])
        self.assertEqual([key for key, _ in ocr.list_available_engines()], expected)

  def test_poll_tempdir(self):
    with tempfile.TemporaryDirectory() as tmp:
      folder = Path(tmp) / 'ocrmypdf.io.test'
      folder.mkdir()
      (folder / '000001_ocr_hocr.txt').touch()
      stop = threading.Event()
      reports = []

      def report(done, total, message):
        reports.append((done, total))
        stop.set()

      with patch('src.ocr.tempfile.gettempdir', return_value=tmp), patch.object(stop, 'wait', return_value=True):
        ocr._poll_ocr_progress(stop, set(), 2, report)
      self.assertEqual(reports, [(1, 2)])


class TesseractTests(unittest.TestCase):
  @patch('src.ocr.find_ocrmypdf', return_value='ocrmypdf')
  @patch('src.ocr._count_pdf_pages', return_value=0)
  @patch('src.ocr.subprocess.Popen')
  def test_segmentation(self, process, *_):
    process.return_value.returncode = 0
    run_ocr('in.pdf', 'out.pdf', language='jpn')
    self.assertNotIn('--tesseract-pagesegmode', process.call_args.args[0])
    run_ocr('in.pdf', 'out.pdf', language='jpn_vert')
    args = process.call_args.args[0]
    self.assertEqual(args[args.index('--tesseract-pagesegmode')+1], '5')
    self.assertEqual(args[args.index('--pdf-renderer')+1], 'sandwich')
