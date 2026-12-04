# 開発者向け情報

> 対象：GH Design Explorer v1.20.1

使う人向けの説明は [使い方ガイド](guide.md) にあります。このページは、プログラムを直したり配ったりする人向けです。

## 文書を更新するときの決まり

- 機能や画面の表記を変えたら、**同じコミットで `docs/` も直します**。ボタン名・項目名は画面の表記と完全に一致させます。
- 各文書の冒頭の「対象：v…」は、`VERSION` を上げたときに合わせて直します。
- 画面写真（`docs/images/`）に個人情報（名前・OneDrive のパス・実際のコメント）を写さないでください。
  Web 画面はサンプルのプロジェクト（架空の名前の評価・コメント）で撮っています。

## 構成

```
GH_Design_Explorer/
  VERSION                  版の番号（インストーラー・パネル・Web に反映）
  config.example.json      設定のひな形（初回起動時に config.json を作る。config.json は git に入れない）
  common/                  設定の読込・保存（バックアップつき）、ログ、プロジェクトフォルダ、Bridge HTTP クライアント、公開、レビュー
  gh_engine/               [1] Grasshopper Generation Engine
    gh_params.py             Rhino 内: スライダーの読書き、同期再計算、プレビュー範囲、接続先の取得
    generate.py              値の計画 → 適用 → 撮影 → 保存（CLI / パネルの両方から利用）
  rhino_bridge/            [2] Rhino Capture & Bridge（Rhino 8 内の Python 3）
    open_explorer.py         パネルを開く（GHDE と同じ）
    runner.py / notify.py    生成の実行制御（パネル・コマンド共通）/ 完了通知
    boot.py                  コマンド用の起動処理（モジュールの再読み込み）
    explorer_panel.py        設定・実行パネル（Eto）
    capture.py               ViewCapture による撮影 / ビューポート切替（自動フィット・固定カメラ、平行・透視）
    meshing.py               GH プレビューのメッシュ化と .glb 書き出し（3D ビューア用）
    server.py                127.0.0.1:8710 の HTTP API、UI スレッドへの委譲
    start_bridge.py / stop_bridge.py   Bridge だけを起動・停止
  rhino_commands/          Rhino コマンド（install_commands.py で GHDE などのエイリアスを登録し、lib\ に部品を入れる）
  web_explorer/            [3] Web Design Explorer（Flask）、閲覧用書き出し、Cloudflare Pages への公開
  installer/               インストーラー（Inno Setup）
  docs/                    文書
  tests/                   Rhino なしで動く単体テスト（偽の Bridge を使用）
  lib/                     Web 用の部品（インストーラーが同梱。git に入れない）
  backup/ logs/            config.json の過去版（最新 20 件）、アプリのログ（git に入れない）
```

## 動作の仕組み（実機で確認済み）

- **パラメータ設定**: スライダーごとに `GH_NumberSlider.SetSliderValue()` を呼び、最後に `GH_Document.NewSolution(false)` を1回だけ実行します（再計算は1回）。
- **撮影**: `Rhino.Display.ViewCapture` で撮影します。GH のプレビューと Rhino 上の敷地図が写り、Bake はしません。ビューの縦横比で撮影してから、指定サイズに余白を足します。
  撮影前のビューは `ViewportInfo` に保存し、撮影後に元に戻します。
- **UI スレッド**: HTTP の受付と生成ループはバックグラウンドスレッドで動かします。Rhino と GH の処理は `RhinoApp.InvokeOnUiThread` で1件ずつ実行します。
- **復元**: 既定では、保存した全スライダーの値を戻します（`restore_scope` を `"seeds_only"` にすると、変化させたパラメータだけを戻します）。
  復元のときは、その案を撮影したときの視点の定義を使います。
- **3D**: 各案の `images\<ID>\model.glb` と、プロジェクトごとの `context.glb`（敷地）。glTF 2.0、Y-up、mm、プロジェクト共通の原点（`project.json` の `origin`）からの相対座標。
  three.js r160（MIT）を `web_explorer\static\vendor` に同梱。ブラウザの WebGL の数の上限のため、コンタクトシートでは動く 3D 画面を 1 つだけ使い回します。
