# Kindle OCR

Kindle アプリで表示中の本を自動で撮影し、検索可能な PDF や Markdown に変換する Windows 向けデスクトップアプリです。手元にある既存の PDF も変換できます。

画面は Tauri v2（Rust）と React、撮影と OCR は Python で動いています。

## 主な機能

- **2つの入力**
  - **Kindle を新規キャプチャ**: ページを自動でめくりながら撮影し、最終ページで自動停止
  - **既存の PDF を読み込み**: スキャン PDF などを OCR（パスワード付き PDF は非対応）
- **3つの出力**

  | 出力モード | 保存されるファイル |
  |---|---|
  | OCR＋Markdown | `書名_OCR.pdf` と `書名.md` |
  | OCRのみ | `書名_OCR.pdf` |
  | Markdown変換のみ | `書名.md` |

- **自動判定**: 言語、縦書き／横書き、単ページ／見開き、ページめくりの向き、最終ページ。ページ表示とめくりの向きは手動でも指定できます。
- **AI 超解像**: PDF に表示するページ画像を2倍に高解像度化
- **複数画面への対応**: 撮影する画面と範囲を選択でき、画面ごとに表示倍率が違っていても使えます。画面を指定すると、Kindle をその画面へ移動して撮影し、終了後に元の位置へ戻します。
- **アプリ内での管理**: Python 環境の構築と修復、CUDA 版／CPU 版の切り替え、アプリの更新

### OCR エンジン

