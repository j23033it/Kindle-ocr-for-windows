import unittest

import cv2
import numpy as np
from yomitoku.schemas import (
  DocumentAnalyzerSchema, FigureSchema, OCRSchema, ParagraphSchema, TableCellSchema,
  TableLineSchema, TableStructureRecognizerSchema, TextRecognizerSchema, WordPrediction,
)
from unittest.mock import Mock, patch

from src import ocr_yomitoku as ocr


def word(name, x, y, direction='horizontal', width=8, height=8):
  return WordPrediction(content=name, direction=direction, rec_score=1, det_score=1,
                        points=[(x, y), (x+width, y), (x+width, y+height), (x, y+height)])


def paragraph(order, box, direction='horizontal'):
  return ParagraphSchema(order=order, box=box, direction=direction, contents=None, role=None)


def cell(row, col, box):
  return TableCellSchema(row=row, col=col, box=box, contents=None, row_span=1, col_span=1)


def table(order, box, cells):
  def lines(axis):
    return [TableLineSchema(box=[min(c.box[0] for c in group), min(c.box[1] for c in group),
                                 max(c.box[2] for c in group), max(c.box[3] for c in group)], score=1)
            for i in sorted({getattr(c, axis) for c in cells})
            for group in [[c for c in cells if getattr(c, axis) == i]]]
  rows, cols = lines('row'), lines('col')
  return TableStructureRecognizerSchema(order=order, box=box, cells=cells, rows=rows,
                                        cols=cols, spans=[], n_row=len(rows), n_col=len(cols))


