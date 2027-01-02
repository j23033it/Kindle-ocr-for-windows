"""OCR済みPDFからMarkdownファイルを生成.

PyMuPDF で抽出 → 読む順に並べ替え → 軽くクリーンアップ → ページ区切りでマーク
"""

from __future__ import annotations

import re
from pathlib import Path


# 1画面に写っているページの並び
SPREAD_AUTO = 'auto'
SPREAD_AUTO_ORDER = 'spread'
SPREAD_NONE = 'none'  # 単ページ
SPREAD_LEFT_FIRST = 'left_first'  # 見開き。左ページ → 右ページの順に読む
SPREAD_RIGHT_FIRST = 'right_first'  # 見開き。右ページ → 左ページの順に読む


_NOISE_PATTERNS = [
  # OCR ガベージ: 大量のスペースで区切られた1-2文字の文字列が並ぶ行
  re.compile(r'^(?:\s{2,}[\W_]{1,3}){5,}.*$', re.MULTILINE),
]


def clean_text(text: str) -> str:
  """OCR由来のノイズを除去し、空白を整える。"""
  # ノイズパターン除去
  for pat in _NOISE_PATTERNS:
    text = pat.sub('', text)
  # 半角空白の暴走を圧縮（OCRで生じる単語間の異常な空白）
  text = re.sub(r' {3,}', '  ', text)
  # 1〜2文字だけで終わる行（ノイズ）
  text = re.sub(r'^\s*[\W_]{1,2}\s*$\n?', '', text, flags=re.MULTILINE)
  # 連続する空白行を最大2行に
  text = re.sub(r'\n{3,}', '\n\n', text)
  # 行末のスペース除去
  text = re.sub(r'[ \t]+\n', '\n', text)
  # ハイフンで折り返した語をくっつける (英語)
  text = re.sub(r'(\w)-\n(\w)', r'\1\2', text)
  return text.strip()


def _join_fragments(fragments: list[tuple], vertical: bool) -> list[str]:
  """断片を行（縦書きなら列）にまとめ、読む順の文字列リストにする.

  横書きは上の行から下へ、縦書きは右の列から左へ並べる。
  fragments の各要素は (文字列, (x0, y0, x1, y1))。
  """
  # (行の並び順, 太さ, 行内の開始, 行内の終了, 文字列) に置き換えて縦横を同じ処理にする
  items = []
  for text, (x0, y0, x1, y1) in fragments:
    if vertical:
      items.append((-(x0 + x1) / 2, x1 - x0, y0, y1, text))
    else:
      items.append(((y0 + y1) / 2, y1 - y0, x0, x1, text))
  items.sort(key=lambda it: it[0])

  rows: list[list[tuple]] = []
  for it in items:
    # 中心のずれが太さの半分未満なら同じ行とみなす（ルビは別の行になる）
    if rows and it[0] - rows[-1][0][0] < max(it[1], rows[-1][0][1]) / 2:
      rows[-1].append(it)
    else:
      rows.append([it])

  lines = []
  for row in rows:
    row.sort(key=lambda it: it[2])
    line = row[0][4]
    for prev, cur in zip(row, row[1:]):
      gap = cur[2] - prev[3]
      line += (' ' if gap > min(prev[1], cur[1]) / 2 else '') + cur[4]
    lines.append(line)
  return lines


def _find_gutter(boxes: list[tuple], page_width: float) -> float:
  """見開きの境目のx座標を返す.

  撮影範囲によって境目は中央からずれるので、中央付近で文字が通らない一番広い帯を探す。
  """
  steps = [page_width * i / 200 for i in range(70, 131)]  # 幅の35%〜65%
  crossing = [sum(x0 < x < x1 for x0, _, x1, _ in boxes) for x in steps]
  fewest = min(crossing)
  best: list[float] = []
  current: list[float] = []
  for x, n in zip(steps, crossing):
    current = current + [x] if n == fewest else []
    if len(current) > len(best):
      best = current
  return (best[0] + best[-1]) / 2


def _fragments(page):
  """PDFの1ページから文字を読む順に取り出す。見開きなら片ページずつ処理する."""
  import pymupdf

  fragments = []  # (文字列, 枠, 縦書きか)
  for block in page.get_text('dict', flags=pymupdf.TEXTFLAGS_TEXT)['blocks']:
    for line in block.get('lines', []):
      text = ''.join(span['text'] for span in line['spans']).strip()
      if text:
        fragments.append((text, line['bbox'], abs(line['dir'][1]) > abs(line['dir'][0])))
  return fragments


