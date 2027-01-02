"""各エンジン共通の透明テキスト配置。"""
from src.layout_detect import page_parts


def _insert_invisible_text(page, text: str, x: float, y: float, w: float, h: float, direction=None, *, fallback=None):
  """文字の位置に透明テキストを置く。縦長の枠は縦書きとみなし90度回転させる."""
  import pymupdf as fitz
  if direction is None:
    direction = fallback
    if len(text) > 1:
      if h > w * 1.5:
        direction = 'vertical'
      elif w > h * 1.5:
        direction = 'horizontal'
  vertical = direction == 'vertical'
  length, thickness = (h, w) if vertical else (w, h)
  unit = fitz.get_text_length(text, fontname='japan-s', fontsize=1) or len(text)
  fs = max(min(length / unit, thickness), 0.1)
  if vertical:
    page.insert_text(fitz.Point(x + w * 0.15, y), text, fontsize=fs,
                     fontname='japan-s', rotate=270, render_mode=3)
  else:
    page.insert_text(fitz.Point(x, y + h * 0.85), text, fontsize=fs,
                     fontname='japan-s', render_mode=3)


def insert_page(page, path, order, force, recognize, direction=None, gutter_ratio=None):
  width, height = page.rect.width, page.rect.height
  for part, offset, part_width in page_parts(path, int(width), order, force, gutter_ratio):
    for text, (x, y, w, h), *orientation in recognize(part):
      # Vision形式の正規化座標（左下原点）からPDF上の座標に戻す。
      _insert_invisible_text(page, text, offset + x*part_width, (1-y-h)*height,
                             w*part_width, h*height, orientation[0] if orientation else None,
                             fallback=direction)


def check_failures(doc, failed, total, last_error, progress):
  if failed == total:
    doc.close()
    raise RuntimeError(f'OCRが全ページで失敗しました: {last_error}')
  if failed and progress:
    progress(total, total, f'⚠️ {failed}/{total} ページでOCR失敗')
