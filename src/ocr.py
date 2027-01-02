"""ocrmypdf を呼び出してPDFをOCR化.

tesseract の言語データが必要（jpn, eng）。
"""

from __future__ import annotations

import glob
import os
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable, Optional


# OCRエンジン識別子
ENGINE_AUTO = 'auto'
ENGINE_TESSERACT = 'tesseract'
ENGINE_GOOGLE_VISION = 'google_vision'
ENGINE_YOMITOKU = 'yomitoku'


def get_default_engine() -> str:
  """Yomitoku が利用できない場合は Tesseract を使う."""
  try:
    from src.ocr_yomitoku import is_available as yomi_available
    if yomi_available():
      return ENGINE_YOMITOKU
  except ImportError:
    pass
  return ENGINE_TESSERACT


def list_available_engines() -> list[tuple[str, str]]:
  """利用可能なOCRエンジンを (識別子, 表示名) で返す."""
  from src.settings import get_google_api_key

  engines = []
  # Yomitoku は入っていれば候補に出す
  try:
    from src.ocr_yomitoku import is_available as yomi_available
    if yomi_available():
      engines.append((ENGINE_YOMITOKU, 'Yomitoku（日本語特化・無料）'))
  except ImportError:
    pass

  engines.append((ENGINE_TESSERACT, 'Tesseract（互換性重視・無料）'))

  # Google Vision は API キー設定済みのときだけ候補
  if get_google_api_key():
    engines.append((ENGINE_GOOGLE_VISION, 'Google Cloud Vision（API・最高精度）'))

  return engines


def has_ghostscript() -> bool:
  try:
    from ocrmypdf._exec import ghostscript
    ghostscript.version()
    return True
  except ImportError:
    import shutil
    return bool(shutil.which('gswin64c'))
  except Exception:
    return False


def _poll_ocr_progress(
  stop_event: threading.Event,
  initial_dirs: set,
  total_pages: int,
  callback: Callable[[int, int, str], None],
):
  """hOCR と sandwich の出力をページごとに数える。"""
  tmpdir = tempfile.gettempdir()
  pattern_dirs = os.path.join(tmpdir, 'ocrmypdf.io.*')
  last_reported = 0
  while not stop_event.is_set():
    current_dirs = set(glob.glob(pattern_dirs))
    new_dirs = current_dirs - initial_dirs
    max_done = 0
    for d in new_dirs:
      try:
        pages = {
          path.name.split('_ocr_')[0]
          for suffix in ('hocr', 'tess')
          for path in Path(d).glob(f'*_ocr_{suffix}.txt')
        }
        max_done = max(max_done, len(pages))
      except Exception:
        pass
    if max_done > last_reported:
      last_reported = max_done
      try:
        callback(max_done, total_pages, f'OCR: {max_done}/{total_pages} ページ完了')
      except Exception:
        pass
    if stop_event.wait(timeout=2.0):
      break


def run_ocr_from_images(
  images: list[Path],
  output_pdf: Path,
  engine: str = ENGINE_AUTO,
  language: str = 'auto',
  progress: Optional[Callable[[int, int, str], None]] = None,
  yomitoku_model: str = 'fast',
  spread: str = 'auto', direction=None, gutter_ratio=None,
  display_images: Optional[list[Path]] = None,
  stop_cb: Optional[Callable[[], bool]] = None,
) -> Path:
  """画像群からダイレクトに検索可能PDFを生成（エンジン自動選択）.

  Args:
    images: 入力PNG群
    output_pdf: 出力PDFパス
    engine: 'auto' / 'yomitoku' / 'tesseract' / 'google_vision'
    language: tesseract用言語コード or Vision用'jpn+eng'
    yomitoku_model: Yomitoku用。'fast'（速さ優先） / 'accurate'（精度優先）

  Returns:
    出力PDFパス
  """
  if engine == ENGINE_AUTO:
    engine = get_default_engine()
  if engine not in (ENGINE_GOOGLE_VISION, ENGINE_YOMITOKU, ENGINE_TESSERACT):
    raise ValueError(f'未対応のOCRエンジンです: {engine}')

  from src.layout_detect import resolve_layout
  layout = resolve_layout(images, spread, direction, gutter_ratio)
  spread, direction, gutter_ratio = layout.spread, layout.direction, layout.gutter_ratio
  options = dict(spread=spread, direction=direction, gutter_ratio=gutter_ratio)

  if display_images is not None and len(display_images) != len(images):
    raise ValueError('表示用画像とOCR画像の枚数が一致しません')
  options.update(display_images=display_images, stop_cb=stop_cb)

  def checked(path):
    import pymupdf
    with pymupdf.open(path) as doc:
      if not any(page.get_text().strip() for page in doc):
        raise RuntimeError('OCRで文字を1文字も認識できませんでした（全ページ0文字）')
    return path

  # 言語コード変換
  lang_map_google = {
    'jpn': ['ja'], 'eng': ['en'], 'jpn+eng': ['ja', 'en'],
    'jpn_vert': ['ja'], 'jpn_vert+eng': ['ja', 'en'],
  }

  if engine == ENGINE_GOOGLE_VISION:
    from src.ocr_google_vision import build_searchable_pdf_from_images as g_build
    from src.settings import get_google_api_key
    api_key = get_google_api_key()
    if not api_key:
      raise RuntimeError('Google Vision API キーが未設定です。設定画面で入力してください。')
    langs = lang_map_google.get(language)
    return checked(g_build(images, output_pdf, api_key, langs, progress, **options))

  if engine == ENGINE_YOMITOKU:
    from src.ocr_yomitoku import build_searchable_pdf_from_images as y_build
    return checked(y_build(images, output_pdf, None, progress, model=yomitoku_model, **options))

  # Tesseract: img2pdf → ocrmypdf
  from src.pdf_builder import build_pdf
  if language == 'auto':
    language = _auto_language(images, direction)
  with tempfile.TemporaryDirectory(prefix='ocr_pipe_') as tmp:
    raw_pdf = Path(tmp) / 'raw.pdf'
    build_pdf(images, raw_pdf)
    target = Path(tmp) / 'recognized.pdf' if display_images else output_pdf
    result = checked(run_ocr(raw_pdf, target, language=language, high_quality=True, deskew=display_images is None,
                             page_progress=progress, stop_cb=stop_cb))
    if not display_images:
      return result
    import pymupdf
    from src.kindle_capture import CaptureStopped
    with pymupdf.open(result) as doc:
      for page, disp in zip(doc, display_images, strict=True):
        if stop_cb and stop_cb():
          raise CaptureStopped('中断されました')
        refs = page.get_images()
        if len(refs) != 1:
          raise RuntimeError('OCR済みPDFの背景画像を特定できません')
        page.replace_image(refs[0][0], filename=str(disp))
      doc.save(output_pdf, garbage=4)
    return output_pdf


