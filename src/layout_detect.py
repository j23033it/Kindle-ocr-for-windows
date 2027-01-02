"""Kindle本文の方向と見開きの推定。"""
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from PIL import Image


@dataclass(frozen=True)
class BookLayout:
  spread: str
  direction: str
  gutter_ratio: float | None


def samples(images):
  pages = images[1:-1] if len(images) >= 4 else images
  return [pages[i] for i in np.linspace(0, len(pages)-1, min(len(pages), 9), dtype=int)]


def _ink(path, keep_rules=False):
  with Image.open(path) as image:
    gray = np.asarray(image.convert('L'))
  h, w = gray.shape
  center = gray[int(.15*h):int(.85*h)+1, int(.15*w):int(.85*w)+1]
  bg = np.bincount(center.ravel() // 8).argmax()
  mode = cv2.THRESH_BINARY_INV if bg >= 16 else cv2.THRESH_BINARY
  _, mask = cv2.threshold(gray, 0, 1, mode | cv2.THRESH_OTSU)
  mask[:int(.09*h)] = 0
  mask[int(.89*h):] = 0
  if not keep_rules:
    mask[mask.mean(axis=1) > .72] = 0
  # 画面の一部だけに表示される細い進捗線も除く。
  bars = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1, max(2, w//4)), np.uint8))
  rows = bars.any(axis=1)
  edges = np.flatnonzero(np.diff(np.r_[False, rows, False]))
  for start, end in zip(edges[::2], edges[1::2]):
    if end-start <= max(3, h*.01) and (not keep_rules or start >= .84*h):
      mask[start:end] = 0
  return mask


def detect_writing_direction_from_image(image_path):
  return _direction(_ink(image_path, keep_rules=True))


def _direction(mask):
  # 投影と文字間隔の両方から長い罫線を除く。分割判定用の原画像は維持する。
  h, w = mask.shape
  horizontal = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1, max(20, w//12)), np.uint8))
  vertical = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((max(20, h//12), 1), np.uint8))
  # ページの大半を占める横長セルの格子は、短い文字列の縦の整列に惑わされやすい。
  intersections = horizontal & vertical
  _, _, grid_w, grid_h = cv2.boundingRect(intersections)
  if grid_w >= .55*w and grid_h >= .5*h:
    nx = cv2.connectedComponents(intersections.any(axis=0).astype(np.uint8)[None, :])[0]-1
    ny = cv2.connectedComponents(intersections.any(axis=1).astype(np.uint8)[:, None])[0]-1
    if min(nx, ny) >= 3 and grid_w/(nx-1) >= grid_h/(ny-1):
      return 'horizontal'
  mask = mask & ~(horizontal | vertical)
  x, y, w, h = cv2.boundingRect(mask)
  if not w or not h:
    return None
  body = mask[y:y+h, x:x+w]
  # 列方向に投影して濃淡が大きければ縦書き。行方向も同様に比較する。
  # 漢字の画や部首の間隔を行間として数えないように平滑化する。
  sigma = max(1, min(mask.shape) / 220)
  col, row = (cv2.GaussianBlur(body.mean(axis=i).reshape(1, -1), (0, 1), sigma).std()
              for i in (0, 1))
  score = (col - row) / (col + row + 1e-9)
  _, _, stats, centers = cv2.connectedComponentsWithStats(body)
  # 単語や行がひとつにつながった場合、行同士の距離を文字間隔と誤認しない。
  widths, heights = stats[:, 2], stats[:, 3]
  glyphs = (widths <= 3*heights) & (heights <= 3*widths) & (stats[:, 4] >= 4)
  points = centers[1:][glyphs[1:]]
  if len(points) >= 3:
    # サンプル数を制限して最近傍探索の負荷を抑える。
    votes = []
    for point in points[::max(1, len(points)//300)]:
      dx, dy = (points - point).T
      dist = dx*dx + dy*dy
      dist[dist == 0] = np.inf
      i = dist.argmin()
      if np.isfinite(dist[i]):
        votes.append((dy[i]**2 - dx[i]**2) / dist[i])
    if votes:
      score += .25 * np.mean(votes)
  return 'vertical' if score > 0 else 'horizontal'


def detect_writing_direction(images):
  votes = [detect_writing_direction_from_image(p) for p in samples(images)]
  return 'vertical' if votes.count('vertical') > votes.count('horizontal') else 'horizontal'


def central_gap(intervals, width, force=False):
  """左右の本文を隔てる、通常の列間より広い余白を探す。"""
  gaps = []
  end = 0
  for left, right in sorted(intervals):
    if end and left > end:
      gaps.append((left-end, (end+left)/2))
    end = max(end, right)
  candidates = [(size, mid) for size, mid in gaps if .35*width <= mid <= .65*width]
  if not candidates:
    return None
  size, mid = max(candidates, key=lambda g: (g[0], -abs(g[1]-width/2)))
  others = sorted(s for s, _ in gaps)
  others.remove(size)
  if size < width * (.008 if force else .03):
    return None
  if not force and others and size < 1.65 * median(others):
    return None
  return mid


def detect_spread_gutter_image(image_path, force_spread=False) -> int | None:
  return _gutter(_ink(image_path), force_spread)


def _gutter(mask, force_spread):
  _, _, w, h = cv2.boundingRect(mask)
  if not w or (not force_spread and w < h * 1.05):
    return None
  profile = mask.sum(axis=0)
  edges = np.flatnonzero(np.diff(np.r_[False, profile > h * .012, False]))
  gap = central_gap(zip(edges[::2], edges[1::2]), len(profile), force_spread)
  if gap is None:
    return None
  x = int(gap)
  if not force_spread:
    # 横長画面の中央に寄った単ページや、狭い段間を除外する。
    width = len(profile)
    gap_width = next(end-start for start, end in zip(edges[1::2], edges[2::2])
                     if start <= x <= end)
    # 段間と紛らわしい狭い余白は、左右の本文が画面いっぱいに広がる場合に限る。
    min_width = .80 if gap_width < .045 * width else .60
    if w < min_width * width or abs(x - width/2) > .08 * width:
      return None
  left, right = profile[:x].sum(), profile[x:].sum()
  return x if min(left, right) >= .2 * max(left, right) else None


def analyze_book_layout(images, spread='auto') -> BookLayout:
  ratios, votes = [], []
  singles = 0
  for path in samples(images):
    mask = _ink(path)
    # 全面写真は各方向にインクが分散し、行や列のまとまりが乏しい。
    density = mask.mean()
    body = mask[int(.09*len(mask)):int(.89*len(mask))]
    if (not density or density > .42 or cv2.connectedComponents(mask)[0] < 7
        or max(body.mean(axis=i).std() for i in (0, 1)) < density*.15):
      continue
    votes.append(_direction(_ink(path, keep_rules=True)))
    gap = _gutter(mask, spread != 'auto')
    if gap:
      ratios.append(gap / mask.shape[1])
    else:
      mid = mask.shape[1] // 2
      left, right = mask[:, :mid].sum(), mask[:, mid:].sum()
      if min(left, right) >= .2 * max(left, right):
        singles += 1
  direction = 'vertical' if votes.count('vertical') > votes.count('horizontal') else 'horizontal'
  if spread == 'auto' and (not ratios or len(ratios) < singles):
    spread = 'none'
  if spread in ('auto', 'spread'):
    spread = 'right_first' if direction == 'vertical' else 'left_first'
  if spread == 'none':
    return BookLayout(spread, direction, None)
  if ratios:
    center = median(ratios)
    ratios = [r for r in ratios if abs(r-center) <= .05]
  return BookLayout(spread, direction, median(ratios) if ratios else .5)


def detect_book_spread(images):
  return analyze_book_layout(images).spread != 'none'


def resolve_layout(images, spread, direction, gutter_ratio):
  """単独で呼ばれた場合だけ未確定の情報を補う。"""
  if direction is not None and spread not in ('auto', 'spread'):
    return BookLayout(spread, direction, gutter_ratio)
  layout = analyze_book_layout(images, spread)
  return BookLayout(layout.spread, direction or layout.direction,
                    layout.gutter_ratio if gutter_ratio is None else gutter_ratio)


def page_parts(path, width, spread, force=False, gutter_ratio=None):
  """OCR用画像、元画像上の左端、幅を読む順に返す。"""
  gutter = None
  if spread != 'none':
    gutter = (_gutter(_ink(path), force) if gutter_ratio is None
              else round(width*gutter_ratio))
    if gutter is not None:
      mask = _ink(path, keep_rules=True)
      radius = max(1, width//100)
      rows = mask.any(axis=1).sum()
      crossing = mask[:, gutter-radius:gutter+radius].any(axis=1).sum()
      # 見出しの文字間をつなぐ。左右のページ間の空白は埋めない。
      joined = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((1, radius), np.uint8))
      stats = cv2.connectedComponentsWithStats(joined)[2][1:]
      thin = max(6, int(.008 * len(mask)))
      spans = any(h > thin and w >= .15 * width and x < gutter-radius and x+w > gutter+radius
                  for x, y, w, h, area in stats)
      if spans or (rows and crossing >= .3 * rows):
        gutter = None
  if gutter is None:
    yield path, 0, width
    return
  halves = [(0, gutter), (gutter, width)]
  if spread == 'right_first':
    halves.reverse()
  with TemporaryDirectory() as tmp, Image.open(path) as image:
    for left, right in halves:
      part = Path(tmp) / f'{left}.png'
      image.crop((left, 0, right, image.height)).save(part)
      yield part, left, right-left
