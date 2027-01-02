import unittest

import pymupdf

from src.ocr_layer import insert_page


class LayerTests(unittest.TestCase):
  def test_mixed_direction(self):
    for book, width, height, explicit, expected in [
        ('horizontal', .1, .5, None, 1), ('vertical', .5, .1, None, 0),
        ('horizontal', .5, .1, 'vertical', 1), ('vertical', .1, .5, 'horizontal', 0),
        ('vertical', .2, .2, None, 1)]:
      with self.subTest(book=book, explicit=explicit), pymupdf.open() as doc:
        page = doc.new_page(width=400, height=400)
        insert_page(page, None, 'none', False,
                    lambda _: [('日本', (.2, .2, width, height), explicit)], book)
        with pymupdf.open(stream=doc.tobytes(), filetype='pdf') as pdf:
          self.assertEqual(pdf[0].get_text().strip(), '日本')
          line = pdf[0].get_text('dict')['blocks'][0]['lines'][0]
          self.assertEqual(line['dir'][1], expected)
