"""常駐ワーカーが実行するキャプチャ・OCR処理。"""

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from src import settings as app_settings
from src.kindle_capture import CaptureStopped, capture_kindle
from src.layout_detect import analyze_book_layout
from src.md_export import export_pdf_to_markdown
from src.ocr import list_available_engines, run_ocr_from_images
from src.pdf_input import open_pdf, extract_pdf_pages
from src.upscale import UPSCALE_MODES, ensure_model, select_pages, upscale_images

INPUT_SOURCES = ('kindle', 'pdf')

MODES = {
  'ocr_and_md': ('📖 OCR＋Markdown', '検索可能なPDFとMarkdown', '書名_OCR.pdf と 書名.md'),
  'ocr_only': ('🔍 OCRのみ', '検索可能なPDF', '書名_OCR.pdf'),
  'md_only': ('📝 Markdown変換のみ', 'Markdown', '書名.md'),
}


class Pipeline:
  def __init__(self, services):
    self.services = services

  def preflight(self, book_name, output_dir, engine, input_source='kindle', input_pdf=None,
                mode='ocr_and_md'):
    from src import ocr
    if (not book_name or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', book_name)
        or book_name.endswith((' ', '.'))
        or re.fullmatch(r'CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]',
                        book_name.split('.')[0].rstrip(), re.I)):
      raise ValueError('書名に使用できない文字、末尾の空白・ドット、または予約名が含まれます。')
    if not output_dir.is_dir():
      raise ValueError(f'保存先フォルダが存在しません: {output_dir}')
    try:
      with tempfile.NamedTemporaryFile(dir=output_dir):
        pass
    except OSError as exc:
      raise ValueError(f'保存先に書き込めません: {output_dir}') from exc
    if input_source not in INPUT_SOURCES:
      raise ValueError('入力モードが不正です')
    if input_source == 'pdf':
      if not input_pdf or not Path(input_pdf).is_file():
        raise ValueError('読み込むPDFファイルを選択してください')
      source = Path(input_pdf)
      dest = output_dir / f'{book_name}_OCR.pdf'
      if mode != 'md_only' and (source.resolve() == dest.resolve() or
                                (dest.exists() and source.samefile(dest))):
        raise ValueError('入力PDFと出力PDFが同じです。書名または保存先を変更してください')
      with open_pdf(source) as doc:
        doc.load_page(0)
    if engine == ocr.ENGINE_AUTO:
      engine = ocr.get_default_engine()
    if engine == ocr.ENGINE_GOOGLE_VISION:
      if not app_settings.get_google_api_key().strip():
        raise ValueError('Google Vision API キーが未設定です。設定画面で入力してください。')
    elif engine == ocr.ENGINE_TESSERACT:
      if not ocr.find_ocrmypdf():
        raise ValueError('ocrmypdf が見つかりません。インストールしてください。')
      if not shutil.which('tesseract'):
        raise ValueError('Tesseract が見つかりません。インストールと PATH を確認してください。')
      if not ocr.has_ghostscript():
        raise ValueError('Ghostscript が見つかりません。インストールしてください。')
      try:
        missing = {'jpn', 'jpn_vert'} - ocr.tesseract_languages()
      except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f'Tesseract の言語データを確認できません: {exc}') from exc
      if missing:
        raise ValueError('Tesseract の日本語データを追加してください: ' + ', '.join(sorted(missing)))
    elif engine not in dict(self.services.list_available_engines()):
      raise ValueError(f'OCRエンジン {engine} が未導入または非対応です。')

  def run_pipeline(self, config, mode, book_name, output_dir, engine, spread, ocr_model,
                   progress_cb, stop_cb, input_source='kindle', input_pdf=None, upscale_mode='auto'):
    if upscale_mode not in UPSCALE_MODES:
      raise ValueError('高解像度化の設定が不正です')
    self.services._preflight(book_name, output_dir, engine, input_source, input_pdf, mode)
    steps = 2 if mode == 'ocr_only' else 3
    steps += int(upscale_mode == 'on' and mode != 'md_only')
    tmp_dir = Path(tempfile.mkdtemp(prefix='kindle_ocr_'))
    png_dir = tmp_dir / 'pngs'
    cleanup = True
    try:
      pdf = tmp_dir / 'ocr.pdf' if mode == 'md_only' else output_dir / f'{book_name}_OCR.pdf'
      md = output_dir / f'{book_name}.md'

      def check_stop():
        if stop_cb and stop_cb():
          raise CaptureStopped('中断されました')

      def capture_progress(c, t, msg):
        progress_cb(c, t, f'Step 1/{steps}: {msg}')

      def ocr_progress(c, t, msg):
        check_stop()
        progress_cb(c, t, f'Step {2 + int(enabled)}/{steps}: {msg}')

      if upscale_mode == 'on' and mode != 'md_only':
        ensure_model(capture_progress, stop_cb)
      if input_source == 'pdf':
        images = extract_pdf_pages(Path(input_pdf), png_dir, capture_progress, stop_cb)
      else:
        capture_progress(0, config.total_pages or 0, 'Kindleキャプチャ中…')
        images = self.services.capture_kindle(png_dir, config, progress=capture_progress, should_stop=stop_cb)
      check_stop()
      if not images:
        raise RuntimeError('キャプチャ画像が0枚（ページが進まなかった可能性）')
      size = getattr(config, 'monitor_size', None) if input_source == 'kindle' else None
      try:
        indices, reason = select_pages(images, upscale_mode, mode, size)
      except CaptureStopped:
        raise
      except Exception as exc:
        if upscale_mode != 'auto':
          raise
        indices, reason = [], f'⚠️ 超解像の判定に失敗したため元画像でOCRを続行します: {exc}'
      enabled = bool(indices)
      progress_cb(0, len(images), reason)
      display_images = None
      if enabled:
        steps += int(upscale_mode == 'auto')
        def upscale_progress(c, t, msg):
          progress_cb(c, t, f'Step 2/{steps}: {msg}')
        try:
          selected = [images[i] for i in indices]
          results = upscale_images(selected, tmp_dir / 'upscaled', upscale_progress, stop_cb)
          display_images = list(images)
          for i, result in zip(indices, results, strict=True):
            display_images[i] = result
        except CaptureStopped:
          raise
        except Exception as exc:
          if upscale_mode != 'auto':
            raise
          display_images = None
          progress_cb(0, len(images), f'⚠️ 超解像に失敗したため元画像でOCRを続行します: {exc}')
        check_stop()
      ocr_progress(0, len(images), 'OCR実行中…')
      layout = self.services.analyze_book_layout(images, spread)
      check_stop()
      options = dict(spread=layout.spread, direction=layout.direction, gutter_ratio=layout.gutter_ratio)
      self.services.run_ocr_from_images(images, pdf, engine=engine, language='auto', **options,
                                        display_images=display_images, progress=ocr_progress,
                                        yomitoku_model=ocr_model, stop_cb=stop_cb)
      check_stop()
      if mode == 'ocr_only':
        return pdf, None
      progress_cb(len(images), len(images), f'Step {steps}/{steps}: Markdownファイル生成中…')
      check_stop()
      self.services.export_pdf_to_markdown(pdf, md, book_title=book_name, **options)
      return (None if mode == 'md_only' else pdf), md
    except Exception as exc:
      if input_source == 'kindle' and any(png_dir.glob('*.png')):
        shutil.rmtree(tmp_dir / 'upscaled', ignore_errors=True)
        cleanup = False
        error = CaptureStopped if isinstance(exc, CaptureStopped) else RuntimeError
        raise error(f'{exc}\n撮影済み画像は残しています: {png_dir}') from exc
      raise
    finally:
      if cleanup:
        shutil.rmtree(tmp_dir, ignore_errors=True)


_pipeline = Pipeline(sys.modules[__name__])
preflight = _preflight = _pipeline.preflight
run_pipeline = _pipeline.run_pipeline
