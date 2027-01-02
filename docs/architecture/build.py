# /// script
# requires-python = ">=3.10"
# dependencies = ["playwright==1.57.0"]
# ///

from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import Error, sync_playwright

ROOT = Path(__file__).resolve().parent
W, H = 1272, 1030
R1, R2, R3, R4 = 140, 448, 586, 736
C0, C1, C2, C3, C4, C5, X = 80, 248, 415, 605, 795, 965, 1168


def node(cx, top, icon, name, role, tile=''):
  return (f'<div class="node" style="left:{cx-75}px;top:{top}px"><div class="tile {tile}"><img src="{icon_uri(icon)}" alt=""></div>'
          f'<div class="name"><span>{name}</span></div><div class="role"><span>{role}</span></div></div>')


def group(cls, left, top, right, bottom, label, icon=None, sub='', dark=False):
  img = ''
  if icon and dark:
    img = f'<img class="lt" src="{icon_uri(icon)}" alt=""><img class="dk" src="{icon_uri(icon + "_dark")}" alt="">'
  elif icon:
    img = f'<img src="{icon_uri(icon)}" alt="">'
  sub = f'<small>{sub}</small>' if sub else ''
  return f'<div class="group {cls}" style="left:{left}px;top:{top}px;width:{right-left}px;height:{bottom-top}px"><div class="g-label">{img}{label}{sub}</div></div>'


def item(x, icon, name, role):
  return (f'<div class="item" style="left:{x}px;top:917px"><div class="tile"><img src="{icon_uri(icon)}" alt=""></div>'
          f'<div><div class="name">{name}</div><div class="role">{role}</div></div></div>')


def path(cls, d, m='marker-end="url(#ar)"'):
  return f'<path class="{cls}" d="{d}" {m}/>'


def text(x, y, s, cls='', anchor='middle'):
  return f'<text class="el {cls}" x="{x}" y="{y}" text-anchor="{anchor}">{s}</text>'


