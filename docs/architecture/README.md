# 構成図の更新

処理の流れ、OCR エンジン、外部サービス、保存先、配布方法など、図に載る内容を変更したら、同じ作業で図も更新する。図に影響しない変更では再生成しない。

1. [build.py](build.py) の `diagram()` を編集する。配色や文字サイズは [style.css](style.css) で調整する。
2. Edge と Noto Sans JP が使える Windows で、リポジトリ直下から `uv run docs/architecture/build.py` を実行する。
3. [ライト版](../architecture.png)と[ダーク版](../architecture-dark.png)を開き、文字の重なり、矢印の接続、ロゴの視認性を目で確認してからコミットする。

## 配置

- 左上が原点で右が +x、下が +y。1272 × 1030 の座標を使い、PNG は各辺を 2 倍にして出力する。
- `group` は左・上・右・下の順。`node` は中心 x と上端 y を指定し、幅 150、タイルは 60 四方。行と列は冒頭の R・C 定数で揃える。
- `path` の横線は y + 30 を通し、タイル中心から左右に 36〜38 離して接続する。縦線はタイル下の文字を避け、上のノードの y + 108 から下のノードの y − 5 まで引く。折れ線もノードの文字の上を通さない。線の説明は `text`、下段の保存先は `item` で配置する。

## アイコン

`icons/` に SVG または PNG を置き、拡張子を除いた名前を指定する。`group` で `dark=True` を使う場合は末尾に `_dark` を付けた別画像も用意する。[出典一覧](icons/SOURCES.md)に取得元を追記する。

生成処理とスタイルは [stack-diagram](https://github.com/caru-ini/stack-diagram)（[MIT](LICENSE-stack-diagram.txt)）を改変。
