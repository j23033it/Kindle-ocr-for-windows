"""既存 PDF を OCR 用の RGB ページにレンダリングする。"""
from math import ceil
from pathlib import Path

import pymupdf as fitz

from src.kindle_capture import CaptureStopped


def open_pdf(path):
  try:
    doc = fitz.open(path)
  except Exception as exc:
    raise ValueError(f'PDFを開けません: {path}') from exc
  if not doc.is_pdf or doc.needs_pass or not doc.page_count:
    doc.close()
    raise ValueError('パスワード保護のない1ページ以上のPDFを指定してください')
  return doc


MAX_PIXELS = 25_000_000


def _smask_size(doc, mask):
  # Resolve indirect dimensions without decoding the mask's pixel buffer.
  size = []
  for key in ('Width', 'Height'):
    try:
      kind, value = doc.xref_get_key(mask, key)
      if kind == 'xref':
        value = doc.xref_object(int(value.split()[0]))
      size.append(int(value))
    except (ValueError, RuntimeError, IndexError):
      return None
  return tuple(size)


def _scale(page):
  area = page.rect.get_area()
  masks = {xref: mask for xref, mask, *_ in page.get_images(full=True) if mask > 0}
  images = []
  for image in page.get_image_info(xrefs=True):
    bounds = fitz.Rect(image['bbox']) * page.rotation_matrix
    visible = (bounds & page.rect).get_area()
    if not visible:
      continue
    images.append((visible, image, bounds))
  threshold = .05 * area
  # Small tiles can collectively carry the text layer of a compressed scan.
  small_area = sum(item[0] for item in images if item[0] < threshold)
  candidates = images
  if small_area < threshold:
    candidates = [item for item in images if item[0] >= threshold] or images
  scale = 1.
  for _, image, bounds in candidates:
    w, h = image['width'], image['height']
    mask = masks.get(image['xref'])
    if mask and (size := _smask_size(page.parent, mask)):
      w = max(w, size[0])
      h = max(h, size[1])
    transform = fitz.Matrix(image['transform']) * page.rotation_matrix
    if abs(transform.b) > abs(transform.a):
      w, h = h, w
    scale = max(scale, w / bounds.width, h / bounds.height)
  visible_text = any(span['type'] != 3 and span.get('opacity', 1) > 0 and span['chars']
                     for span in page.get_texttrace())
  if not images or visible_text or page.get_drawings():
    scale = max(scale, 300 / 72)
  if not (len(images) == 1 and images[0][0] >= .9 * area
          and images[0][1]['xref'] not in masks):
    scale = max(scale, 1600 / max(page.rect.width, page.rect.height))
  scale = min(scale, (MAX_PIXELS / area) ** .5)
  # MuPDF rounds the outer edges up to whole pixels.
  width, height = page.rect.width, page.rect.height
  if ceil(width * scale) * ceil(height * scale) > MAX_PIXELS:
    scale = min(scale, (MAX_PIXELS // ceil(width * scale)) / height)
  return scale


def extract_pdf_pages(pdf_path: Path, output_dir: Path, progress=None, stop_cb=None) -> list[Path]:
  output_dir.mkdir(parents=True, exist_ok=True)
  paths = []
  with open_pdf(pdf_path) as doc:
    total = len(doc)
    for i in range(total):
      if stop_cb and stop_cb():
        raise CaptureStopped('中断されました')
      try:
        page = doc[i]
        scale = _scale(page)
        path = output_dir / f'{i:04d}.png'
        page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).save(path)
      except Exception as exc:
        raise RuntimeError(f'PDFの{i + 1}ページ目の読み込みに失敗しました: {exc}') from exc
      paths.append(path)
      if progress:
        progress(i + 1, total, f'PDF読み込み中: {i + 1}/{total} ページ')
  return paths
