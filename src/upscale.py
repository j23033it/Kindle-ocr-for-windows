"""Real-ESRGAN x2plus による PDF 背景専用の超解像。"""
from functools import lru_cache
import os
from pathlib import Path
import hashlib
import tempfile
from urllib.request import urlopen

import numpy as np
from PIL import Image
from src.kindle_capture import CaptureStopped

UPSCALE_MODES = ('auto', 'on', 'off')
MODEL_SHA256 = '49fafd45f8fd7aa8d31ab2a22d14d91b536c34494a5cfe31eb5d89c2fa266abb'
MODEL_URL = 'https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth'


def is_torch_available():
  try:
    import torch
    return True
  except Exception:
    return False


def get_upscale_device() -> tuple[str, str]:
  if not is_torch_available():
    return 'cpu', 'CPU（PyTorch未導入）'
  import torch
  if torch.cuda.is_available():
    return 'cuda', 'CUDA'
  return 'cpu', 'CPU'


def select_pages(images, upscale_mode, output_mode, monitor_size=None):
  if output_mode == 'md_only' or upscale_mode == 'off':
    return [], '高解像度化をスキップします'
  if upscale_mode not in UPSCALE_MODES:
    raise ValueError('高解像度化の設定が不正です')
  if not is_torch_available():
    if upscale_mode == 'on':
      raise RuntimeError('高解像度化にはPyTorchのインストールが必要です')
    return [], 'PyTorch未導入のため自動高解像度化をスキップします'
  device, label = get_upscale_device()
  indices = list(range(len(images)))
  if upscale_mode == 'auto':
    if device == 'cpu':
      return [], 'GPU未検出のため自動高解像度化をスキップします'
    if monitor_size:
      if max(monitor_size) >= 3200 and min(monitor_size) >= 1800:
        return [], '4K画面のため自動高解像度化をスキップします'
    else:
      indices = []
      for i, path in enumerate(images):
        try:
          with Image.open(path) as image:
            if max(image.size) < 2600 and min(image.size) < 1600:
              indices.append(i)
        except (TypeError, OSError):
          continue
  if not indices:
    return [], '対象ページがないため自動高解像度化をスキップします'
  return indices, f'高解像度化: {len(indices)}/{len(images)}ページに2倍AI超解像を実行します（{label}）'


def should_upscale(images, upscale_mode, output_mode, monitor_size=None):
  pages, reason = select_pages(images, upscale_mode, output_mode, monitor_size)
  return bool(pages), reason


def _build_rrdbnet():
  import torch
  from torch import nn
  from torch.nn import functional as F

  class ResidualDenseBlock(nn.Module):
    def __init__(self, features, growth):
      super().__init__()
      for i in range(5):
        setattr(self, f'conv{i+1}', nn.Conv2d(features + i * growth, growth if i < 4 else features, 3, 1, 1))

    def forward(self, x):
      values = [x]
      for conv in (self.conv1, self.conv2, self.conv3, self.conv4):
        values.append(F.leaky_relu(conv(torch.cat(values, 1)), 0.2))
      return x + 0.2 * self.conv5(torch.cat(values, 1))


  class RRDB(nn.Module):
    def __init__(self, features, growth):
      super().__init__()
      self.rdb1 = ResidualDenseBlock(features, growth)
      self.rdb2 = ResidualDenseBlock(features, growth)
      self.rdb3 = ResidualDenseBlock(features, growth)

    def forward(self, x):
      return x + 0.2 * self.rdb3(self.rdb2(self.rdb1(x)))


  class RRDBNet(nn.Module):
    def __init__(self, num_in_ch=3, num_out_ch=3, scale=2, num_feat=64, num_block=23, num_grow_ch=32):
      super().__init__()
      if scale != 2:
        raise ValueError('x2plus は2倍専用です')
      self.conv_first = nn.Conv2d(num_in_ch * 4, num_feat, 3, 1, 1)
      self.body = nn.Sequential(*(RRDB(num_feat, num_grow_ch) for _ in range(num_block)))
      self.conv_body = nn.Conv2d(num_feat, num_feat, 3, 1, 1)
      self.conv_up1 = nn.Conv2d(num_feat, num_feat, 3, 1, 1)
      self.conv_up2 = nn.Conv2d(num_feat, num_feat, 3, 1, 1)
      self.conv_hr = nn.Conv2d(num_feat, num_feat, 3, 1, 1)
      self.conv_last = nn.Conv2d(num_feat, num_out_ch, 3, 1, 1)

    def forward(self, x):
      x = self.conv_first(F.pixel_unshuffle(x, 2))
      x = x + self.conv_body(self.body(x))
      for conv in (self.conv_up1, self.conv_up2):
        x = F.leaky_relu(conv(F.interpolate(x, scale_factor=2, mode='nearest')), 0.2)
      return self.conv_last(F.leaky_relu(self.conv_hr(x), 0.2))


  return RRDBNet()


def _check(stop_cb):
  if stop_cb and stop_cb():
    raise CaptureStopped('中断されました')


def _valid(path):
  with path.open('rb') as stream:
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
      digest.update(chunk)
    return digest.hexdigest() == MODEL_SHA256