def _resolve_spread(doc, spread):
  from src.layout_detect import central_gap
  vertical = votes = singles = 0
  for page in doc:
    fragments = _fragments(page)
    if not fragments:
      continue
    vertical += sum(len(t) if v else -len(t) for t, _, v in fragments)
    boxes = [b for _, b, _ in fragments]
    gap = central_gap([(b[0], b[2]) for b in boxes], page.rect.width)
    # 短行では余白の中点が画面中央から大きく外れる。
    if not gap and all(b[2] < .49*page.rect.width or b[0] > .51*page.rect.width for b in boxes):
      gap = page.rect.width / 2
    if gap:
      left = sum(b[2]-b[0] for b in boxes if b[2] <= gap)
      right = sum(b[2]-b[0] for b in boxes if b[0] >= gap)
      if min(left, right) >= .2 * max(left, right):
        votes += 1
    elif any(b[0] < page.rect.width/2 < b[2] for b in boxes):
      singles += 1
  if spread == SPREAD_AUTO and (not votes or votes < singles):
    return SPREAD_NONE
  return SPREAD_RIGHT_FIRST if vertical > 0 else SPREAD_LEFT_FIRST


def _extract_page_text(page, spread: str = SPREAD_NONE, gutter_ratio=None, direction=None) -> str:
  fragments = _fragments(page)
  if spread == SPREAD_NONE or not fragments:
    return _order_fragments(fragments, direction)

  boxes = [bbox for _, bbox, _ in fragments]
  gutter = (page.rect.width * gutter_ratio if gutter_ratio is not None
            else _find_gutter(boxes, page.rect.width))
  crossing = [t for t, (x0, _, x1, _), _ in fragments if x0 < gutter < x1]
  if (len(crossing)*4 >= len(fragments) or
      sum(map(len, crossing))*3 >= sum(len(t) for t, _, _ in fragments)):
    return _order_fragments(fragments, direction)
  left = [f for f in fragments if (f[1][0] + f[1][2]) / 2 < gutter]
  right = [f for f in fragments if (f[1][0] + f[1][2]) / 2 >= gutter]
  halves = [right, left] if spread == SPREAD_RIGHT_FIRST else [left, right]
  return '\n\n'.join(text for text in (_order_fragments(half, direction) for half in halves) if text)


def _order_fragments(fragments: list[tuple], direction=None) -> str:
  """1ページ分の断片を読む順に並べて、行ごとの文字列にする."""
  # 1文字だけの断片は向きを判別できないので、本文の向きに合わせる
  single = [f[:2] for f in fragments if len(f[0]) == 1]
  vertical = [f[:2] for f in fragments if len(f[0]) > 1 and f[2]]
  horizontal = [f[:2] for f in fragments if len(f[0]) > 1 and not f[2]]

  def count(fragments):
    return sum(len(text) for text, _ in fragments)

  is_vertical = count(vertical) > count(horizontal)
  if not vertical and not horizontal:
    is_vertical = direction == "vertical"
  main, other = (vertical, horizontal) if is_vertical else (horizontal, vertical)
  main = main + single
  if not main:
    return ''

  # 本文と向きが違うもの（縦書き本の見出しやページ番号）は、本文より上なら前、それ以外は後ろに置く
  top = min(bbox[1] for _, bbox in main)
  before = [f for f in other if f[1][3] <= top]
  after = [f for f in other if f[1][3] > top]
  return '\n'.join(
    _join_fragments(before, not is_vertical)
    + _join_fragments(main, is_vertical)
    + _join_fragments(after, not is_vertical)
  )


def export_pdf_to_markdown(
  pdf_path: Path, md_path: Path, book_title: str = '', spread: str = SPREAD_AUTO,
  direction=None, gutter_ratio=None,
) -> Path:
  """OCR済みPDF → Markdownファイル.

  Args:
    pdf_path: 入力PDF（OCR済み・テキストレイヤーあり）
    md_path: 出力 .md ファイル
    book_title: 書名（先頭にタイトルとして書く）
    spread: 1画面に写っているページの並び（SPREAD_* のどれか）

  Returns:
    生成されたmdパス

  Raises:
    FileNotFoundError: 入力PDF不在
  """
  pdf_path = Path(pdf_path)
  md_path = Path(md_path)
  md_path.parent.mkdir(parents=True, exist_ok=True)

  if not pdf_path.exists():
    raise FileNotFoundError(f'入力PDFが存在しません: {pdf_path}')

  import pymupdf
  with pymupdf.open(str(pdf_path)) as doc:
    if spread in (SPREAD_AUTO, SPREAD_AUTO_ORDER):
      spread = _resolve_spread(doc, spread)
    pages = [_extract_page_text(page, spread, gutter_ratio, direction) for page in doc]

  lines: list[str] = []
  if book_title:
    lines.append(f'# {book_title}\n')
    lines.append(f'> OCRで抽出した本文。誤認識を含む可能性があります。\n')

  for i, page_text in enumerate(pages, start=1):
    cleaned = clean_text(page_text)
    if not cleaned:
      continue
    lines.append(f'\n---\n\n## p.{i}\n\n{cleaned}\n')

  md_path.write_text('\n'.join(lines), encoding='utf-8')
  return md_path
