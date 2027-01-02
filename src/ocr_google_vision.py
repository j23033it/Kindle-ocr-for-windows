"""Google Cloud Vision API による OCR（REST API直叩き、軽量）.

google-cloud-vision SDK は重いので、urllib で直接呼ぶ。
APIキー方式（OAuth不要、シンプル）を使用。
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from src.ocr_layer import check_failures, insert_page


VISION_ENDPOINT = 'https://vision.googleapis.com/v1/images:annotate'


def _break_type(word):
  for obj in (word['symbols'][-1], word):
    br = obj.get('property', {}).get('detectedBreak', {}).get('type')
    if br:
      return br


def _vertices(obj):
  return obj.get('boundingBox', {}).get('vertices', [])


def _append_line(results, words, width, height):
  text, vertices, centers = '', [], []
  for word in words:
    symbols = word['symbols']
    text += ''.join(symbol.get('text', '') for symbol in symbols)
    if _break_type(word) in ('SPACE', 'SURE_SPACE'):
      text += ' '
    vertices.extend(_vertices(word))
    for symbol in symbols:
      box = _vertices(symbol)
      if box:
        vertices.extend(box)
        centers.append(tuple(sum(v.get(k, 0) for v in box)/len(box) for k in ('x', 'y')))
  if not vertices or not text.strip():
    return
  xs, ys = ([v.get(k, 0) for v in vertices] for k in ('x', 'y'))
  bbox = (min(xs)/width, 1-max(ys)/height, (max(xs)-min(xs))/width, (max(ys)-min(ys))/height)
  direction = None
  if len(centers) > 1:
    dx, dy = (abs(a-b) for a, b in zip(centers[0], centers[-1]))
    direction = 'vertical' if dy > dx else 'horizontal'
  results.append((text.strip(), bbox, direction))


def ocr_image(image_path: Path, api_key: str, languages: list[str] = None) -> list[tuple]:
  """行ごとの文字列、左下原点の正規化座標、書字方向を返す。"""
  image_path = Path(image_path)
  data = image_path.read_bytes()
  b64 = base64.b64encode(data).decode('ascii')

  request_body = {
    'requests': [{
      'image': {'content': b64},
      'features': [{'type': 'DOCUMENT_TEXT_DETECTION'}],
    }],
  }

  if languages:
    request_body['requests'][0]['imageContext'] = {'languageHints': languages}

  url = f'{VISION_ENDPOINT}?key={api_key}'
  req = urllib.request.Request(
    url,
    data=json.dumps(request_body).encode('utf-8'),
    headers={'Content-Type': 'application/json'},
    method='POST',
  )

  try:
    with urllib.request.urlopen(req, timeout=60) as resp:
      result = json.loads(resp.read())
  except urllib.error.HTTPError as e:
    body = e.read().decode('utf-8', errors='ignore')
    raise RuntimeError(f'Google Vision API エラー HTTP {e.code}: {body[:300]}')
  except Exception as e:
    raise RuntimeError(f'Google Vision API 接続失敗: {e}')

  responses = result.get('responses', [])
  if not responses:
    return []

  resp0 = responses[0]
  if 'error' in resp0:
    msg = resp0['error'].get('message', '不明')
    raise RuntimeError(f'Google Vision API: {msg}')

  full_annotation = resp0.get('fullTextAnnotation', {})
  if not full_annotation:
    return []

  # 画像サイズ取得
  try:
    import pymupdf as fitz
    pix = fitz.Pixmap(str(image_path))
    img_w, img_h = pix.width, pix.height
  except Exception:
    from PIL import Image
    with Image.open(image_path) as im:
      img_w, img_h = im.size

  results: list[tuple] = []
  # block/paragraph/word/symbol の構造を上から下に走査して text を組み立てる
  for page in full_annotation.get('pages', []):
    for block in page.get('blocks', []):
      for para in block.get('paragraphs', []):
        line = []
        for word in para.get('words', []):
          symbols = word.get('symbols', [])
          if not symbols:
            continue
          line.append(word)
          br = _break_type(word)
          if br in ('LINE_BREAK', 'EOL_SURE_SPACE'):
            _append_line(results, line, img_w, img_h)
            line = []
        if line:
          _append_line(results, line, img_w, img_h)

  return results


def build_searchable_pdf_from_images(
  images: list[Path],
  output_pdf: Path,
  api_key: str,
  languages: list[str] = None,
  progress: Optional[Callable[[int, int, str], None]] = None,
  spread: str = 'auto', direction=None, gutter_ratio=None,
  display_images: Optional[list[Path]] = None,
  stop_cb: Optional[Callable[[], bool]] = None,
) -> Path:
  """Google Vision で OCR して検索可能 PDF を生成."""
  import pymupdf as fitz

  if not api_key:
    raise ValueError('Google Vision API キーが未設定です。設定画面で入力してください。')

  output_pdf = Path(output_pdf)
  output_pdf.parent.mkdir(parents=True, exist_ok=True)

  total = len(images)
  if total == 0:
    raise ValueError('画像が0枚です')

  from src.layout_detect import resolve_layout
  layout = resolve_layout(images, spread, direction, gutter_ratio)
  spread, direction, gutter_ratio = layout.spread, layout.direction, layout.gutter_ratio
  doc = fitz.open()
  failed = 0
  last_error = None
  for i, img_path in enumerate(images):
    if stop_cb and stop_cb():
      from src.kindle_capture import CaptureStopped
      doc.close()
      raise CaptureStopped('中断されました')
    if progress:
      progress(i, total, f'Google Vision OCR: {i + 1}/{total} ページ')

    img_path = Path(img_path)
    pix = fitz.Pixmap(str(img_path))
    page_w, page_h = pix.width, pix.height
    page = doc.new_page(width=page_w, height=page_h)
    disp_path = display_images[i] if display_images else img_path
    page.insert_image(page.rect, filename=str(disp_path))

    try:
      insert_page(page, img_path, spread, True,
                  lambda part: ocr_image(part, api_key, languages), direction, gutter_ratio)
    except Exception as e:
      failed += 1
      last_error = str(e)

  check_failures(doc, failed, total, last_error, progress)
  if progress:
    progress(total, total, '保存中…')
  doc.save(str(output_pdf), garbage=4, deflate=True)
  doc.close()
  return output_pdf