- **値の列**: まとめ方 `values` の評価指標は、リストのまま `/apply` の応答で返り、`generate.save_values` が
  `images\<ID>\<名前>.csv`（見出し `value`、1 行 1 値。点は見出し `x,y,z`）に書いて `params.json` の `value_files` に載せます（`metrics` には入れない）。
  Web の指標一覧からは外します。分析は `analysis\height_ratings.py`（numpy だけ。テストは `tests/test_height_analysis.py`）。
- **値だけ生成**: 生成オプション `values_only` では撮影・3D をせず、`compute_metrics` と同じ `scope_keep` で評価指標の部分だけを解きます。
  `project.json` に `values_only: true` を書き、その後の作り直し・案の追加もそれに従います（`runner.start_update`）。
  Web のプロジェクト一覧から外し、`publishing.after_run` は公開しません。試し撮りでは無視します。
- **分析タブ**: `analysis\workflow.py` が次を 1 回で行い、最後の行に JSON を出します（テストは `tests/test_workflow.py`）。
  - `reviews_cloud.sync`（公開していなければ飛ばす）
  - `height_ratings.main` か `height_vae.main`。目標は `--objective "custom1=1,metric:面積=-0.5"` の 1 つで、
    `height_ratings.objective_target` が★（`rating_targets`）と評価指標（`metric_targets`、`params.json` の `metrics`）を
    合わせます。項目が 1 つならその値×重み、2 つ以上なら共通の案で各項目を標準化して重み付きで合計します。
    出力は `best_objective_<spectrum|vae>.csv`。
  - 評価のあるプロジェクトは複数渡せます（`height_ratings.load_projects`：全案の点を 1 つの格子に載せ、案は
    (フォルダ, ID) で区別）。★は項目名で合わせ、評価者の平均は全プロジェクトをまとめて引きます。出力は最初のフォルダ。
  パネルはそれを `analysis.python`（既定 `py`。`python_exe` の代わりは Rhino の Python で numpy がない）の別プロセスで動かし、`gh_params.set_points` で Point パラメータの内部データに点を入れます。
  `analysis\` はインストーラーに入り、numpy・torch は入りません。
- **閲覧用書き出し**: `file://` で開いたページは ES モジュールや `fetch` を使えないため、three.js とアプリのコードは
  `assets\ghde_runtime.js` に文字列として入れ、開いたときに読み込みます。