class YomitokuTests(unittest.TestCase):
  def test_lines_and_columns(self):
    words = [word('b', 30, 1), word('c', 1, 30), word('a', 0, 2)]
    self.assertEqual([w.content for w in ocr._sort_words_reading_order(words)], list('abc'))
    for w in words:
      w.direction = 'vertical'
    self.assertEqual([w.content for w in ocr._sort_words_reading_order(words)], list('bac'))

  def test_document(self):
    words = [word(c, x, y) for c, x, y in [
      ('a', 0, 40), ('b', 60, 0), ('c', 10, 70), ('d', 70, 70),
      ('e', 10, 90), ('f', 70, 110), ('g', 10, 110), ('h', 40, 135),
      ('i', 70, 165), ('j', 69, 185), ('k', 10, 160), ('l', 20, 230)]]
    result = DocumentAnalyzerSchema(words=words[::-1], paragraphs=[
      paragraph(order=4, box=(0, 155, 100, 200), direction='vertical'),
      paragraph(order=1, box=(50, 0, 100, 60)), paragraph(order=0, box=(0, 0, 50, 60))],
      tables=[table(order=2, box=(0, 60, 100, 100), cells=[
        cell(row=1, col=0, box=(0, 85, 50, 100)),
        cell(row=0, col=1, box=(50, 60, 100, 85)),
        cell(row=0, col=0, box=(0, 60, 50, 85))])],
      figures=[FigureSchema(direction=None, order=3, box=(0, 100, 100, 150), paragraphs=[
        paragraph(order=1, box=(0, 100, 100, 130)), paragraph(order=0, box=(50, 100, 100, 130))])])
    self.assertEqual(ocr._order_words_from_document_result(result), words)
    result.words = []
    self.assertEqual(ocr._order_words_from_document_result(result), [])

  def test_document_coordinates(self):
    result = DocumentAnalyzerSchema(tables=[], figures=[], words=[word('表', 12, 32)], paragraphs=[paragraph(order=0, box=(0, 0, 100, 100))])
    engine = Mock(return_value=(result, None, None))
    with patch.dict('sys.modules', {'yomitoku.data.functions': Mock()}), patch.object(
        ocr, '_get_ocr', return_value=engine), patch(
        'pymupdf.Pixmap', return_value=Mock(width=100, height=200)):
      output = ocr.ocr_image_with_yomitoku('page.png', model=ocr.MODEL_ACCURATE)
    self.assertEqual(output, [('表', (.12, .8, .08, .04), 'horizontal')])

  def test_fast_columns(self):
    img = np.zeros((100, 200, 3), np.uint8)
    for n in (2, 3):
      words = [word('title', 0, 0, width=n*60), word('end', 0, 80, width=n*60)]
      words += [word(str(i), 60*(i//3), 20+20*(i%3), width=48) for i in range(3*n)]
      engine = Mock(return_value=(OCRSchema(words=words[::-1]), None))
      with patch('yomitoku.data.functions.load_image', return_value=img), patch.object(
          ocr, '_get_ocr', return_value=engine), patch('pymupdf.Pixmap', width=200, height=100):
        output = ocr.ocr_image_with_yomitoku('page.png')
      self.assertEqual([v[0] for v in output], ['title', *map(str, range(3*n)), 'end'])

  def fast_text(self, words, img=None):
    if img is None:
      img = np.full((400, 600, 3), 255, np.uint8)
    engine = Mock(return_value=(OCRSchema(words=words[::-1]), None))
    with patch('yomitoku.data.functions.load_image', return_value=img), patch.object(
        ocr, '_get_ocr', return_value=engine), patch('pymupdf.Pixmap', width=600, height=400):
      return [v[0] for v in ocr.ocr_image_with_yomitoku('page.png')]

  def body(self, start, n):
    return [word(f'{x}-{i}', x, 20*i+6, width=240)
            for x in (20, 330) for i in range(start, start+n)]

  def test_jittered_gutter(self):
    words = [word(f'L{i}', 20, 20*i, width=w)
             for i, w in enumerate((240, 237, 239, 110, 238, 240))]
    words += [word(f'R{i}', x, 20*i, width=240)
              for i, x in enumerate((330, 332, 331, 333, 330, 331))]
    self.assertEqual(self.fast_text(words), [w.content for w in words])

  def test_document_jittered_gutter(self):
    for ends in [(480, 477, 479), (480, 300, 480)]:
      for title in (False, True):
        boxes = [(420, 0, 580, 20)] if title else []
        for i, end in enumerate(ends, 1):
          boxes.extend([(10, 40*i, end, 40*i+30), (520, 40*i, 990, 40*i+30)])
        result = DocumentAnalyzerSchema(tables=[], figures=[],
            paragraphs=[paragraph(i, b) for i, b in enumerate(boxes)],
            words=[word(str(i), b[0], b[1]) for i, b in enumerate(boxes)])
        self.assertEqual([w.content for w in ocr._order_words_from_document_result(result)],
                         list('0135246' if title else '024135'))

  def check_bands_and_order(self, img, words, expected):
    self.assertEqual(ocr._detect_table_bands(img, words[::-1]), expected)
    self.assertEqual(self.fast_text(words, img), [w.content for w in words])

  def test_framed_columns(self):
    for x, top, bottom, titled in [(30, 20, 380, False), (10, 80, 320, False),
                                    (10, 80, 320, True)]:
      with self.subTest(top=top, titled=titled):
        img = np.full((400, 600, 3), 255, np.uint8)
        cv2.rectangle(img, (x, top), (600-x, bottom), (0, 0, 0))
        words = [word(f'{a}/{i}', a, 126+20*i, width=210)
                 for a in (40, 330) for i in range(9)]
        if titled:
          cv2.line(img, (x, 110), (600-x, 110), (0, 0, 0))
          words.insert(0, word('title', 40, 90, width=300))
        self.assertEqual(ocr._detect_table_bands(img), [])
        self.check_bands_and_order(img, words, [])

  def ruled_image(self, ys, end=590, height=400):
    img = np.full((height, 600, 3), 255, np.uint8)
    for y in ys:
      cv2.line(img, (10, y), (end, y), (0, 0, 0))
    return img

  def test_left_booktabs(self):
    img = self.ruled_image([60, 80, 220], 270)
    cells = [word(f'{i}/{x}', x, 20*i+6, width=60)
             for i in range(3, 11) for x in (20, 105, 190)]
    words = self.body(0, 3)[:3]+cells+self.body(11, 4)[:4]+self.body(0, 15)[15:]
    self.check_bands_and_order(img, words, [(10, 60, 270, 220)])

  def test_full_width_booktabs(self):
    img = self.ruled_image([100, 120, 300])
    cells = [word(f'{i}/{x}', x, 20*i+6, width=240)
             for i in range(5, 15) for x in (20, 330)]
    self.assertEqual(ocr._detect_table_bands(img), [])
    self.check_bands_and_order(img, self.body(0, 5)+cells+self.body(15, 5),
                               [(10, 100, 590, 300)])

  def test_labeled_titles_over_columns(self):
    for title, label, width, framed in [
        ('第3章 二次関数', '45', 15, False),
        ('例題12 二次関数', '難易度★★☆', 75, False),
        ('例題13 二次関数', '難易度★★★☆☆ 目標10分', 130, False),
        ('第3章 二次関数', '第2節 最大・最小と判別式', 200, False),
        ('コラム', '発展', 30, True)]:
      with self.subTest(title=title):
        img = self.ruled_image([10, 40, 390])
        if framed:
          cv2.rectangle(img, (10, 10), (590, 390), (0, 0, 0))
        heading = [word(title, 20, 20, width=150), word(label, 570-width, 20, width=width)]
        self.assertEqual(ocr._detect_table_bands(img, heading+self.body(3, 15)), [])
        order = self.fast_text(heading+self.body(3, 15), img)
        self.assertEqual([s for s in order if s not in (title, label)],
                         [w.content for w in self.body(3, 15)])

  def test_booktabs_after_underlined_heading_and_caption(self):
    for left, right in [(10, 270), (320, 580), (10, 590)]:
      with self.subTest(left=left, right=right):
        img = np.full((400, 600, 3), 255, np.uint8)
        for y in (40, 60, 80, 220):
          cv2.line(img, (left, y), (right, y), (0, 0, 0))
        x, end = left+10, right-10
        table = [word('売上実績', x, 26, width=120),
                 word('表1 部門別の売上', x, 46, width=120),
                 word('単位:万円', end-60, 46, width=60),
                 word('部門', x, 66, width=40), word('売上', end-30, 66, width=30)]
        for i in range(7):
          width = 10+4*i
          table.extend([word(f'部門{i}', x, 86+20*i, width=60),
                        word(str(10**i), end-width, 86+20*i, width=width)])
        if right == 270:
          words = table+self.body(0, 15)[15:]
        elif left == 320:
          words = self.body(0, 15)[:15]+table
        else:
          words = table+self.body(11, 5)
        self.check_bands_and_order(img, words, [(left, 60, right, 220)])

  def test_small_table_before_columns_and_footer_or_second_table(self):
    for n in (1, 2):
      for second in (False, True):
        with self.subTest(data_rows=n, second_table=second):
          bottom = 40+20*n
          img = self.ruled_image([20, 40, bottom, 320]+([340, 360] if second else []))
          words = [word(f'{y}/{x}', x, y+6, width=60)
                   for y in range(20, bottom, 20) for x in (20, 330)]
          words += self.body(5, 10)
          expected = [(10, 20, 590, bottom)]
          if second:
            words += [word(f'{y}/{x}', x, y+6, width=60)
                      for y in (320, 340) for x in (20, 330)]
            expected.append((10, 320, 590, 360))
          self.check_bands_and_order(img, words, expected)

  def test_small_table_before_columns_with_staggered_short_lines(self):
    for n in (1, 2):
      with self.subTest(data_rows=n):
        bottom = 40+20*n
        img = self.ruled_image([20, 40, bottom, 320])
        words = [word(f'{y}/{x}', x, y+6, width=60)
                 for y in range(20, bottom, 20) for x in (20, 330)]
        for x, short_lines in [(20, (4, 7, 10)), (330, (2, 5))]:
          words += [word(f'{x}-{i}', x, 86+20*i, width=60 if i in short_lines else 240)
                    for i in range(1, 11)]
        self.check_bands_and_order(img, words, [(10, 20, 590, bottom)])

  def test_full_width_booktabs_near_rule(self):
    cells = [word(f'{i}/{x}', x, 20*i+6, width=240)
             for i in range(5, 15) for x in (20, 330)]
    for extra in (20, 380):
      with self.subTest(extra=extra):
        img = self.ruled_image([extra, 100, 120, 300])
        self.check_bands_and_order(img, cells, [(10, 100, 590, 300)])

  def test_left_booktabs_near_rule(self):
    cells = [word(f'{i}/{x}', x, 26*i+166, width=60)
             for i in range(8) for x in (20, 105, 190)]
    words = self.body(0, 8)[:8]+cells+self.body(19, 8)[:8]+self.body(0, 27)[27:]
    for extra in (54, 488):
      with self.subTest(extra=extra):
        img = self.ruled_image([extra, 160, 186, 368], 270, height=1050)
        self.check_bands_and_order(img, words, [(10, 160, 270, 368)])

  def test_tall_horizontal_table(self):
    img = self.ruled_image(range(100, 701, 150), height=800)
    cells = [word(f'{i}/{x}', x, 110+150*i, width=240)
             for i in range(4) for x in (20, 330)]
    self.check_bands_and_order(img, cells, [(10, 100, 590, 700)])

  def test_title_band_and_footer(self):
    img = self.ruled_image([10, 40, 390])
    words = [word('title', 20, 20, width=220)]+self.body(3, 15)
    self.check_bands_and_order(img, words, [])

  def test_separate_horizontal_tables(self):
    img = self.ruled_image([0, 20, 40, 60, 320, 340, 360, 380])
    def cells(start):
      return [word(f'{i}/{x}', x, 20*i+6, width=240)
              for i in range(start, start+3) for x in (20, 330)]
    self.check_bands_and_order(img, cells(0)+self.body(4, 11)+cells(16),
                               [(10, 0, 590, 60), (10, 320, 590, 380)])

  def test_underlined_headings(self):
    img = self.ruled_image([100, 250, 400], height=800)
    words = self.body(0, 25)
    words.extend(word('heading', 20, y, width=350) for y in (85, 235, 385))
    self.assertEqual(ocr._detect_table_bands(img, words), [])

  def test_distant_rules(self):
    for ys in [(5, 150, 395), (30, 170, 310)]:
      img = np.full((400, 600, 3), 255, np.uint8)
      for y in ys:
        cv2.line(img, (10, y), (590, y), (0, 0, 0))
      self.assertEqual(ocr._detect_table_bands(img), [])
      words = self.body(2, 12)
      self.assertEqual(self.fast_text(words, img), [w.content for w in words])

  def test_separate_grids(self):
    img = np.full((400, 600, 3), 255, np.uint8)
    for y in (0, 300):
      cv2.rectangle(img, (10, y), (590, y+80), (0, 0, 0))
      cv2.line(img, (300, y), (300, y+80), (0, 0, 0))
    self.assertEqual(ocr._detect_table_bands(img), [(10, 0, 590, 80), (10, 300, 590, 380)])
    def cells(start):
      return [word(f'{x}/{i}', x, 20*i+6, width=240)
              for i in range(start, start+4) for x in (20, 330)]
    words = cells(0)+self.body(5, 9)+cells(15)
    self.assertEqual(self.fast_text(words, img), [w.content for w in words])

  def test_left_grid(self):
    img = np.full((400, 600, 3), 255, np.uint8)
    cv2.rectangle(img, (10, 60), (270, 240), (0, 0, 0))
    cv2.line(img, (140, 60), (140, 240), (0, 0, 0))
    cells = [word(f'{x}/{i}', x, 20*i+6, width=100)
              for i in range(3, 12) for x in (20, 150)]
    words = self.body(0, 3)[:3]+cells+self.body(12, 3)[:3]+self.body(0, 15)[15:]
    self.assertEqual(self.fast_text(words, img), [w.content for w in words])

    only_table = cells+self.body(3, 9)[9:]
    self.assertEqual(self.fast_text(only_table, img), [w.content for w in only_table])

  def test_single_split_line(self):
    words = self.body(0, 7)
    words[3:4] = [word('問05', 20, 66, width=35), word('次の式を', 80, 66, width=180)]
    self.assertEqual(self.fast_text(words), [w.content for w in words])

  def test_three_column_variants(self):
    def block(start, n, missing=None):
      return [word(f'{x}/{i}', x, 20*i, width=150)
              for x in (20, 200, 390) for i in range(start, start+n) if (x, i) != missing]
    for words in [block(1, 4, (390, 4)), block(1, 6, (200, 3)),
                  [word('題', 260, 0, width=30)]+block(1, 4),
                  block(1, 4)+[word('42', 260, 120, width=20)],
                  block(1, 3)+[word('見出し', 10, 80, width=550)]+block(5, 3)]:
      self.assertEqual(self.fast_text(words), [w.content for w in words])

  def test_long_full_width_bands(self):
    for start, n, after in [(0, 9, 8), (6, 6, 6)]:
      full = [word(str(i), 20, 20*i+6, width=550) for i in range(start, start+n)]
      words = self.body(0, start)+full+self.body(start+n, after)
      self.assertEqual(self.fast_text(words), [w.content for w in words])

  def test_inline_table(self):
    for cols in (3, 4):
      cells = [word(f'{i}/{j}', 20+140*j, 20*i+6, width=110)
               for i in range(5, 10) for j in range(cols)]
      for n in (2, 5):
        words = self.body(0, 5)+cells[:n*cols]+self.body(5+n, 5)
        self.assertEqual(self.fast_text(words), [w.content for w in words])

  def test_inline_table_staggered(self):
    def staggered(y):
      return [word(f'{x}-{i}', x, y+20*i+offset, width=240)
              for x, offset in [(20, 0), (330, 10)] for i in range(4)]

    cells = [word(f'{i}/{j}', 20+180*j, 100+20*i, width=150)
             for i in range(4) for j in range(3)]
    words = staggered(0)+cells+staggered(200)
    self.assertEqual(self.fast_text(words), [w.content for w in words])

  def test_ruled_table(self):
    cells = [word(f'{i}/{x}', x, 20*i+6, width=240)
             for i in range(5, 15) for x in (20, 330)]
    words = self.body(0, 5)+cells+self.body(15, 5)
    for grid in (True, False):
      img = np.full((400, 600, 3), 255, np.uint8)
      for y in ([100, 300] if grid else range(100, 301, 20)):
        cv2.line(img, (10, y), (590, y), (0, 0, 0))
      if grid:
        for x in (10, 300, 590):
          cv2.line(img, (x, 100), (x, 300), (0, 0, 0))
      for page in (img, 255-img):
        self.assertEqual(self.fast_text(words, page), [w.content for w in words])

  def test_page_decoration(self):
    img = np.full((400, 600, 3), 255, np.uint8)
    words = self.body(1, 8)
    for y in (10, 390):
      cv2.line(img, (10, y), (590, y), (0, 0, 0))
      self.assertEqual(ocr._detect_table_bands(img), [])
      self.assertEqual(self.fast_text(words, img), [w.content for w in words])
    cv2.rectangle(img, (10, 10), (590, 390), (0, 0, 0))
    self.assertEqual(ocr._detect_table_bands(img), [])

  def test_narrow_spans(self):
    def body(y):
      return [(x, top, x+90, top+15) for top in (y, y+20) for x in (0, 110)]

    for boxes, expected in [
        (body(20)+[(70, 60, 130, 75)]+body(80), '021345768'),
        ([(65, 0, 135, 15)]+body(20)+[(65, 60, 135, 75)], '013245'),
        ([(0, 40, 180, 55), (0, 0, 180, 15)], '01')]:
      result = DocumentAnalyzerSchema(tables=[], figures=[],
          paragraphs=[paragraph(i, b) for i, b in enumerate(boxes)],
          words=[word(str(i), b[0], b[1]) for i, b in enumerate(boxes)])
      self.assertEqual([w.content for w in ocr._order_words_from_document_result(result)],
                       list(expected))

  def test_staggered_columns(self):
    words = [word(str(i), 320*(i//4), 60+40*(i%4)+18*(i//4), width=280, height=20)
             for i in range(8)]
    title = word('title', 120, 0, width=360, height=20)
    number = word('42', 290, 300, width=20, height=20)
    for before, after in [([], [number]), ([title], []), ([title], [number])]:
      self.assertEqual(self.fast_text(before+words+after), [w.content for w in before+words+after])

  def test_fast_row_layouts(self):
    for widths, n in [([40, 40], 4), ([40, 40, 40], 4), ([180, 20], 4), ([160, 160], 2)]:
      with self.subTest(widths=widths, rows=n):
        words = [word(chr(ord('A')+i*len(widths)+j), 200*j, 40*i, width=w, height=20)
                 for i in range(n) for j, w in enumerate(widths)]
        if n == 2:
          for item, label in zip(words, 'アイウエ'):
            item.content = label
        self.assertEqual(self.fast_text(words), [w.content for w in words])

  def test_document_bands(self):
    words = [word(c, x, y) for c, x, y in [
      ('a', 10, 10), ('b', 120, 10), ('c', 10, 150), ('d', 120, 150)]]
    result = DocumentAnalyzerSchema(words=words, tables=[], figures=[], paragraphs=[
      paragraph(0, (0, 0, 90, 40)), paragraph(1, (110, 0, 200, 40)),
      paragraph(4, (0, 140, 90, 180)), paragraph(3, (110, 140, 200, 180))])
    self.assertEqual([w.content for w in ocr._order_words_from_document_result(result)], list('acbd'))
    result.tables = [table(2, (0, 60, 200, 120), [cell(0, 0, (0, 60, 200, 120))])]
    result.words.append(word('T', 80, 80))
    self.assertEqual([w.content for w in ocr._order_words_from_document_result(result)], list('abTcd'))
    for item in result.paragraphs:
      item.direction = 'vertical'
    self.assertEqual([w.content for w in ocr._order_words_from_document_result(result)], list('abTdc'))

  def test_paragraph_keeps_rows(self):
    words = [word(str(i), 100*(i%2), 20*(i//2), width=80) for i in range(6)]
    result = DocumentAnalyzerSchema(words=words[::-1], tables=[], figures=[],
                                    paragraphs=[paragraph(0, (0, 0, 200, 80))])
    self.assertEqual(ocr._order_words_from_document_result(result), words)

  def test_table_fragments(self):
    engine = Mock()
    result = DocumentAnalyzerSchema(words=[word('original', 10, 10, width=44, height=12)],
      figures=[], paragraphs=[], tables=[table(0, (0, 0, 100, 40), [
        cell(0, 0, (0, 0, 50, 40)), cell(0, 1, (50, 0, 100, 40))])])
    original = result.words[0]
    ocr._split_spanning_table_words(engine, None, result)
    engine.text_recognizer.assert_not_called()
    self.assertIs(result.words[0], original)
    original = word('merged', 10, 10, width=80, height=12)
    result.words = [original]
    rec = TextRecognizerSchema(contents=['real', 'ghost'], scores=[1, 0],
      points=[word('', x, 10, width=40, height=12).points for x in (10, 50)],
      directions=['horizontal']*2)
    engine.text_recognizer.return_value = rec, None
    ocr._split_spanning_table_words(engine, None, result)
    engine.text_recognizer.assert_called_once()
    self.assertEqual(result.words, [original])

  def test_figure_overlap(self):
    result = DocumentAnalyzerSchema(words=[word('later', 70, 0), word('first', 0, 40)],
      paragraphs=[paragraph(1, (60, 0, 100, 20))], tables=[],
      figures=[FigureSchema(order=0, direction=None, box=(0, 0, 100, 60), paragraphs=[])])
    self.assertEqual([w.content for w in ocr._order_words_from_document_result(result)],
                     ['first', 'later'])

  def test_table_recognition(self):
    words = [word('small', 5, 0, height=12), word('outside', 110, 0),
             word('merged', 30, 20, width=40, height=12)]
    result = DocumentAnalyzerSchema(words=words, figures=[], paragraphs=[],
      tables=[table(0, (0, 0, 130, 40), [cell(0, 0, (0, 0, 50, 40)), cell(0, 1, (50, 0, 100, 40))])])
    engine = Mock(return_value=(result, None, None))
    parts = [word('left', 30, 20, width=20, height=12), word('right', 50, 20, width=20, height=12)]
    points = [w.points for w in parts]
    rec = TextRecognizerSchema(contents=['left', ''], scores=[1, 1], points=points,
                               directions=['horizontal']*2)
    for fallback in (object(), Mock(text_recognizer=Mock(side_effect=RuntimeError)),
                     Mock(text_recognizer=Mock(return_value=(rec, None)))):
      ocr._split_spanning_table_words(fallback, None, result)
      self.assertEqual(result.words, words)
    rec.contents[1] = 'right'
    engine.text_recognizer.return_value = rec, None
    with patch('yomitoku.data.functions.load_image') as load, patch.object(
        ocr, '_get_ocr', return_value=engine), patch('pymupdf.Pixmap', return_value=Mock(width=150, height=100)):
      output = ocr.ocr_image_with_yomitoku('page.png', model=ocr.MODEL_ACCURATE)
    engine.text_recognizer.assert_called_once_with(load.return_value, points)
    self.assertEqual([v[0] for v in output], ['small', 'left', 'right', 'outside'])
    self.assertEqual(output[0][1][-1], .12)

  def test_devices(self):
    torch = Mock()
    with patch.dict('sys.modules', torch=torch):
      torch.cuda.get_device_name.return_value = 'RTX 4070'
      self.assertEqual(ocr.get_device_info(), ('cuda', 'CUDA (RTX 4070)'))
      torch.cuda.is_available.return_value = False
      self.assertEqual(ocr.get_device_info(), ('cpu', 'CPU'))
      torch.cuda.is_available.side_effect = RuntimeError
      self.assertEqual(ocr.get_device_info(), ('cpu', 'CPU'))
    with patch.dict('sys.modules', torch=None):
      self.assertEqual(ocr.get_device_info(), ('cpu', 'CPU'))

  def test_engines(self):
    yomi = Mock()
    with patch.dict('sys.modules', yomitoku=yomi), patch.object(
        ocr, 'get_device_info', return_value=('cpu', 'CPU')), patch.multiple(
        ocr, _OCR_CACHE=None, _OCR_CACHE_MODEL=None):
      accurate = ocr._get_ocr(ocr.MODEL_ACCURATE)
      self.assertIs(ocr._get_ocr(ocr.MODEL_ACCURATE), accurate)
      yomi.DocumentAnalyzer.assert_called_once_with(
        configs={'ocr': {'text_recognizer': {'model_name': 'parseq-middle-dynw-v5'}}},
        device='cpu', visualize=False, split_text_across_cells=False)
      self.assertIs(ocr._get_ocr(), yomi.OCR.return_value)
      yomi.OCR.assert_called_once_with(
        configs={'text_recognizer': {'model_name': 'parseq-tiny-dynw-v5'}},
        device='cpu', visualize=False)
      ocr._get_ocr(ocr.MODEL_ACCURATE)
      self.assertEqual(yomi.DocumentAnalyzer.call_count, 2)