def tesseract_languages():
  result = subprocess.run(['tesseract', '--list-langs'], stdin=subprocess.DEVNULL, capture_output=True,
                          creationflags=subprocess.CREATE_NO_WINDOW, text=True, encoding='utf8', errors='replace', timeout=10, check=True)
  return set(result.stdout.split())


def _auto_language(images, direction=None):
  from src.layout_detect import detect_writing_direction, samples
  vertical = (direction or detect_writing_direction(images)) == 'vertical'
  preferred = 'jpn_vert' if vertical else 'jpn'
  try:
    available = tesseract_languages()
  except (OSError, subprocess.SubprocessError):
    return preferred + '+eng'
  japanese = next((lang for lang in (preferred, 'jpn', 'jpn_vert') if lang in available), None)
  if not japanese:
    return 'eng' if 'eng' in available else preferred + '+eng'
  if 'eng' not in available:
    return japanese
  combined = japanese + '+eng'
  if not vertical:
    letters = 0
    for path in samples(images)[:2]:
      try:
        result = subprocess.run(['tesseract', str(path), 'stdout', '-l', combined],
                                stdin=subprocess.DEVNULL, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, text=True, encoding='utf8',
                                errors='replace', timeout=12, check=True)
      except (OSError, subprocess.SubprocessError):
        break
      if re.search('[ぁ-ヿ㐀-鿿]', result.stdout):
        return combined
      letters += len(re.findall('[a-zA-Z]', result.stdout))
    if letters >= 50:
      return 'eng'
  return combined


def _pdf_language(path):
  import pymupdf
  from src.layout_detect import samples
  with tempfile.TemporaryDirectory() as tmp, pymupdf.open(path) as doc:
    images = []
    for number in samples(range(len(doc))):
      image = Path(tmp) / f'{number}.png'
      page = doc[int(number)]
      scale = min(2, 1800 / max(page.rect.width, page.rect.height))
      page.get_pixmap(matrix=pymupdf.Matrix(scale, scale)).save(image)
      images.append(image)
    return _auto_language(images)


def find_ocrmypdf() -> Optional[str]:
  """PATH と Python 環境から ocrmypdf を探す."""
  import shutil

  found = shutil.which('ocrmypdf')
  if found:
    return found

  candidates = [
    Path(sys.prefix) / 'Scripts' / 'ocrmypdf.exe',
    Path(sys.executable).parent / 'ocrmypdf.exe',
  ]
  for c in candidates:
    if c.exists():
      return str(c)

  return None


def _count_pdf_pages(pdf_path: Path) -> int:
  """進捗表示用のページ数を取得する。読み取れない場合は 0。"""
  import pymupdf as fitz
  try:
    with fitz.open(pdf_path) as doc:
      return doc.page_count
  except (OSError, RuntimeError, ValueError):
    return 0


