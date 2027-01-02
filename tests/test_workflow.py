import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pymupdf
from PIL import Image, ImageDraw, ImageFont

from src import kindle_capture as capture, layout_detect as layout, md_export as md, ocr, pipeline


class Workspace(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name)

  def picture(self, vertical=False, dark=False, bands=((60, 440), (560, 940))):
    path = self.root / f'{vertical}-{dark}.png'
    image = Image.new('L', (1000, 700), 0 if dark else 255)
    draw = ImageDraw.Draw(image)
    dx, dy = (34, 16) if vertical else (16, 34)
    for start, end in bands:
      for x in range(start, end-10, dx):
        for y in range(50, 650, dy):
          draw.rectangle((x, y, x+10, y+10), fill=255 if dark else 0)
    image.save(path)
    return path


class LayoutTests(Workspace):
  def test_direction_and_gutter(self):
    for vertical in (False, True):
      for dark in (False, True):
        path = self.picture(vertical, dark)
        self.assertEqual(layout.detect_writing_direction_from_image(path),
                         'vertical' if vertical else 'horizontal')
        self.assertAlmostEqual(layout.detect_spread_gutter_image(path), 500, delta=20)
        self.assertTrue(layout.detect_book_spread([path]))

  def test_single(self):
    for bands in (((300, 700),), ((50, 950),)):
      for vertical in (False, True):
        path = self.picture(vertical, bands=bands)
        self.assertIsNone(layout.detect_spread_gutter_image(path))
        self.assertFalse(layout.detect_book_spread([path]))

  def test_reader_chrome(self):
    font_path = next((p for p in (Path('C:/Windows/Fonts')/name for name in
                      ('yumin.ttf', 'meiryo.ttc', 'georgia.ttf')) if p.exists()), None)
    font = ImageFont.truetype(str(font_path), 26) if font_path else ImageFont.load_default(size=26)
    for vertical in (False, True):
      for dark, title, bar in [(False, False, False), (True, False, False),
                               (True, True, False), (True, True, True)]:
        with self.subTest(vertical=vertical, dark=dark, title=title, bar=bar):
          bg, ink = (25, 235) if dark else (255, 15)
          image = Image.new('L', (1920, 1080), bg)
          draw = ImageDraw.Draw(image)
          draw.rectangle((0, 1025, 1919, 1079), fill=ink)
          if title:
            draw.rectangle((0, 0, 1919, 55), fill=ink)
          if bar:
            draw.line((100, 920, 1750, 920), fill=ink, width=3)
          draw.text((840, 980), '12ページ/300ページ', fill=ink, font=font)
          for origin in (120, 1040):
            for x in range(origin, origin+760, 48 if vertical else 30):
              for y in range(130, 900, 30 if vertical else 48):
                draw.text((x, y), '読' if font_path else 'M', font=font, fill=ink)
          path = self.root/'screen.png'
          image.save(path)
          book = layout.analyze_book_layout([path])
          self.assertEqual(book.direction, 'vertical' if vertical else 'horizontal')
          self.assertEqual(book.spread, 'right_first' if vertical else 'left_first')
          self.assertAlmostEqual(book.gutter_ratio*1920, 960, delta=30)
          self.assertAlmostEqual(layout.detect_spread_gutter_image(path, True), 960, delta=30)
          if bar:
            self.assertEqual(len(list(layout.page_parts(path, 1920, book.spread, True,
                                                       book.gutter_ratio))), 2)

  def test_gutter_outlier(self):
    paths = []
    for i, center in enumerate((490, 500, 615)):
      path = self.root/f'page{i}.png'
      self.picture(bands=((60, center-60), (center+60, 940))).rename(path)
      paths.append(path)
    result = layout.analyze_book_layout([paths[0], *paths, paths[-1]])
    self.assertAlmostEqual(result.gutter_ratio, .495, delta=.015)

  def test_short_books(self):
    cover = self.root/'cover.png'
    Image.new('L', (1000, 700), 120).save(cover)
    spread = self.picture()
    single = self.picture(dark=True, bands=((200, 800),))
    for pages in ([cover, spread], [cover, spread, single], [cover, spread, spread, single, cover]):
      self.assertTrue(layout.detect_book_spread(pages))
    self.assertEqual(list(layout.page_parts(single, 1000, 'left_first', True, .5)),
                     [(single, 0, 1000)])

  def test_neutral_halves(self):
    spread = self.picture()
    half = self.picture(dark=True, bands=((560, 940),))
    for count in (1, 2):
      self.assertTrue(layout.detect_book_spread([spread] + [half]*count))

  def test_center_footer(self):
    path = self.picture()
    with Image.open(path) as original:
      image = original.copy()
    ImageDraw.Draw(image).rectangle((480, 600, 520, 610), fill=0)
    image.save(path)
    self.assertEqual(len(list(layout.page_parts(path, 1000, 'left_first', True, .5))), 2)
    with pymupdf.open() as doc:
      page = doc.new_page(width=1000, height=700)
      for i in range(15):
        page.insert_text((100, 100+25*i), f'Left {i}')
        page.insert_text((600, 100+25*i), f'Right {i}')
      page.insert_text((480, 600), 'Page 123')
      text = md._extract_page_text(page, 'left_first', .5)
      self.assertLess(text.index('Left 14'), text.index('Right 0'))

  def test_center_lines(self):
    for count in (1, 2):
      path = self.root/'center.png'
      image = Image.new('L', (1000, 700), 255)
      draw = ImageDraw.Draw(image)
      with pymupdf.open() as doc:
        page = doc.new_page(width=1000, height=700)
        for i in range(count):
          y = 300 + i*40
          for x in range(410, 590, 12):
            draw.rectangle((x, y, x+7, y+6), fill=0)
          page.insert_text((425+i*40, y), 'Centered text line', fontsize=16)
        image.save(path)
        self.assertEqual(list(layout.page_parts(path, 1000, 'right_first', True, .5)),
                         [(path, 0, 1000)])
        with patch.object(md, '_order_fragments', wraps=md._order_fragments) as order:
          text = md._extract_page_text(page, 'right_first', .5)
          self.assertEqual(text.count('Centered text line'), count)
          order.assert_called_once()

  def test_majority(self):
    self.assertEqual(layout.detect_writing_direction([
      self.picture(), self.picture(True), self.picture(True, True)]), 'vertical')