| エンジン | 実行場所 | 必要なもの |
|---|---|---|
| Yomitoku（推奨） | PC 内 | なし（環境の自動セットアップに含まれます）。NVIDIA GPU があれば CUDA で高速化できます |
| Tesseract | PC 内 | [UB-Mannheim 版](https://github.com/UB-Mannheim/tesseract/wiki) と日本語データ `jpn`・`jpn_vert`、PATH の設定、[Ghostscript](https://ghostscript.com/releases/gsdnld.html) のインストール |
| Google Cloud Vision | Google のサーバー | API キー。ページ画像が Google に送信され、利用量に応じて課金される場合があります |

Yomitoku のモデルは「速度優先」と「精度優先」から選べます。モデルは初回の OCR 時に自動でダウンロードされます。

### AI 超解像の動作

超解像した画像は PDF の表示だけに使い、OCR は元の画像で行います。そのため「Markdown変換のみ」では適用されません。

| 設定 | 動作 |
|---|---|
| 自動（おすすめ） | GPU がある場合だけ、解像度が足りないページに適用します。Kindle の撮影では4K相当の画面なら省略し、既存 PDF ではページごとに判定します。失敗したときは元の画像で続行します |
| 常にオン（2倍） | 全ページに適用します。GPU がなくても動きますが、時間がかかります。失敗すると処理全体が止まります |
| オフ | 適用しません |

## インストールと初回セットアップ

1. [最新のリリース](https://github.com/j23033it/Kindle-ocr-for-windows/releases/latest) から、名前が `x64-setup.exe` で終わるファイルをダウンロードしてインストールします。
2. [uv](https://docs.astral.sh/uv/) または Python 3.10〜3.13 を用意します。後から入れた場合はアプリを再起動してください。
3. アプリを起動し、**「ワンクリックで環境を自動セットアップ」** をクリックします。NVIDIA GPU を使う場合は、先に **「CUDA を有効化」** にチェックを入れます。

構築済みの仮想環境を使う場合は、**「既存の python.exe を選択…」** から指定できます。CUDA 版と CPU 版は、後から **「設定・環境」→「Python環境・GPU設定」** で切り替えられます。

> [!NOTE]
> SmartScreen の警告が出た場合は、ダウンロード元が上記のリリースページであることを確認し、「詳細情報」→「実行」を選択してください。

## 使い方

### Kindle の本を変換する

1. Kindle アプリで本を開き、変換を始めるページを表示します。
2. **「Kindle を新規キャプチャ」** と出力モードを選びます。
3. STEP 1 の確認事項4つにチェックを入れます。
4. STEP 2 で OCR エンジン、撮影する画面と範囲、書名、保存先などを指定します。
5. **「実行する」** をクリックします。カウントダウン後に撮影が始まるので、終わるまで PC を操作しないでください。

撮影後に OCR などで失敗した場合や途中で停止した場合、撮影済みの画像は一時フォルダーに残ります。場所は実行ログに表示されます。

### 既存の PDF を変換する

1. **「既存の PDF を読み込み」** と出力モードを選びます。
2. STEP 1 で PDF を選びます。書名はファイル名から自動で入ります。
3. STEP 2 で OCR エンジン、書名、保存先などを確認し、**「実行する」** をクリックします。

入力した PDF への上書きはできません。出力先と重なる場合は、書名に `_高画質` が付きます。

### 停止する

- **「停止」** ボタンをクリックします。処理中のページなどが終わってから止まります。
- Kindle の撮影中は、マウスカーソルを画面の左上端へ動かしても緊急停止できます。

### 更新する

起動時に新しいバージョンを自動で確認します。見つかったら **「今すぐアップデートして再起動」** をクリックしてください。手動では **「更新を確認」** から確認できます。撮影、OCR、環境セットアップの実行中は更新できません。

## 困ったとき

- **ページがめくれない**: 「ページめくりの向き」を「← 左へ進む」または「→ 右へ進む」に変えてください。ウイルス対策ソフトがキー送信（`pyautogui`）を遮断している場合は、除外設定が必要です。
- **途中で止まる、同じページが続く、「画面が安定しません」と出る**: 「ページめくり間隔」を 1.5〜2 秒に延ばしてください。
- **文字の認識が悪い**: 「範囲を選ぶ…」で本文だけを囲むか、Yomitoku モデルを「精度優先」に変えてください。
- **読む順がおかしい**: 「ページ表示」で単ページ、または見開きの順序を指定してください。
- **Tesseract が使えない**: Ghostscript がインストールされていることと、`tesseract --list-langs` に `jpn` と `jpn_vert` が両方表示されるか確認してください。
- **CUDA が有効にならない**: NVIDIA ドライバーを更新し、「Python環境・GPU設定」から CUDA を有効化し直してください。

## データの保存場所

| 場所 | 内容 |
|---|---|
| `%USERPROFILE%\.kindle-ocr\config.json` | アプリの設定。Google Cloud Vision の API キーも平文で保存されます |
| `%USERPROFILE%\.kindle-ocr\models\` | 超解像モデル（Real-ESRGAN x2plus） |
| `%LOCALAPPDATA%\KindleOCR\venv\` | 自動セットアップで作成した Python 環境 |

環境変数 `GOOGLE_VISION_API_KEY` を設定すると、保存済みの API キーより優先されます。`KINDLE_OCR_UPSCALE_MODEL_PATH` では超解像モデルの場所を変更できます。

## 開発

### 必要なツール

- Node.js 22 以上
- Rust ツールチェーン（MSVC）と Visual Studio C++ ビルドツール
- Python 3.12 と `uv`
- WebView2 ランタイム（Windows 11 は標準搭載）

### 起動・テスト・ビルド

```powershell
# 初回のみ: Python 環境（venv）と npm パッケージを用意
uv venv --python 3.12 --allow-existing venv
uv pip sync --python venv\Scripts\python.exe --require-hashes requirements-windows-lock.txt
npm ci

# 開発モードで起動（リポジトリ直下の venv を使用）
npm run tauri:dev

# Python テスト
venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"

# ローカルビルド（署名鍵は不要）
npm run tauri:build
```

- 開発環境で CUDA を使う場合は、開発モードで起動後、**「設定・環境」→「Python環境・GPU設定」** の **「NVIDIA GPU (CUDA) を有効化」** ボタンをクリックします。使用中の Python 環境に CUDA 版が入ります。
- `%USERPROFILE%\.kindle-ocr\config.json` に `python_path` があると、`venv` よりそちらが優先されます。
- ビルドの成果物は `src-tauri/target/release/kindle-ocr.exe` と `src-tauri/target/release/bundle/nsis/` に出力されます。

### 構成

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/architecture-dark.png">
  <img src="docs/architecture.png" alt="Kindle OCR の構成図。React と Tauri のデスクトップアプリが Python ワーカーを動かし、Kindle の画面や既存の PDF を OCR して、検索可能な PDF と Markdown に変換する">
</picture>

図の更新方法は[構成図の更新手順](docs/architecture/README.md)を参照してください。

```text
ui/src/              React + TypeScript の画面
src-tauri/           Tauri（Rust）。Python 環境の構築、ワーカー管理、オーバーレイ、更新
src/                 Python。撮影、PDF 読み込み、レイアウト判定、超解像、OCR、Markdown 出力
tests/               Python のテスト
scripts/release.ps1  バージョン更新、タグ作成、プッシュ
.github/workflows/   release-tauri.yml が署名付きリリースを公開
```

Tauri は `python -m src.worker` を常駐させ、標準入出力の JSON Lines でやり取りします。処理全体の流れは `src/pipeline.py`、コマンドとイベントは `src/worker.py` にあります。

### リリース

変更を `main` にコミットしてから、現在より大きいバージョン番号を指定して実行します。

```powershell
.\scripts\release.ps1 <バージョン番号> -Push
```

スクリプトが各設定ファイルのバージョンを揃え、コミットとタグを作成してプッシュします。`-Push` を省くと、プッシュせずローカルのタグ作成で止まります。

`v*` タグがプッシュされると、GitHub Actions が署名付きインストーラーと `latest.json` を作り、[Releases](https://github.com/j23033it/Kindle-ocr-for-windows/releases) に公開します。署名には Actions Secret の `TAURI_SIGNING_PRIVATE_KEY` を使います。秘密鍵はリポジトリに含めないでください。

ローカルで署名付きビルドを試す場合:

```powershell
$env:TAURI_SIGNING_PRIVATE_KEY = "$env:USERPROFILE\.tauri\kindle-ocr.key"
npm run tauri:release
```

## 法的な注意

- 私的複製（自分で読むため）の範囲でのみ利用してください。
- 生成したファイルを第三者へ配布、共有、転載、販売しないでください。
- 自己責任で利用してください。
