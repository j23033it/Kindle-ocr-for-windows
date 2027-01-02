import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw

from src.layout_detect import analyze_book_layout, page_parts


class LayoutTests(unittest.TestCase):
  def setUp(self):
    tmp = TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.path = Path(tmp.name) / 'page.png'

  def draw_page(self, bands, vertical=False):
    image = Image.new('L', (1200, 800), 255)
    draw = ImageDraw.Draw(image)
    dx, dy = (36, 16) if vertical else (16, 36)
    for left, right in bands:
      for x in range(left, right-10, dx):
        for y in range(110, 700, dy):
          draw.rectangle((x, y, x+10, y+10), fill=0)
    return image

  def test_single(self):
    for vertical, bands in [(True, [(300, 900)]), (False, [(120, 580), (620, 1080)]),
                            (False, [(250, 540), (660, 950)])]:
      self.draw_page(bands, vertical).save(self.path)
      layout = analyze_book_layout([self.path])
      self.assertEqual(layout.spread, 'none')
      self.assertEqual(layout.direction, 'vertical' if vertical else 'horizontal')

  def test_table(self):
    image = self.draw_page([(240, 960)])
    draw = ImageDraw.Draw(image)
    for x in range(230, 980, 40):
      draw.line((x, 90, x, 700), fill=0, width=5)
    for y in range(100, 700, 72):
      draw.line((230, y, 970, y), fill=0, width=3)
    image.save(self.path)
    layout = analyze_book_layout([self.path])
    self.assertEqual((layout.direction, layout.spread), ('horizontal', 'none'))

  def test_spreads(self):
    for vertical in (False, True):
      self.draw_page([(80, 530), (670, 1120)], vertical).save(self.path)
      layout = analyze_book_layout([self.path])
      self.assertEqual(layout.spread, 'right_first' if vertical else 'left_first')
      offsets = [x for _, x, _ in page_parts(self.path, 1200, layout.spread, True, .5)]
      self.assertEqual(offsets, [600, 0] if vertical else [0, 600])

  def test_spread_margins(self):
    for outer, gap in [(60, 36), (60, 48), (216, 120)]:
      with self.subTest(outer=outer, gap=gap):
        self.draw_page([(outer, 600-gap//2), (600+gap//2, 1200-outer)]).save(self.path)
        self.assertEqual(analyze_book_layout([self.path]).spread, 'left_first')

  def test_header_rule(self):
    image = self.draw_page([(80, 530), (670, 1120)])
    ImageDraw.Draw(image).line((0, 90, 1199, 90), fill=0, width=3)
    image.save(self.path)
    self.assertEqual([x for _, x, _ in page_parts(self.path, 1200, 'left_first', True, .5)],
                     [0, 600])

  def test_full_page_grid(self):
    image = Image.new('L', (1200, 800), 255)
    draw = ImageDraw.Draw(image)
    for x in range(60, 1141, 120):
      draw.line((x, 90, x, 690), fill=0, width=3)
    for y in range(90, 691, 30):
      draw.line((60, y, 1140, y), fill=0, width=3)
      if y < 690:
        for x in range(70, 1140, 120):
          draw.rectangle((x, y+8, x+10, y+20), fill=0)
    image.save(self.path)
    self.assertEqual(analyze_book_layout([self.path]).direction, 'horizontal')

  def test_crossing(self):
    for table in (False, True):
      image = self.draw_page([(80, 530), (670, 1120)])
      draw = ImageDraw.Draw(image)
      if table:
        draw.rectangle((300, 280, 900, 410), outline=0, width=3)
        draw.line((300, 340, 900, 340), fill=0)
      else:
        for x in range(360, 840, 30):
          draw.rectangle((x, 80, x+22, 102), fill=0)
      image.save(self.path)
      self.assertEqual(list(page_parts(self.path, 1200, 'left_first', True, .5)),
                       [(self.path, 0, 1200)])
