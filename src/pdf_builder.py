"""img2pdfで複数の画像を1つのPDFにまとめる。"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

import img2pdf


def build_pdf(images: Iterable[Path], output_pdf: Path) -> Path:
  """PNG・JPEG画像を入力順に結合し、保存先のパスを返す。"""
  destination = Path(output_pdf)
  destination.parent.mkdir(parents=True, exist_ok=True)

  image_paths = [str(image) for image in images]
  if not image_paths:
    raise ValueError('画像が0枚です')

  destination.write_bytes(img2pdf.convert(image_paths))
  return destination