class CaptureTests(Workspace):
  @patch('src.kindle_capture.time.sleep')
  def frames(self, values, sleep, **kwargs):
    delay = kwargs.pop('delay_sec', 0)
    size = SimpleNamespace(width=8, height=8)
    with patch.object(capture.mss, 'mss') as mss, patch.object(capture, '_decide_capture_area'), \
         patch.object(capture.pyautogui, 'press') as press, \
         patch.object(capture.mss.tools, 'to_png') as save:
      mss.return_value.__enter__.return_value.grab.side_effect = [
        SimpleNamespace(size=size, rgb=bytes([value])*192) if isinstance(value, int)
        else value for value in values]
      save.side_effect = lambda rgb, size, output: Path(output).write_bytes(rgb)
      config = capture.CaptureConfig(auto_activate_kindle=False, countdown_sec=0,
                                     delay_sec=delay, retry_wait_sec=delay, **kwargs)
      self.progress = Mock()
      paths = capture.capture_kindle(self.root, config, self.progress)
      self.keys = [c.args[0] for c in press.call_args_list]
      self.saves = save.call_count
      return [p.read_bytes()[0] for p in paths]

  def test_end(self):
    self.assertEqual(self.frames([1, 2, 2, 2, 2]), [1, 2])
    self.assertEqual(self.saves, 2)
    self.assertEqual(self.progress.call_args.args[1], 0)

  def test_retry(self):
    self.assertEqual(self.frames([1, 2, 2, 2, 3, 3, 3, 3]), [1, 2, 3])
    self.assertEqual(self.saves, 3)
    self.assertEqual(len(self.keys), 5)

  def test_reverse(self):
    self.assertEqual(self.frames([1, 1, 1, 1, 2, 2, 2, 2], page_key='auto'), [1, 2])
    self.assertEqual(self.keys, ['right', 'right', 'left', 'left', 'left'])

  @patch('src.kindle_capture.time.sleep')
  def test_late_turn(self, sleep):
    self.assertEqual(self.frames([0, 0, 1, 1, 2, 2, 2, 2, 2, 2], delay_sec=.1), [0, 1, 2])
    self.assertEqual(len(self.keys), 4)

  def test_sparse(self):
    pages = []
    for y in (70, 100, 125):
      image = Image.new('RGB', (600, 400), 'white')
      ImageDraw.Draw(image).text((60, y), 'End of chapter', fill='black')
      pages.append(SimpleNamespace(size=SimpleNamespace(width=600, height=400), rgb=image.tobytes()))
    self.frames([pages[0], pages[1], pages[1]] + [pages[-1]]*4)
    self.assertEqual(self.saves, 3)
    self.assertEqual([(self.root/f'{i:04d}.png').read_bytes() for i in range(3)],
                     [page.rgb for page in pages])

  def test_noise(self):
    import numpy as np
    previous = np.full((480, 720), 200, dtype=np.uint8)
    current = previous.copy()
    current[30:45, 200:202] = 0
    self.assertTrue(capture._is_same_frame(previous, current))
    current[100:110, 30:100] = 0
    self.assertFalse(capture._is_same_frame(previous, current))

  def test_short_auto(self):
    for n in (3, 4, 5):
      pages = list(range(n))
      self.assertEqual(self.frames([0] + [v for v in pages[1:] + [n-1] + pages[-2::-1] for _ in range(2)] + [0], page_key='auto'), pages)
    self.assertEqual(self.frames([1, 0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 3, 3], page_key='auto'), [0, 1, 2, 3])

  def test_reverse_from_middle(self):
    for start in (3, 4, 5):
      turns = list(range(start-1, 0, -1)) + [1] + list(range(2, 13)) + [12]
      frames = [start] + [value for value in turns for _ in range(2)]
      expected = list(range(1, 13))
      self.assertEqual(self.frames(frames, page_key='auto'), expected)
      self.assertEqual([p.read_bytes()[0] for p in sorted(self.root.glob('*.png'))], expected)

  def test_fade(self):
    self.assertEqual(self.frames([1, 30, 70, 100, 100, 100, 100]), [1, 100])

  def test_delay_and_focus(self):
    for delay, latency in ((.3, .7), (1, 3)):
      now = 0
      pending = []
      active = False
      page = 1
      def activate():
        nonlocal active
        active = True
        return True, 'OK'

      def press(key):
        if active:
          pending.append(now + latency)

      def sleep(seconds):
        nonlocal now, page, active
        now = round(now + seconds, 5)
        while pending and pending[0] <= now + .00001:
          pending.pop(0)
          page = min(page+1, 4)
          if page == 2:
            active = False

      def grab(region):
        return SimpleNamespace(size=SimpleNamespace(width=8, height=8), rgb=bytes([page])*192)

      with patch.object(capture.mss, 'mss') as mss, patch.object(capture, '_decide_capture_area'), \
           patch.object(capture, 'activate_kindle', side_effect=activate), \
           patch.object(capture, 'is_kindle_running', return_value=True), \
           patch.object(capture.pyautogui, 'press', side_effect=press) as keys, \
           patch.object(capture.time, 'sleep', side_effect=sleep), \
           patch.object(capture.mss.tools, 'to_png') as save:
        mss.return_value.__enter__.return_value.grab.side_effect = grab
        capture.capture_kindle(self.root, capture.CaptureConfig(countdown_sec=0, delay_sec=delay))
        self.assertEqual([c.args[0][0] for c in save.call_args_list], [1, 2, 3, 4])
        self.assertEqual(keys.call_count, 6)

  def test_stuck(self):
    with self.assertRaises(RuntimeError):
      self.frames([1, 1, 1])

  def test_limits(self):
    self.assertEqual(self.frames([1, 2, 2], max_pages=2), [1, 2])
    self.assertIn('上限', self.progress.call_args.args[2])
    self.assertEqual(self.frames([1], total_pages=1), [1])