def run_ocr(
  input_pdf: Path,
  output_pdf: Path,
  language: str = 'auto',
  skip_text: bool = True,
  optimize: int = 1,
  jobs: int = 4,
  high_quality: bool = True,
  progress: Optional[Callable[[str], None]] = None,
  page_progress: Optional[Callable[[int, int, str], None]] = None,
  stop_cb: Optional[Callable[[], bool]] = None,
  deskew: bool = True,
) -> Path:
  """OCRを実行して検索可能PDFを生成.

  Args:
    input_pdf: 入力PDF
    output_pdf: 出力PDF
    language: tesseract 言語コード（例: jpn, eng, jpn+eng, jpn_vert）
    skip_text: True なら既存テキストレイヤーがあるページをスキップ
    optimize: 最適化レベル 0-3
    jobs: 並列ワーカー数
    high_quality: True で傾き補正・ノイズ除去・高解像度OCRを有効化
    progress: ステータス文字列を受け取るコールバック

  Returns:
    出力PDFパス

  Raises:
    FileNotFoundError: ocrmypdf が見つからない
    subprocess.CalledProcessError: OCR失敗
  """
  bin_path = find_ocrmypdf()
  if not bin_path:
    raise FileNotFoundError(
      'ocrmypdf が見つかりません。pip install ocrmypdf を実行してください。'
    )

  input_pdf = Path(input_pdf)
  output_pdf = Path(output_pdf)
  output_pdf.parent.mkdir(parents=True, exist_ok=True)

  if language == 'auto':
    language = _pdf_language(input_pdf)

  cmd = [
    bin_path,
    '-l', language,
    '--optimize', str(optimize),
    '--jobs', str(jobs),
    '--output-type', 'pdf',
  ]
  if skip_text:
    cmd.append('--skip-text')

  if 'vert' in language:
    cmd += ['--pdf-renderer', 'sandwich', '--tesseract-pagesegmode', '5']
  if high_quality:
    import shutil
    if deskew and 'vert' not in language:
      cmd.append('--deskew')
    cmd += [
      '--oversample', '400',       # 解像度を400DPI相当にアップサンプリング
    ]
    # unpaper がインストールされていれば clean を有効化
    if shutil.which('unpaper'):
      cmd.append('--clean')
    # remove-background は十分な余白がないと失敗するので省略

  cmd += [str(input_pdf), str(output_pdf)]

  if progress:
    progress(f'OCR開始: {input_pdf.name}')

  # ページ数を事前取得（進捗ポーリング用）
  total_pages = _count_pdf_pages(input_pdf)

  # OCR開始前の ocrmypdf temp dir スナップショット
  tmp_root = tempfile.gettempdir()
  initial_dirs = set(glob.glob(os.path.join(tmp_root, 'ocrmypdf.io.*')))

  # 進捗ポーリングスレッド起動
  stop_event = threading.Event()
  poll_thread = None
  if page_progress and total_pages > 0:
    poll_thread = threading.Thread(
      target=_poll_ocr_progress,
      args=(stop_event, initial_dirs, total_pages, page_progress),
      daemon=True,
    )
    poll_thread.start()

  proc = subprocess.Popen(
    cmd,
    stdin=subprocess.DEVNULL,
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True, encoding='utf-8', errors='replace',
    creationflags=subprocess.CREATE_NO_WINDOW,
    bufsize=1,
  )

  stderr_lines: list[str] = []
  def drain():
    if proc.stdout:
      for line in proc.stdout:
        line = line.rstrip()
        if line:
          stderr_lines.append(line)
          if progress:
            progress(line[:200])

  reader = threading.Thread(target=drain, daemon=True)
  reader.start()
  try:
    while stop_cb:
      if stop_cb():
        from src.kindle_capture import CaptureStopped
        tree_stopped = False
        try:
          result = subprocess.run(
            ['taskkill', '/PID', str(proc.pid), '/T', '/F'],
            stdin=subprocess.DEVNULL, capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=5,
          )
          tree_stopped = result.returncode == 0
        except (OSError, subprocess.SubprocessError):
          pass
        if not tree_stopped:
          proc.terminate()
        try:
          proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
          proc.kill()
          proc.wait()
        raise CaptureStopped('中断されました')
      try:
        proc.wait(timeout=0.2)
        break
      except subprocess.TimeoutExpired:
        continue
    else:
      proc.wait()
  finally:
    stop_event.set()
    reader.join(timeout=3)
    if poll_thread:
      poll_thread.join(timeout=3)

  # OCR完了 → 進捗を満杯に
  if page_progress and total_pages > 0:
    page_progress(total_pages, total_pages, f'OCR: {total_pages}/{total_pages} ページ完了')

  if proc.returncode != 0:
    err = '\n'.join(stderr_lines[-30:])
    if progress:
      progress(f'OCR失敗: {err[-500:]}')
    raise subprocess.CalledProcessError(
      proc.returncode, cmd, output='\n'.join(stderr_lines), stderr=err
    )

  if progress:
    progress(f'OCR完了: {output_pdf.name}')
  return output_pdf