def diagram():
  m1, m2, m3, m4 = (r + 30 for r in (R1, R2, R3, R4))
  groups = [
    group('pc', 160, 30, 1050, 1004, 'Windows PC', 'windows'),
    group('ga', 330, 80, 880, 268, 'デスクトップアプリ', sub='画面と全体の管理'),
    group('gb', 330, 330, 880, 858, 'Python ワーカー', 'python', '撮影から変換まで'),
    group('pick', 523, 392, 687, 704, 'OCR（1つ選ぶ）'),
    group('ext', 1084, 80, 1252, 400, 'GitHub', 'github', dark=True),
    group('store', 182, 878, 1028, 982, 'PC内に保存'),
  ]
  edges = [
    path('n', f'M{C0+36} {m1} H{C2-36}'), text(240, m1-9, '操作'),
    path('n', f'M{C2+38} {m1} H{C4-38}', 'marker-start="url(#ar)" marker-end="url(#ar)"'), text((C2+C4)/2, m1-9, 'invoke ／ event'),
    path('n', f'M{C4} 248 V325', 'marker-start="url(#ar)" marker-end="url(#ar)"'), text(C4+12, 302, 'JSON Lines', anchor='start'),
    path('n dash', f'M{X-36} {m1} H{C4+37}'), text(C5, m1-9, 'アプリの更新'),
    path('n dash', f'M{X} 274 V251'), text(X+12, 267, '公開', anchor='start'),
    path('n dash', f'M{X-36} {m4} H885'), text(C5, m4-9, '初回にモデルを取得'),
    path('n', f'M655 388 V362 H1066 V{m3} H{X-37}', 'marker-start="url(#ar)" marker-end="url(#ar)"'), text(C5, 353, 'Google を選んだときだけ'),
    # 変換の流れ
    path('e main', f'M{C1+36} {m2} H{C2-38}'),
    path('e main', f'M{C2+36} {m2} H518'),
    path('e main', f'M691 {R2+22} H{C4-38}'), text(726, R2+13, '文字と位置', 'a'),
    path('e main', f'M{C4+36} {m2} H{C5-38}'),
    path('e', f'M{C1+36} {m3} H{C2-36}'),
    path('e', f'M{C2+36} {m3} H490', ''),
    path('e', f'M490 {m2} V{m4} H{C3-36}'), text(480, 736, 'ページ画像', 'a', 'end'),
    path('e', f'M{C3+36} {m4} H708 V{R2+38} H{C4-36}'), text(720, 742, 'PDFに表示する画像', 'a', 'start'),
    path('e', f'M{C4} {R2+108} V{R3-5}'),
    path('e', f'M{C4+36} {m3} H{C5-36}'),
    f'<circle class="dot" cx="490" cy="{m2}" r="4"/><circle class="dot" cx="490" cy="{m3}" r="4"/>',
  ]
  nodes = [
    node(C0, R1, 'user', 'ユーザー', '変換を実行'),
    node(C2, R1, 'react', 'React', '設定・進捗の表示'),
    node(C4, R1, 'tauri', 'Tauri v2', 'Rust・処理と環境の管理'),
    node(X, R1, 'github', 'Releases', '署名付きインストーラー'),
    node(X, 278, 'actions', 'Actions', 'v* タグで自動ビルド'),
    node(C1, R2, 'kindle', 'Kindle アプリ', '表示中の本', 'full'),
    node(C1, R3, 'filein', '既存の PDF', 'スキャンした本など'),
    node(C2, R2, 'camera', '自動撮影', 'めくりながら画面を保存'),
    node(C2, R3, 'pymupdf', 'PDF 読み込み', 'PyMuPDF で画像化'),
    node(C3, R2, 'yomitoku', 'Yomitoku', '推奨・日本語特化', 'full'),
    node(C3, R3, 'ocrmypdf', 'Tesseract', 'OCRmyPDF を経由', 'wide'),
    node(C3, R4, 'pytorch', 'AI 超解像', 'Real-ESRGAN・任意'),
    node(C4, R2, 'layers', 'PDF 生成', '画像に透明な文字を重ねる'),
    node(C4, R3, 'markdown', 'Markdown 変換', '読む順に並べ直す'),
    node(C5, R2, 'pdfout', '検索可能な PDF', '書名_OCR.pdf'),
    node(C5, R3, 'pdf', 'Markdown', '書名.md'),
    node(X, R3, 'vision', 'Google Cloud Vision', 'ページ画像を送信して認識'),
    node(X, R4, 'hf', 'Hugging Face', 'Yomitoku のモデル'),
    item(204, 'settings', '設定', '.kindle-ocr\\config.json'),
    item(490, 'pytorch', '超解像モデル', '.kindle-ocr\\models'),
    item(776, 'uv', 'Python 環境', 'uv または pip で自動構築'),
  ]
  marker = '<defs><marker id="ar" viewBox="0 0 10 10" refX="8" refY="5" markerUnits="userSpaceOnUse" markerWidth="11" markerHeight="11" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" fill="context-stroke"/></marker></defs>'
  css = (ROOT / 'style.css').read_text(encoding='utf-8')
  font = b64encode((ROOT / 'fonts/Geist.woff2').read_bytes()).decode()
  return f'''<!DOCTYPE html>
<html lang="ja">
<style>{css.replace('%%FONT_DISPLAY%%', font)}</style>
<div class="canvas" style="width:{W}px;height:{H}px">
  {''.join(groups)}
  <svg class="edges" viewBox="0 0 {W} {H}">{marker}{''.join(edges)}</svg>
  {''.join(nodes)}
</div>
</html>'''


def icon_uri(name):
  for suffix, mime in [('svg', 'svg+xml'), ('png', 'png')]:
    file = ROOT / 'icons' / f'{name}.{suffix}'
    if file.is_file():
      return f'data:image/{mime};base64,{b64encode(file.read_bytes()).decode()}'
  raise SystemExit(f'アイコンがありません: icons/{name}.svg または .png')


def render(html):
  with sync_playwright() as pw:
    browser = pw.chromium.launch(channel='msedge', args=['--disable-gpu'])
    page = browser.new_page(viewport={'width': W, 'height': H}, device_scale_factor=2)
    page.set_content(html)
    if not page.evaluate('''async () => {
      try {
        await new FontFace('Probe', 'local("Noto Sans JP")').load()
        return true
      } catch { return false }
    }'''):
      raise SystemExit('Noto Sans JP を Windows にインストールしてください。')
    page.evaluate('''async () => {
      await document.fonts.load('16px Geist')
      await document.fonts.ready
      await Promise.all(Array.from(document.images, img => img.decode()))
    }''')
    images = {}
    for theme in ('light', 'dark'):
      page.evaluate('theme => document.documentElement.dataset.theme = theme', theme)
      name = 'architecture-dark.png' if theme == 'dark' else 'architecture.png'
      images[name] = page.screenshot()
    browser.close()
    return images


def main():
  images = render(diagram())
  # 両テーマの描画と書き込みが済んでから、同一ボリューム上で置換する。
  with TemporaryDirectory(dir=ROOT) as tmp:
    for name, data in images.items():
      (Path(tmp) / name).write_bytes(data)
    for name in images:
      (Path(tmp) / name).replace(ROOT.parent / name)


if __name__ == '__main__':
  try:
    main()
  except (Error, OSError) as exc:
    raise SystemExit(f'構成図を生成できません。Edge と素材を確認してください。{exc}')