def _model_path():
  return Path(os.getenv('KINDLE_OCR_UPSCALE_MODEL_PATH') or
              Path.home() / '.kindle-ocr/models/RealESRGAN_x2plus.pth').expanduser()


def _weights(progress, stop_cb):
  path = _model_path()
  if path.is_file():
    if os.getenv('KINDLE_OCR_UPSCALE_MODEL_PATH') or _valid(path):
      return path
    path.unlink()
  path.parent.mkdir(parents=True, exist_ok=True)
  tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
  part = Path(tmp.name)
  try:
    with tmp, urlopen(MODEL_URL, timeout=30) as response:
      total = int(response.headers.get('Content-Length', 0))
      while True:
        _check(stop_cb)
        chunk = response.read(1024 * 1024)
        if not chunk:
          break
        tmp.write(chunk)
        if progress:
          progress(tmp.tell(), total, f'超解像モデルをダウンロード中: {tmp.tell() / 2**20:.1f} MB')
      if not tmp.tell() or (total and tmp.tell() != total):
        raise RuntimeError('超解像モデルのダウンロードが不完全です')
    if not os.getenv('KINDLE_OCR_UPSCALE_MODEL_PATH') and not _valid(part):
      raise RuntimeError('超解像モデルのSHA-256が一致しません')
    part.replace(path)
  finally:
    part.unlink(missing_ok=True)
  return path


@lru_cache(maxsize=1)
def _model(device, path):
  import torch
  weights = torch.load(path, map_location='cpu', weights_only=True)
  net = _build_rrdbnet()
  net.load_state_dict(weights.get('params_ema', weights.get('params', weights)), strict=True)
  return net.eval()


def ensure_model(progress=None, stop_cb=None):
  if not is_torch_available():
    raise RuntimeError('高解像度化にはPyTorchのインストールが必要です')
  device, _ = get_upscale_device()
  return _model(device, _weights(progress, stop_cb)).to(device)


def _predict(net, tensor, device):
  import torch
  if device == 'cuda' and not getattr(net, '_force_fp32', False):
    with torch.amp.autocast('cuda', dtype=torch.float16):
      out = net(tensor)[0]
    if torch.isfinite(out).all():
      return out
    del out
    net._force_fp32 = True
  out = net(tensor)[0]
  return out if torch.isfinite(out).all() else None


def _infer(image, net, device, stop_cb, tile_size=512, tile_pad=16):
  import torch
  with torch.inference_mode():
    while True:
      try:
        return _tiles(image, net, device, stop_cb, tile_size, tile_pad)
      except RuntimeError as exc:
        if device != 'cuda' or tile_size <= 128 or not (
            isinstance(exc, torch.cuda.OutOfMemoryError) or 'out of memory' in str(exc).lower()):
          raise
      torch.cuda.empty_cache()
      tile_size = max(128, tile_size // 2)


def _tiles(image, net, device, stop_cb, tile_size, tile_pad):
  import torch
  w, h = image.size
  rgb = np.asarray(image.convert('RGB'))
  rgb = np.pad(rgb, ((0, h % 2), (0, w % 2), (0, 0)), mode='reflect')
  result = Image.new('RGB', (2*w, 2*h))
  for y in range(0, h, tile_size):
    for x in range(0, w, tile_size):
      _check(stop_cb)
      left, top = max(0, x - tile_pad), max(0, y - tile_pad)
      right, bottom = min(w, x + tile_size), min(h, y + tile_size)
      patch = rgb[top:bottom+tile_pad, left:right+tile_pad]
      tensor = torch.from_numpy(patch).permute(2, 0, 1)[None].to(device, torch.float32) / 255
      out = _predict(net, tensor, device)
      if out is None:
        result.close()
        return None
      core = out[:, 2*(y-top):2*(bottom-top), 2*(x-left):2*(right-left)]
      pixels = core.float().clamp(0, 1).mul(255).round().byte().permute(1, 2, 0).cpu().numpy()
      result.paste(Image.fromarray(pixels), (2*x, 2*y))
      del out, core
  return result


def upscale_images(images: list[Path], output_dir: Path, progress=None, stop_cb=None) -> list[Path]:
  _check(stop_cb)
  device, _ = get_upscale_device()
  net = ensure_model(progress, stop_cb)
  output_dir.mkdir(parents=True, exist_ok=True)
  paths = []
  for i, path in enumerate(images):
    _check(stop_cb)
    dest = output_dir / f'{i:04d}.jpg'
    with Image.open(path) as image:
      result = _infer(image, net, device, stop_cb)
      if result is None:
        dest = path
        if progress:
          progress(i + 1, len(images), f'⚠️ {path.name} の推論結果が不正なため元画像を使用します')
      else:
        with result:
          try:
            result.save(dest, format='JPEG', quality=92, subsampling=0, optimize=True)
          except OSError:
            result.save(dest, format='JPEG', quality=92, subsampling=0, optimize=False)
    paths.append(dest)
    if progress:
      progress(i + 1, len(images), f'高解像度化中: {i + 1}/{len(images)} ページ')
  return paths