- **Web 公開**: Cloudflare の公式 CLI（wrangler）と同じ方式で、変わったファイルだけ送ります。サイトの作業用コピーは
  `%LOCALAPPDATA%\GH_Design_Explorer\publish\<サイト名>\`、トークンは `%LOCALAPPDATA%\GH_Design_Explorer\cloudflare_token.txt`（環境変数 `CLOUDFLARE_API_TOKEN` でも可）。
  コメントの共有は Cloudflare D1（`ghde-reviews-<サイト名>`）と `web_explorer/worker/_worker.js` で、次の公開時に自動で作成・接続します。
- **Python**: Web 画面のサーバと公開は、`web.python` が空なら Rhino 8 付属の Python（`%USERPROFILE%\.rhinocode\py39-rh8\python.exe`）で動きます。
  部品は `<インストール先>\lib`（`common/__init__.py` が Python 3.9 のときだけ `sys.path` に追加）。
- **セキュリティ**: Bridge と Web は 127.0.0.1 でだけ待ち受けます。Web は Host の許可リスト、Bridge は Origin / Host / Content-Type を検査します。

## Bridge API（127.0.0.1:8710、JSON）

| Method | Path | Body |
|---|---|---|
| GET | /status | –（処理中なら `busy`、パネルから生成中ならそのフォルダを `generating` で返す）|
| GET | /params | –（スライダー一覧・接続先・GH で選択中のスライダー）|
| POST | /apply | `{"values": {guid: number}, "metrics"?: [指標の定義]}`（metrics を渡すと再計算直後の値を返す） |
| POST | /compute_metrics | `{"project": フォルダ, "metrics"?: true または指標名の一覧, "meshes"?}`（既存プロジェクトの評価指標・3D メッシュを後から作成。パネルの「既存のプロジェクトに追加」は runner.start_update で、視点・敷地も扱う） |
| POST | /export_mesh | `{"path", "max_faces"?, "origin"?}`（現在の GH プレビューを .glb に） |
| POST | /export_context | `{"path", "origin", "margin"?}`（モデル周辺の Rhino オブジェクトを .glb に） |
| POST | /capture | `{"out_dir", "views", "view_defs"?, "width"?, "height"?, "format"?, "display_mode"?, "margin"?}` |
| POST | /set_view | `{"view", "view_def"?}` |
| POST | /restore | `{"values", "view", "view_def"?}` |
| POST | /shutdown | – |

## コマンドラインから使う（任意）

Bridge が起動している状態で、次のように実行します。省略した項目は `config.json` の値を使います。
```
generate.bat --count 30
generate.bat --count 20 --mode sequential --start 1
generate.bat --values "10,50,100" "57,12,34"         # 値を直接指定（パラメータタブの順）
generate.bat --mode grid                              # パラメータタブの「値の一覧」「組」の組み合わせ
generate.bat --mode grid --into <プロジェクトフォルダ>  # 既存のプロジェクトに追加
generate.bat --count 10 --views iso,top --out D:\ghde_out --project 屋根A --format jpg --width 1200 --height 900
start_web.bat
export.bat <プロジェクトフォルダ>
```
Web 公開もコマンドで操作できます：`web_explorer/publish.py --enable <プロジェクトフォルダ>` / `--disable` / `--check`。

## テスト

```
py -X utf8 -m unittest discover -s tests -t .
```

## UI を揃える（手元の Web と公開版・閲覧用）

手元の Web（`web_explorer/templates/`）と、公開サイト・閲覧用の書き出し（`web_explorer/templates/share/`）は別のテンプレートですが、
**意図的に違うもの以外は同じ UI** にします。片方だけ直すとずれるので、次の決まりで作ります。

- **部品は共通にする**：見た目と動きは同じ `static/` の CSS・JS（`style.css` `sheet.js` `dpane.js` `review.js` `projects.js` `splitter.js` など）を両方で使います。
  テンプレートで作る部分も、できるだけ共通の部品（`_detail.html` `_sheettools.html`）にします。
  ヘッダーは `templates/_projhead.html`（手元）と `templates/share/_projhead.html`（公開版：手元から編集・共有・Rhino を除いたもの）で、同じ並びにします。
- **閲覧専用の違いだけを分ける**：公開版にないのは、Rhino 関係（状態の表示・適用・評価指標の計算）、編集（名前・メモ・削除）、
  共有・ファイル操作、手元のフォルダのパス（公開サイトに載せない）です。JS では `window.GHDE_STATIC`（書き出し・公開版）や
  `window.GHDE_SUMMARIES`（公開サイトの一覧）で分けます。
- **テストで確かめる**：`tests/test_ui_parity.py` が、同じプロジェクトの手元のページと公開版のページ（一覧・コンタクトシート・マップ・コメント一覧・3D ビューア）を作り、
  ボタン・リンク・入力欄・ラベル・メニュー・要素の id・読み込むスクリプトを比べます。片方にしかない部品があると失敗します。
  **新しい UI を足したら両方に入れる**か、意図的に片方だけにするなら、そのファイルの `INTENDED` に理由と一緒に書き足します
  （`INTENDED` に書いた部品が両方にそろったときも、古い記述として失敗します）。

## インストーラーを作る・配る

1. `VERSION` を上げ、`docs/` の「対象：v…」を合わせます。
   `VERSION` が変わると、各 PC で次に Web サーバが起動したとき、Web 公開中のページがすべて新しい画面で作り直されます
   （開発中の変更は `VERSION` を上げるまで公開ページに出ません。1 件だけ先に出すときはその案の［今すぐ更新］）。
2. Inno Setup 6（`winget install JRSoftware.InnoSetup`）と Rhino 8 がある PC で `installer\build.bat` を実行します。
   部品（`requirements.txt`）を Rhino 8 の Python 用に `installer\build\lib` へ取得し（このときだけインターネットが必要）、
   `installer\Output\GH_Design_Explorer_Setup_<版>.exe` を作ります。
3. 新しい版でファイルを削除・改名したときは、上書きインストールで古いファイルが残らないよう、`installer\ghde.iss` の `[InstallDelete]` に書き足します。
4. `installer\build.bat` は ASCII だけで書きます（cmd が ANSI コードページで読むため）。