class PdfTests(Workspace):
  def extract(self, mode, vertical=False):
    pdf = self.root / 'book.pdf'
    with pymupdf.open() as doc:
      page = doc.new_page(width=600, height=400)
      for x, side in [(80, 'Left'), (420, 'Right')]:
        for i in range(2):
          page.insert_text((x, 60+i*100), side+str(i), rotate=270 if vertical else 0)
      doc.save(pdf)
    text = md.export_pdf_to_markdown(pdf, self.root/'out.md', spread=mode).read_text('utf8')
    return sorted(['Left0', 'Left1', 'Right0', 'Right1'], key=text.index)

  def test_modes(self):
    left = ['Left0', 'Left1', 'Right0', 'Right1']
    right = left[2:] + left[:2]
    for mode in (md.SPREAD_AUTO, md.SPREAD_AUTO_ORDER, md.SPREAD_LEFT_FIRST):
      self.assertEqual(self.extract(mode), left)
    for mode in (md.SPREAD_AUTO, md.SPREAD_AUTO_ORDER):
      self.assertEqual(self.extract(mode, True), right)
    self.assertEqual(self.extract(md.SPREAD_RIGHT_FIRST), right)
    self.assertEqual(self.extract(md.SPREAD_NONE), ['Left0', 'Right0', 'Left1', 'Right1'])

  def test_split_and_rotation(self):
    path = self.picture(True)
    pdf = self.root/'result.pdf'
    with patch('src.ocr_google_vision.ocr_image', return_value=[('本文', (.2, .1, .1, .7))]) as recognize, \
         patch('src.settings.get_google_api_key', return_value='test'):
      ocr.run_ocr_from_images([path], pdf, engine=ocr.ENGINE_GOOGLE_VISION)
    self.assertEqual(recognize.call_count, 2)
    self.assertIsNone(recognize.call_args.args[2])
    with pymupdf.open(pdf) as doc:
      self.assertEqual(len(doc), 1)
      lines = [line for b in doc[0].get_text('dict')['blocks'] for line in b.get('lines', [])]
      self.assertEqual(len(lines), 2)
      self.assertGreater(lines[0]['bbox'][0], 500)
      self.assertLess(lines[1]['bbox'][0], 500)
      self.assertTrue(all(line['dir'][1] == 1 for line in lines))

  def test_google_hints(self):
    from src.ocr_google_vision import ocr_image
    path = self.picture()
    with patch('urllib.request.urlopen') as request:
      request.return_value.__enter__.return_value.read.return_value = b'{}'
      for langs in (None, [], ['ja']):
        ocr_image(path, 'test', langs)
        payload = json.loads(request.call_args.args[0].data)['requests'][0]
        if langs:
          self.assertEqual(payload['imageContext']['languageHints'], langs)
        else:
          self.assertNotIn('imageContext', payload)

  def test_yomitoku_direction_override(self):
    from src import ocr_yomitoku as backend
    pdf = self.root/'yomi.pdf'
    words = [('縦書', (.1, .7, .3, .1), 'vertical'),
             ('横書', (.6, .1, .1, .6), 'horizontal')]
    with patch.object(backend, 'is_available', return_value=True), \
         patch.object(backend, 'ocr_image_with_yomitoku', return_value=words):
      backend.build_searchable_pdf_from_images([self.picture()], pdf, spread='none')
    with pymupdf.open(pdf) as doc:
      lines = [line for b in doc[0].get_text('dict')['blocks'] for line in b.get('lines', [])]
      self.assertEqual([line['dir'][1] for line in lines], [1, 0])

  def test_tesseract(self):
    with patch('src.ocr.subprocess.run') as run:
      run.return_value.stdout = 'jpn jpn_vert eng'
      self.assertEqual(ocr._auto_language([self.picture(True)]), 'jpn_vert+eng')
      run.side_effect = [Mock(stdout='jpn eng'), Mock(stdout='English words '*10)]
      self.assertEqual(ocr._auto_language([self.picture()]), 'eng')

  def test_single_with_short_last_line(self):
    with pymupdf.open() as doc:
      page = doc.new_page(width=600, height=400)
      for i, text in enumerate(('First '+'abc '*18, 'Next '+'def '*18, 'Last')):
        page.insert_text((190, 60+40*i), text)
      for ratio in (None, .5):
        result = md._extract_page_text(page, 'left_first', ratio)
        self.assertLess(result.index('First'), result.index('Next'))
        self.assertLess(result.index('Next'), result.index('Last'))

  def test_google_lines(self):
    from src.ocr_google_vision import ocr_image
    def box(x, y, w=10, h=10):
      return {'vertices': [{'x': x+a, 'y': y+b} for a, b in ((0, 0), (w, 0), (w, h), (0, h))]}

    def word(text, x, y, br, vertical=False):
      symbols = [{'text': ch, 'boundingBox': box(x if vertical else x+i*10,
                                                  y+i*10 if vertical else y)}
                 for i, ch in enumerate(text)]
      symbols[-1]['property'] = {'detectedBreak': {'type': br}}
      return {'symbols': symbols}

    para = {'boundingBox': box(0, 0, 950, 100),
            'words': [word('本文', 800, 20, 'LINE_BREAK', True), word('one', 10, 80, 'SPACE'),
                      word('two', 50, 80, 'SURE_SPACE'), word('three', 90, 80, 'EOL_SURE_SPACE')]}
    annotation = {'pages': [{'blocks': [{'paragraphs': [para]}]}]}
    with patch('urllib.request.urlopen') as request:
      request.return_value.__enter__.return_value.read.return_value = json.dumps(
        {'responses': [{'fullTextAnnotation': annotation}]}).encode()
      lines = ocr_image(self.picture(), 'test')
    self.assertEqual([(t, d) for t, _, d in lines], [('本文', 'vertical'), ('one two three', 'horizontal')])

  def test_failures(self):
    from src import ocr_google_vision, ocr_yomitoku
    path = self.picture()
    for module, method, opts in [(ocr_google_vision, 'ocr_image', {'api_key': 'key'}),
                                 (ocr_yomitoku, 'ocr_image_with_yomitoku', {})]:
      with self.subTest(module=module), patch.object(ocr_yomitoku, 'is_available', return_value=True), \
           patch.object(module, method, side_effect=ValueError('boom')) as recognize:
        pdf = self.root/'failed.pdf'
        with self.assertRaisesRegex(RuntimeError, 'boom'):
          module.build_searchable_pdf_from_images([path]*2, pdf, spread='none', **opts)
        recognize.side_effect = [ValueError('boom'), []]
        progress = Mock()
        module.build_searchable_pdf_from_images([path]*2, pdf, spread='none', progress=progress, **opts)
        progress.assert_any_call(2, 2, '⚠️ 1/2 ページでOCR失敗')

  def test_auto_psm(self):
    with patch('src.ocr.find_ocrmypdf', return_value='ocrmypdf'), \
         patch('src.ocr._count_pdf_pages', return_value=0), patch('src.ocr.subprocess.Popen') as proc, \
         patch('src.pdf_builder.build_pdf'):
      proc.return_value.returncode = 0
      with pymupdf.open() as doc:
        doc.new_page().insert_text((30, 30), 'sample')
        doc.save(self.root/'out.pdf')
      ocr.run_ocr_from_images([self.picture(bands=((200, 800),))], self.root/'out.pdf',
                              engine='tesseract', language='jpn+eng')
      cmd = proc.call_args.args[0]
      self.assertNotIn('--tesseract-pagesegmode', cmd)

  def test_empty_pdf(self):
    def grab(folder, *args, **kwargs):
      folder.mkdir()
      self.addCleanup(shutil.rmtree, folder.parent, ignore_errors=True)
      return [Path(shutil.copy(self.picture(), folder))]

    def blank(images, output, *args, **kwargs):
      with pymupdf.open() as doc:
        doc.new_page()
        doc.new_page()
        doc.save(output)
      return output

    for engine in ('tesseract', 'google_vision', 'yomitoku'):
      target = ('src.ocr.run_ocr' if engine == 'tesseract'
                else f'src.ocr_{engine}.build_searchable_pdf_from_images')
      with self.subTest(engine=engine), patch('src.pipeline._preflight'), patch(target, side_effect=blank), \
           patch('src.settings.get_google_api_key', return_value='key'), \
           patch('src.pipeline.capture_kindle', side_effect=grab) as capture_mock:
        with self.assertRaisesRegex(RuntimeError, '全ページ0文字'):
          pipeline.run_pipeline(capture.CaptureConfig(), 'md_only', 'book', self.root,
                           engine, 'auto', 'fast', Mock(), Mock(return_value=False))
        self.assertTrue(list(capture_mock.call_args.args[0].glob('*.png')))

  def test_windows_binary(self):
    exe = self.root/'Scripts'/'ocrmypdf.exe'
    exe.parent.mkdir()
    exe.touch()
    with patch('shutil.which', return_value=None), patch('sys.prefix', str(self.root)):
      self.assertEqual(ocr.find_ocrmypdf(), str(exe))

  def test_psm(self):
    with patch('src.ocr.find_ocrmypdf', return_value='ocrmypdf'), \
         patch('src.ocr._count_pdf_pages', return_value=0), patch('src.ocr.subprocess.Popen') as proc:
      proc.return_value.returncode = 0
      ocr.run_ocr(self.root/'in.pdf', self.root/'out.pdf', language='jpn+eng')
      cmd = proc.call_args.args[0]
      self.assertIn('jpn+eng', cmd)
      self.assertIn('--deskew', cmd)
      self.assertNotIn('--tesseract-pagesegmode', cmd)
      ocr.run_ocr(self.root/'in.pdf', self.root/'out.pdf', language='jpn_vert+eng')
      cmd = proc.call_args.args[0]
      self.assertEqual(cmd[cmd.index('--pdf-renderer')+1], 'sandwich')
      self.assertEqual(cmd[cmd.index('--tesseract-pagesegmode')+1], '5')
      self.assertNotIn('--deskew', cmd)


