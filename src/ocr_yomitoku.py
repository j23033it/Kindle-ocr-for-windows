"""Yomitoku OCR（日本語特化、無料・ローカル、Windows向け）.

pip install yomitoku が必要。500MB+ のモデルファイルを初回DLする。
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from src.ocr_layer import check_failures, insert_page


def is_available() -> bool:
  try:
    import yomitoku  # noqa: F401
    return True
  except ImportError:
    return False


MODEL_FAST = 'fast'  # 速さ優先（軽量モデル）
MODEL_ACCURATE = 'accurate'  # 精度優先（Yomitoku の標準モデル）

_RECOGNIZER_NAMES = {
  MODEL_FAST: 'parseq-tiny-dynw-v5',
  MODEL_ACCURATE: 'parseq-middle-dynw-v5',
}

# モデルのロードは重いので、プロセス内で使い回す（最後に使った1種類だけ）
_OCR_CACHE = None
_OCR_CACHE_MODEL = None


def get_device_info() -> tuple[str, str]:
  try:
    import torch
    if torch.cuda.is_available():
      return 'cuda', f'CUDA ({torch.cuda.get_device_name(0)})'
  except Exception:
    pass
  return 'cpu', 'CPU'


def _get_ocr(model: str = MODEL_FAST):
  global _OCR_CACHE, _OCR_CACHE_MODEL
  if _OCR_CACHE is None or _OCR_CACHE_MODEL != model:
    configs = {'text_recognizer': {'model_name': _RECOGNIZER_NAMES[model]}}
    device, _ = get_device_info()
    _OCR_CACHE = None
    if model == MODEL_ACCURATE:
      from yomitoku import DocumentAnalyzer
      _OCR_CACHE = DocumentAnalyzer(configs={'ocr': configs}, device=device,
                                    visualize=False, split_text_across_cells=False)
    else:
      from yomitoku import OCR
      _OCR_CACHE = OCR(configs=configs, device=device, visualize=False)
    _OCR_CACHE_MODEL = model
  return _OCR_CACHE


def _bounds(word):
  xs, ys = zip(*word.points)
  return min(xs), min(ys), max(xs), max(ys)


def _gutters(boxes, minimum):
  """左右の端点を別々に探索し、切断位置をまたぐボックスを幅の計算から除く。"""
  from bisect import bisect_left, bisect_right

  starts = sorted(b[0] for b in boxes)
  ends = sorted(b[2] for b in boxes)
  center = (starts[0]+ends[-1])/2
  edges = sorted(set(starts+ends))
  candidates = []
  for a, b in zip(edges, edges[1:]):
    cut = (a+b)/2
    left = bisect_right(ends, cut)
    right = bisect_left(starts, cut)
    if not left or right == len(boxes):
      continue
    gap = starts[right]-ends[left-1]
    if gap >= minimum:
      crossing = right-left
      candidates.append((-crossing, gap, -abs(center-cut), cut))
  return sorted(candidates, reverse=True)


def _body_column(lines, height, gap, tables=()):
  from statistics import median

  widths = []
  sparse = 0
  for line in lines:
    boxes = [_bounds(w) for w in line]
    center = (boxes[0][1]+boxes[0][3])/2
    table = next((t for t in tables if t[1] <= center <= t[3]
                  and t[0] <= boxes[0][0] and boxes[-1][2] <= t[2]), None)
    if table:
      widths.append(table[2]-table[0])
      continue
    end = boxes[0][2]
    largest = 0
    for box in boxes[1:]:
      largest = max(largest, box[0]-end)
      end = max(end, box[2])
    sparse += largest >= gap
    widths.append(end-boxes[0][0])
  boxes = [_bounds(w) for line in lines for w in line]
  width = max(b[2] for b in boxes)-min(b[0] for b in boxes)
  if sparse*2 >= len(lines) or median(widths) < max(6*height, .5*width):
    return None
  return width, min(b[1] for b in boxes), max(b[3] for b in boxes)


def _aligned_table_rows(words, rules, booktabs, *, shifted=False):
  """見出しとデータ行に共通する列間の空白を探す。"""
  from statistics import median

  left, right = min(r[0] for r in rules), max(r[2] for r in rules)
  bands = [[] for _ in rules[1:]]
  for word in words:
    x, y, end, bottom = _bounds(word)
    cy = (y+bottom)/2
    if left <= (x+end)/2 <= right and rules[0][1] <= cy <= rules[-1][3]:
      for band, rule in zip(bands, rules[1:]):
        if cy <= rule[3]:
          band.append(word)
          break

  rows = [_group_lines(band, 'horizontal') for band in bands]
  if not 1 <= len(rows[0]) <= 2:
    return False
  # 等間隔の見出し下線で区切られた本文を背の高い表と誤認しない。
  if not booktabs and any(not 1 <= len(group) <= 2 for group in rows):
    return False
  data = [row for group in rows[1:] for row in group]
  if len(data) < (2 if booktabs else 1):
    return False

  height = median(_bounds(w)[3]-_bounds(w)[1] for band in bands for w in band)
  tol = max(.8*height, 12)

  def neighbors(row):
    cells = []
    for word in row:
      x, _, end, _ = _bounds(word)
      if cells and x-cells[-1][1] < height:
        cells[-1] = (cells[-1][0], max(cells[-1][1], end))
      else:
        cells.append((x, end))
    return list(zip(cells, cells[1:]))

  def aligned(header, cell):
    a, b = header
    x, end = cell
    return (abs(a-x) <= tol or abs(a+b-x-end) <= 2*tol
            or (abs(b-end) <= tol and end-x <= 5*height))

  pairs = [neighbors(row) for row in data]
  if shifted:
    # 小表の下の段組み本文を、次の罫線まで続くデータ行と誤認しない。
    # 段落末の短い行は左右で異なるため、列ごとに長いセルを数える。
    left_long = sum(any(b-a > 10*height for (a, b), _ in row) for row in pairs)
    right_long = sum(any(d-c > 10*height for _, (c, d) in row) for row in pairs)
    if left_long*4 >= len(data) and right_long*4 >= len(data):
      return False
  for header in rows[0]:
    for left, right in neighbors(header):
      matches = sum(any(max(left[1], a[1]) < min(right[0], b[0])
                        and aligned(left, a) and aligned(right, b) for a, b in row)
                    for row in pairs)
      if matches*2 > len(data):
        return True
  return False


def _sparse_table_bands(lines, words, near, h):
  """格子のない横罫線表を見出しと本文の列位置で検証する。"""
  groups = []
  for line in sorted(lines, key=lambda b: b[1]):
    x, _, end, _ = line
    for group in groups:
      a, _, b, _ = group[0]
      if min(end, b)-max(x, a) >= .7*max(end-x, b-a):
        group.append(line)
        break
    else:
      groups.append([line])

  def is_booktabs(rules, *, shifted=False):
    overlap = min(r[2] for r in rules)-max(r[0] for r in rules)
    return (overlap >= .85*max(r[2]-r[0] for r in rules)
            and _aligned_table_rows(words, rules, booktabs=True, shifted=shifted))

  for group in groups:
    distances = [b[1]-a[3] for a, b in zip(group, group[1:])]
    i = 0
    while i+2 < len(group):
      stop = i+1
      if distances[i] <= near:
        while stop < len(group) and distances[stop-1] <= near:
          stop += 1
        # 見出し下線と表題を巻き込む場合は、次の上罫線から始まる表を優先する。
        if stop == i+3 and stop < len(group) and is_booktabs(group[i+1:i+4], shifted=True):
          i += 1
          continue
        rules = group[i:stop]
        # 行ごとに罫線がある表を優先し、前後の別罫線は巻き込まない。
        if len(rules) < 3 or not _aligned_table_rows(words, rules, booktabs=False):
          stop = i+3
          rules = group[i:stop]
          if not is_booktabs(rules):
            i += 1
            continue
      else:
        low = high = distances[i]
        for distance in distances[i:]:
          low, high = min(low, distance), max(high, distance)
          if distance <= near or high > .25*h or high > 2.5*low:
            break
          stop += 1
        rules = group[i:stop]
        if len(rules) < 3 or not _aligned_table_rows(words, rules, booktabs=False):
          i += 1
          continue
      yield (min(r[0] for r in rules), rules[0][1], max(r[2] for r in rules), rules[-1][3])
      i = stop


def _detect_table_bands(img, words=None) -> list[tuple[int, int, int, int]]:
  """重なる横罫線の組、または内部に縦罫線を持つ枠を検出する。"""
  import cv2

  gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
  h, w = gray.shape
  _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
  if cv2.countNonZero(ink) > w*h/2:
    ink = cv2.bitwise_not(ink)

  def rules(horizontal):
    length = max(40, w//4) if horizontal else max(30, h//20)
    thickness = max(6, int((h if horizontal else w)*.01))
    length |= 1
    size = (length, 1) if horizontal else (1, length)
    mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, size),
                            borderType=cv2.BORDER_CONSTANT, borderValue=0)
    for contour in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
      _, _, dx, dy = cv2.boundingRect(contour)
      if (dy if horizontal else dx) > thickness:
        cv2.drawContours(mask, [contour], -1, 0, cv2.FILLED)
    return mask

  horizontal, vertical = rules(True), rules(False)
  _, labels, stats, _ = cv2.connectedComponentsWithStats(horizontal | vertical)
  tables = []
  lines = []
  for label, (x, y, dx, dy, _) in enumerate(stats[1:].tolist(), 1):
    region = (slice(y, y+dy), slice(x, x+dx))
    component = labels[region] == label
    hm = horizontal[region] * component
    vm = vertical[region] * component
    _, _, strokes, _ = cv2.connectedComponentsWithStats(hm)
    vertical_count = cv2.connectedComponents(vm)[0]-1
    if (len(strokes) >= 3 and vertical_count >= 3
        and cv2.connectedComponents(hm & vm)[0] >= 5):
      tables.append((x, y, x+dx-1, y+dy-1))
    else:
      lines.extend((x+a, y+b, x+a+width-1, y+b+height-1)
                   for a, b, width, height, _ in strokes[1:].tolist())

  near = max(100, int(.12*h))
  if words is not None:
    tables.extend(_sparse_table_bands(lines, words, near, h))
    return sorted(tables, key=lambda b: (b[1], b[0]))

  groups = []
  for line in sorted(lines, key=lambda b: b[1]):
    x, y, end, _ = line
    for group in reversed(groups):
      a, _, b, bottom = group[-1]
      if y-bottom <= near and min(end, b)-max(x, a) >= .7*max(end-x, b-a):
        group.append(line)
        break
    else:
      groups.append([line])
  for group in groups:
    if len(group) >= 3:
      tables.append((min(b[0] for b in group), group[0][1],
                     max(b[2] for b in group), group[-1][3]))
  return sorted(tables, key=lambda b: (b[1], b[0]))


def _horizontal_columns(lines, table_bands=()):
  """段をまたぐ行の前後で、左右それぞれの本文行を判定する。"""
  from itertools import groupby
  from statistics import median

  rows = [[(_bounds(w), w) for w in line] for line in lines]
  boxes = [b for row in rows for b, _ in row]
  height = median(b[3]-b[1] for b in boxes)
  separators = set()
  centers = [median((b[1]+b[3])/2 for b, _ in row) for row in rows]
  groups = []
  for row, center in zip(rows, centers):
    parts = []
    end = None
    for box, w in row:
      if end is None or box[0]-end >= height:
        parts.append([])
      parts[-1].append(w)
      end = box[2] if end is None else max(end, box[2])
    # 片段の表のセル間隔をページ全体の列間隔に数えない。
    if any(top <= center <= bottom for _, top, _, bottom in table_bands):
      parts = []
    groups.append(parts)

  for multi, indices in groupby(range(len(rows)), key=lambda i: len(groups[i]) >= 3):
    if not multi:
      continue
    run = list(indices)
    if len(run) < 2:
      continue
    if all(len(groups[i]) == 3 for i in run):
      columns = list(zip(*(groups[i] for i in run)))
      stats = [_body_column(col, height, height) for col in columns]
      spans = [(min(_bounds(line[0])[0] for line in col),
                max(_bounds(line[-1])[2] for line in col)) for col in columns]
      widths = [right-left for left, right in spans]
      # 前後の本文がこの段間を横切る場合は、本文中の多列表とみなす。
      cuts = [(a[1]+b[0])/2 for a, b in zip(spans, spans[1:])]
      neighbors = [i for i in (run[0]-1, run[-1]+1) if 0 <= i < len(rows)]
      incompatible = any(b[0] < cut < b[2] for i in neighbors for b, _ in rows[i]
                         for cut in cuts if b[2]-b[0] < .8*(spans[-1][1]-spans[0][0]))
      if (all(stats) and min(widths) >= .55*max(widths) and not incompatible
          and all(a[1] < b[0] for a, b in zip(spans, spans[1:]))):
        for i in neighbors:
          if len(rows[i]) == 1:
            separators.add(i)
        continue
    separators.update(run)
  body = [b for i, row in enumerate(rows) if i not in separators for b, _ in row]
  if not body:
    return None
  for _, gap, _, cut in _gutters(body, height):
    spanning = [(top, bottom) for x, top, end, bottom in table_bands if x < cut < end]
    side_tables = [[t for t in table_bands if t[2] <= cut],
                   [t for t in table_bands if t[0] >= cut]]
    crossing = [i for i, row in enumerate(rows)
                if i in separators or any(a <= centers[i] <= b for a, b in spanning)
                or any(b[0] < cut < b[2] for b, _ in row)]
    output = []
    start = 0
    split = False
    for stop in crossing + [len(rows)]:
      band = rows[start:stop]
      start = stop+1
      left = [w for row in band for b, w in row if b[2] <= cut]
      right = [w for row in band for b, w in row if b[0] >= cut]
      sides = [_group_lines(side, 'horizontal') for side in (left, right)]
      count = min(map(len, sides))
      columns = None
      if count >= 3:
        columns = _body_pair(sides, height, gap, side_tables)
      if columns:
        split = True
        output.extend(columns)
      else:
        output.extend(w for row in band for _, w in row)
      if stop < len(rows):
        output.extend(lines[stop])
    if split:
      return output
  return None


def _body_pair(sides, height, gap, side_tables):
  stats = [_body_column(lines, height, gap, tables)
           for lines, tables in zip(sides, side_tables)]
  # 3段組みでは片側にさらにガターがある。各段を独立に検証する。
  index = None
  if len(sides) == 2:
    if stats.count(None) == 1:
      index = stats.index(None)
    elif all(stats) and min(s[0] for s in stats) < .55*max(s[0] for s in stats):
      index = max(range(2), key=lambda i: stats[i][0])
  if index is not None:
    words = [w for line in sides[index] for w in line]
    boxes = [_bounds(w) for w in words]
    for _, inner_gap, _, cut in _gutters(boxes, height):
      if any(b[0] < cut < b[2] for b in boxes):
        continue
      parts = [_group_lines([w for w, b in zip(words, boxes) if (b[2] <= cut) == left],
                            'horizontal') for left in (True, False)]
      if min(map(len, parts)) >= 2 and not any(t[0] < cut < t[2] for t in side_tables[index]):
        tables = [[t for t in side_tables[index] if t[2] <= cut],
                  [t for t in side_tables[index] if t[0] >= cut]]
        result = _body_pair(sides[:index]+parts+sides[index+1:], height, min(gap, inner_gap),
                            side_tables[:index]+tables+side_tables[index+1:])
        if result:
          return result
  if not all(stats):
    return None
  widths, tops, bottoms = zip(*stats)
  if min(widths) < .55*max(widths):
    return None
  if min(bottoms)-max(tops) < .3*min(b-t for _, t, b in stats):
    return None
  return [w for lines, tables in zip(sides, side_tables) for w in
          (_horizontal_columns(lines, tables) or [word for line in lines for word in line])]


def _group_lines(words, direction):
  """行・列の中心のずれを文字の厚みの半分まで許容する。"""
  def position(word):
    x, y, right, bottom = _bounds(word)
    if direction == 'vertical':
      return -(x + right) / 2, right - x, y, word
    return (y + bottom) / 2, bottom - y, x, word

  lines = []
  for center, size, start, word in sorted(map(position, words), key=lambda item: item[0]):
    if not lines or center - anchor > min(size, thickness) / 2:
      lines.append([])
      anchor, thickness = center, size
    lines[-1].append((start, word))
  lines = [[word for _, word in sorted(line, key=lambda item: item[0])] for line in lines]
  return lines


def _mostly_vertical(items):
  return sum(getattr(item, 'direction', None) == 'vertical' for item in items)*2 > len(items)


def _sort_words_reading_order(words, direction=None, detect_columns=False, table_bands=()):
  words = list(words)
  if not direction:
    direction = 'vertical' if _mostly_vertical(words) else 'horizontal'
  lines = _group_lines(words, direction)
  if detect_columns and direction == 'horizontal' and len(lines) >= 3:
    columns = _horizontal_columns(lines, table_bands)
    if columns is not None:
      return columns
  return [word for line in lines for word in line]


def _layout_order(elements):
  rows = sorted(elements, key=lambda e: (e.box[1], e.box[0]))
  if len(rows) < 2:
    return rows
  boxes = [e.box for e in rows]
  rank = {id(e): i for i, e in enumerate(elements)}
  for _, _, _, cut in _gutters(boxes, 0):
    output, band = [], []
    split = False
    for element in rows + [None]:
      if element is not None and not element.box[0] < cut < element.box[2]:
        band.append(element)
        continue
      band.sort(key=lambda e: rank[id(e)])
      left = [e for e in band if e.box[2] <= cut]
      right = [e for e in band if e.box[0] >= cut]
      if left and right and all(
          min(e.box[1] for e in side) < max(e.box[3] for e in other)
          for side, other in ((left, right), (right, left))):
        output.extend(_layout_order(left))
        output.extend(_layout_order(right))
        split = True
      else:
        output.extend(band)
      band = []
      if element is not None:
        output.append(element)
    if split:
      return output
  return elements


def _order_words_from_document_result(results):
  """要素の順に単語を取り出す。同じ文字列も検出位置ごとに独立に扱う。"""
  remaining = {}
  for i, word in enumerate(results.words or []):
    x, y, right, bottom = _bounds(word)
    remaining[i] = (word, (x + right) / 2, (y + bottom) / 2)
  groups = {}

  def take(element):
    left, top, right, bottom = element.box
    indices = [i for i, (_, x, y) in remaining.items()
               if left <= x <= right and top <= y <= bottom]
    groups[id(element)] = _sort_words_reading_order(
      (remaining.pop(i)[0] for i in indices), getattr(element, 'direction', None))

  def order(element):
    value = getattr(element, 'order', None)
    return value if value is not None else float('inf')

  elements = [elem for kind in ('paragraphs', 'tables', 'figures')
              for elem in getattr(results, kind, None) or []]
  elements.sort(key=order)
  if not (_mostly_vertical(results.paragraphs) or _mostly_vertical(results.words or [])):
    headers, body, footers = [], [], []
    for element in elements:
      role = getattr(element, 'role', None)
      target = headers if role == 'page_header' else footers if role == 'page_footer' else body
      target.append(element)
    elements = headers + _layout_order(body) + footers
  paragraph_ids = {id(p) for p in results.paragraphs}
  sequence = []
  for element in elements:
    for cell in sorted(getattr(element, 'cells', None) or [], key=lambda c: (c.row, c.col)):
      take(cell)
      sequence.append(cell)
    for paragraph in sorted(getattr(element, 'paragraphs', None) or [], key=order):
      take(paragraph)
      sequence.append(paragraph)
    if id(element) in paragraph_ids:
      take(element)
    sequence.append(element)
  for element in elements:
    if id(element) not in groups:
      take(element)
  ordered = [word for element in sequence for word in groups[id(element)]]
  ordered.extend(_sort_words_reading_order((w for w, _, _ in remaining.values()), detect_columns=True))
  return ordered


def _split_spanning_table_words(ocr, img, results):
  """複数セルに入る語だけをまとめて再認識し、失敗時は元の語を維持する。"""
  points, spans = [], {}
  for i, word in enumerate(results.words):
    x, y, right, bottom = _bounds(word)
    for table in results.tables:
      tx, ty, tr, tb = table.box
      if right <= tx or bottom <= ty or x >= tr or y >= tb:
        continue
      parts = []
      for cell in table.cells:
        a, b, c, d = cell.box
        l, t, r, end = max(x, a), max(y, b), min(right, c), min(bottom, d)
        width, height = right-x, bottom-y
        if word.direction == 'vertical' and height > width:
          valid = end-t >= max(6, .5*width) and r-l >= .5*width
        else:
          valid = r-l >= max(6, .5*height) and end-t >= .5*height
        if valid:
          parts.append([[l, t], [r, t], [r, end], [l, end]])
      if len(parts) >= 2:
        spans[i] = range(len(points), len(points)+len(parts))
        points.extend(parts)
        break
  if not points:
    return
  try:
    rec, _ = ocr.text_recognizer(img, points)
    replacements = {}
    for i, indices in spans.items():
      if all(rec.contents[j].strip() and rec.scores[j] >= .3 for j in indices):
        replacements[i] = [results.words[i].model_copy(update=dict(
          points=points[j], content=rec.contents[j], direction=rec.directions[j],
          rec_score=rec.scores[j])) for j in indices]
  except Exception:
    return
  results.words = [part for i, word in enumerate(results.words)
                   for part in replacements.get(i, [word])]


def ocr_image_with_yomitoku(
  image_path: Path,
  languages: list[str] = None,
  model: str = MODEL_FAST,
) -> list[tuple[str, tuple, Optional[str]]]:
  """Yomitoku で OCR し、(テキスト, 正規化座標, 方向) のリストを返す."""
  try:
    from yomitoku.data.functions import load_image
  except ImportError:
    raise RuntimeError(
      'Yomitoku がインストールされていません。\n'
      'ターミナルで:  pip install yomitoku\n'
      '（初回起動時にモデルファイルが自動DLされます。500MB前後）'
    )

  ocr = _get_ocr(model)
  img = load_image(str(image_path))
  if isinstance(img, list):  # 新しい版はページ画像のリストを返す
    img = img[0]
  results = ocr(img)[0]
  if model == MODEL_ACCURATE:
    _split_spanning_table_words(ocr, img, results)

  # 画像サイズ
  import pymupdf as fitz
  pix = fitz.Pixmap(str(image_path))
  img_w, img_h = pix.width, pix.height

  output: list[tuple[str, tuple, Optional[str]]] = []
  words = (_order_words_from_document_result(results) if model == MODEL_ACCURATE
           else _sort_words_reading_order(results.words or [], detect_columns=True,
                                          table_bands=_detect_table_bands(img, results.words)))
  for word in words:
    text = getattr(word, 'content', '') or getattr(word, 'text', '')
    if text:
      x1, y1, x2, y2 = _bounds(word)
      box = (x1 / img_w, 1 - y2 / img_h, (x2 - x1) / img_w, (y2 - y1) / img_h)
      output.append((str(text), box, getattr(word, 'direction', None)))

  return output


def build_searchable_pdf_from_images(
  images: list[Path],
  output_pdf: Path,
  languages: list[str] = None,
  progress: Optional[Callable[[int, int, str], None]] = None,
  model: str = MODEL_FAST,
  spread: str = 'auto', direction=None, gutter_ratio=None,
  display_images: Optional[list[Path]] = None,
  stop_cb: Optional[Callable[[], bool]] = None,
) -> Path:
  """Yomitoku で OCR して検索可能 PDF を生成."""
  import pymupdf as fitz

  if not is_available():
    raise RuntimeError(
      'Yomitoku が未インストールです。\n'
      'pip install yomitoku を実行してください（500MB+のモデルが初回DLされます）。'
    )

  output_pdf = Path(output_pdf)
  output_pdf.parent.mkdir(parents=True, exist_ok=True)

  total = len(images)
  if total == 0:
    raise ValueError('画像が0枚です')

  if progress:
    mode = '精度優先・図表レイアウト解析' if model == MODEL_ACCURATE else '速さ優先・軽量モデル'
    progress(0, total, f'Yomitoku ({get_device_info()[1]} / {mode})')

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
      progress(i, total, f'Yomitoku OCR: {i + 1}/{total} ページ')

    img_path = Path(img_path)
    pix = fitz.Pixmap(str(img_path))
    page_w, page_h = pix.width, pix.height
    page = doc.new_page(width=page_w, height=page_h)
    disp_path = display_images[i] if display_images else img_path
    page.insert_image(page.rect, filename=str(disp_path))

    try:
      insert_page(page, img_path, spread, True,
                  lambda part: ocr_image_with_yomitoku(part, languages, model), direction, gutter_ratio)
    except Exception as e:
      failed += 1
      last_error = str(e)

  check_failures(doc, failed, total, last_error, progress)
  if progress:
    progress(total, total, '保存中…')
  doc.save(str(output_pdf), garbage=4, deflate=True)
  doc.close()
  return output_pdf
