# セキュリティの報告

GH Design Explorer に脆弱性を見つけた場合は、公開の Issue には書かず、
GitHub のこのリポジトリの［Security］タブ →［Report a vulnerability］から非公開で知らせてください。

報告には、次のものがあると助かります。

- 影響のある版（パネルのタイトルやプロジェクト一覧に表示されます。例：v1.11.1）
- 再現の手順と、何ができてしまうか
- 関係するファイルや画面

修正は最新の版に対して行います。

## 設計上の前提

- Rhino との連携（Bridge）と Web 画面のサーバは、この PC の中（127.0.0.1）からだけ使う前提です。
  `config.json` の `host` を `0.0.0.0` などに変えて外から見えるようにすることは想定していません。
- Web に公開したサイトは、Cloudflare Access を設定しない限り、URL を知っている人は誰でも見られ、コメントも書けます
  （[使い方ガイド](docs/guide.md#web-に公開するurl-で共有)）。
- Cloudflare の API トークンは `%LOCALAPPDATA%\GH_Design_Explorer\cloudflare_token.txt` に保存されます。
  権限は Pages と D1 の「編集」だけにしたトークンを使ってください。