class PipelineTests(Workspace):
  def test_languages(self):
    with patch('src.ocr.find_ocrmypdf', return_value='ocrmypdf'), patch('shutil.which') as which, \
         patch('src.ocr.has_ghostscript') as gs, patch('src.ocr.subprocess.run') as run:
      which.return_value = None
      with self.assertRaisesRegex(ValueError, 'Tesseract'):
        pipeline._preflight('book', self.root, 'tesseract')
      which.return_value = 'tesseract'
      gs.return_value = False
      with self.assertRaisesRegex(ValueError, 'Ghostscript'):
        pipeline._preflight('book', self.root, 'tesseract')
      gs.return_value = True
      run.return_value.stdout = 'jpn eng'
      with self.assertRaisesRegex(ValueError, 'jpn_vert'):
        pipeline._preflight('book', self.root, 'tesseract')
      run.return_value.stdout += ' jpn_vert'
      pipeline._preflight('book', self.root, 'tesseract')

  def test_preflight(self):
    with patch('src.pipeline.capture_kindle') as grab:
      for title in ('上/下', 'Q&A: 入門', 'CON.txt', 'NUL', 'LPT9', 'x.', 'x ', '.', '..', 'a\x01'):
        with self.assertRaisesRegex(ValueError, '書名'):
          pipeline.run_pipeline(capture.CaptureConfig(), 'md_only', title, self.root, 'auto',
                           'auto', 'fast', Mock(), Mock(return_value=False))
      grab.assert_not_called()
    with patch('src.ocr.find_ocrmypdf', return_value=None), \
         patch('src.pipeline.app_settings.get_google_api_key', return_value=''), \
         patch('src.pipeline.list_available_engines', return_value=[]):
      for engine in ('google_vision', 'tesseract', 'yomitoku'):
        with self.assertRaises(ValueError):
          pipeline._preflight('ok', self.root, engine)


  @patch("src.pipeline._preflight")
  def test_output(self, check):
    for mode in pipeline.MODES:
      folder = self.root/mode
      folder.mkdir()
      progress = Mock()
      with patch('src.pipeline.analyze_book_layout', wraps=layout.analyze_book_layout) as analyze, \
           patch('src.pipeline.capture_kindle', return_value=[self.picture()]) as grab, \
           patch('src.pipeline.run_ocr_from_images', side_effect=lambda images, pdf, **kw: pdf.touch()) as engine, \
           patch('src.pipeline.export_pdf_to_markdown', side_effect=lambda pdf, dest, **kw: dest.touch()) as export:
        result = pipeline.run_pipeline(capture.CaptureConfig(), mode, 'test', folder, 'auto',
                                  'spread', 'fast', progress, Mock(return_value=False))
      analyze.assert_called_once()
      expected = {'test_OCR.pdf', 'test.md'}
      if mode == 'md_only':
        expected.remove('test_OCR.pdf')
      if mode == 'ocr_only':
        expected.remove('test.md')
      self.assertEqual({p.name for p in folder.iterdir()}, expected)
      self.assertEqual({p.name for p in result if p}, expected)
      self.assertFalse(grab.call_args.args[0].parent.exists())
      self.assertEqual(engine.call_args.kwargs['language'], 'auto')
      self.assertEqual(engine.call_args.kwargs['spread'], 'left_first')
      if export.called:
        for key in ('spread', 'direction', 'gutter_ratio'):
          self.assertEqual(engine.call_args.kwargs[key], export.call_args.kwargs[key])
      self.assertEqual(export.called, mode != 'ocr_only')
      self.assertIn('1/2' if mode == 'ocr_only' else '1/3', progress.call_args_list[0].args[2])

  @patch("src.pipeline._preflight")
  def test_error_cleanup(self, check):
    def grab(folder, *args, **kwargs):
      folder.mkdir()
      self.addCleanup(shutil.rmtree, folder.parent)
      self.png = folder/'0.png'
      self.png.write_bytes(self.picture().read_bytes())
      return [self.png]

    with patch('src.pipeline.capture_kindle', side_effect=grab), \
         patch('src.pipeline.run_ocr_from_images', side_effect=RuntimeError('failed')):
      with self.assertRaisesRegex(RuntimeError, 'failed') as error:
        pipeline.run_pipeline(capture.CaptureConfig(), 'md_only', 'test', self.root,
                         'auto', 'auto', 'fast', Mock(), Mock(return_value=False))
      self.assertTrue(self.png.exists())
      self.assertIn(str(self.png.parent), str(error.exception))
