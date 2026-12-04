# GH Design Explorer

Rhino 8 / Grasshopper の定義で、指定したスライダーを自動で変えながら設計案を大量に生成し、
案ごとの画像・3D・評価指標をブラウザで並べて比べるツールです。

- **生成**：スライダーをランダムまたは連番で変え、案ごとに視点の画像・3D・評価指標（GH の数値出力）を保存します。
- **比較**：コンタクトシート（画像と 3D を並べる）と評価指標マップ（散布図・統計・相関）で見比べます。
  気になる案は［Rhino に適用］で Grasshopper に戻せます。
- **評価**：評価軸ごとの 5 段階評価と、画像にピンを置けるコメントで、複数人の意見を集められます。
- **共有**：閲覧用フォルダに書き出すか、Cloudflare Pages に公開して URL で見てもらえます。

![コンタクトシート](docs/images/web-sheet-feature.png)

## インストール

必要なもの：Windows と Rhino 8（Grasshopper）。Web 画面は Rhino 8 に付属の Python で動くので、Python を別に入れる必要はありません。

**インストーラーを使う場合（おすすめ）**：`GH_Design_Explorer_Setup_<版>.exe` を実行し、最後の画面で
「Rhino 8 を起動して GHDE コマンドを登録する」にチェックを入れたまま［完了］。詳しくは [はじめに](docs/getting-started.md) を見てください。
インストール先は `%LOCALAPPDATA%\Programs\GH_Design_Explorer` です。アンインストールは Windows の［設定］→［アプリ］から行います
（先に Rhino で `GHDEUninstall` を実行すると、コマンドの登録も外れます。設定と生成したデータは消えません）。

**フォルダをそのまま置く場合**
1. このフォルダを、自分のユーザーフォルダの下（例：`ドキュメント\GH_Design_Explorer`）に置きます（以下 `<インストール先>`）。
   設定（`config.json`）とバックアップをこのフォルダに書き込むため、`C:\Program Files` など書き込めない場所では動きません。
2. Rhino のコマンドラインで `_-RunPythonScript "<インストール先>\rhino_commands\install_commands.py"` を実行し、コマンドを登録します。
   Web 画面用の部品（Flask など）も、このとき `<インストール先>\lib` に自動でダウンロードされます（初回のみ。インターネット接続が必要）。
3. 初回起動時に `config.example.json` から `config.json` が作られます。設定はパネルで変えます。

更新するときは、Rhino をすべて閉じてから新しい版を上から入れます（または `<インストール先>` を上書きします）。
`config.json`・`backup\`・`logs\` は配布物に含まれないので、設定は残ります。

## 使い方

Rhino 8 で .3dm と GH 定義を開き、コマンドラインに `GHDE` と入力するとパネルが開きます。

| 文書 | 内容 |
|---|---|
| [はじめに](docs/getting-started.md) | インストールから、最初のプロジェクトを生成してブラウザで見るまで |
| [使い方ガイド](docs/guide.md) | 生成・評価指標・3D・コンタクトシート・マップ・評価とコメント・共有・通知などの機能別の説明 |
| [設定一覧](docs/settings.md) | Rhino のパネルの全項目の意味と既定値 |
| [困ったとき](docs/troubleshooting.md) | よくあるトラブルと、ログの場所 |
| [閲覧者ガイド](docs/viewer-guide.md) | 公開ページやフォルダを受け取った人向けの、見方と評価・コメントの付け方 |
| [開発者向け情報](docs/developer.md) | 構成・仕組み・Bridge API・テスト・インストーラーの作り方 |

## ライセンス

[MIT License](LICENSE)。three.js（MIT）を `web_explorer\static\vendor` に同梱しています。
