# xr50-remote

ソニーのテレビ **BRAVIA K-55XR50** を、スマホのブラウザから操作するための
Web フロントエンドです。テレビの REST API（IP 制御）を使います。
Python の標準ライブラリだけで書いた小さなサーバーで、Docker compose で動かします。

> ソニーとは関係のない、個人が作った非公式のツールです。BRAVIA はソニーグループの商標です。

## できること

- 電源 入/切、音量 ＋/−、消音、入力切替（HDMI）
- 電源 入 を SwitchBot ハブの赤外線で送る（設定したときだけ）
- いまの状態（電源・音量・入力）と、放送中なら局と番組名・放送時間
- 画面だけ消す（音は出したまま。省電力モードを `pictureOff` にし、つけるときは元のモードに戻す）
- リモコン（十字キー・決定・戻る・ホーム、番組表、数字、地デジ/BS/CS、色ボタン、再生操作など）
- 十字キーは iPod のようなホイール（輪をなぞると上下、矢印は長押しでくり返し）
- チャンネル（地デジ・BS・CS・BS4K・CS4K の放送局一覧から選局）
- アプリの起動（テレビに入っているアプリの一覧から）
- 画質（画質モード・明るさなど）と音の出力先の変更
- 録画予約の一覧（見るだけ。予約の追加や削除はできません）

テレビの設定を壊したり、元に戻せなくなったりする操作（予約やコンテンツの削除、
アプリの削除、再起動など）は、わざと入れていません。

## 対応機種

K-55XR50 で動作を確かめています。BRAVIA の REST API は機種で共通の部分が多いので、
同じ世代の Google TV の BRAVIA なら動くかもしれませんが、確かめていません。
使えるボタンやアプリ、画質の項目はテレビから読んで出すので、機種による違いはある程度吸収します。

## ⚠ 注意: インターネットに出さないでください

このページには **ログインがありません**。開ける人は誰でもテレビを操作できます。
自宅の LAN か、Tailscale などの自分だけの VPN の中で使ってください。
ポート開放やトンネル、公開用のリバースプロキシで外から開けるようにはしないでください。

ほかのサイトからこっそり操作されないように、`POST` は `Content-Type: application/json`
だけを受け付け、CORS は許可していません。

## テレビ側の準備

1. テレビの設定の「IP 制御」で、認証を「ノーマルと事前共有キー」にし、「事前共有キー」を決める
2. 「リモート起動」を有効にする（待機中から電源を入れるため）。
   省電力の設定によって待機中に電源が入らないときは、下の「SwitchBot で電源を入れる」
3. できればルーターでテレビの IP アドレスを固定する（固定しないなら下の「ホスト名で指定する」）

メニューの場所はソフトウェアの版で違うことがあります。

## 動かす（Docker compose）

```bash
git clone <このリポジトリ> xr50-remote
cd xr50-remote
cp .env.example .env
chmod 600 .env
nano .env                     # BRAVIA_HOST と BRAVIA_PSK を書く
docker compose up -d --build
docker compose logs -f        # 「待ち受けます」が出れば OK（Ctrl+C で抜ける）
```

`http://<動かしているマシンのIP>:8780` を開きます。ポートは `.env` の `WEB_PORT` で変えられます。

`restart: unless-stopped` とヘルスチェック（`/healthz`）を付けているので、
落ちたときは自動で立ち上がり、`docker ps` で healthy / unhealthy が分かります。

### 設定（`.env`）

| 名前 | 内容 |
|---|---|
| `BRAVIA_HOST` | テレビの IP アドレスかホスト名（`名前:ポート` も可） |
| `BRAVIA_PSK` | テレビに設定した事前共有キー |
| `TV_NAME` | ページに出す名前（既定は「テレビ」） |
| `WEB_PORT` | ページを開くポート（既定 8780） |
| `BRAVIA_VOLUME_TARGET` | 音量を変える出力先（既定 `speaker`） |
| `SWITCHBOT_TOKEN` / `SWITCHBOT_SECRET` / `SWITCHBOT_DEVICE_ID` | 電源 入 を SwitchBot で送るとき（下の「SwitchBot で電源を入れる」） |
| `SWITCHBOT_BUTTON` | 学習させたボタンで電源を入れるときの、そのボタンの名前 |

事前共有キーは `.env` にだけ書きます。`.env` は `.gitignore` と `.dockerignore` で
除外していて、リポジトリにもイメージにも入りません。ログにも出しません。
ファイルで渡したいときは `BRAVIA_PSK_FILE=/run/secrets/...` のように `_FILE`
付きの名前で場所を指定すると、そのファイルの中身を読みます。
SwitchBot のトークンとシークレットも同じです（`SWITCHBOT_TOKEN_FILE`、`SWITCHBOT_SECRET_FILE`）。

### SwitchBot で電源を入れる

テレビの省電力まわりの設定によっては、待機中のテレビが REST API の電源 入 を
`Illegal State（7）` で断ります（状態の問い合わせや電源 切 は効きます）。Wake-on-LAN も受けません。
SwitchBot ハブ（ハブミニ、ハブ 2 など）にテレビのリモコンを登録してあれば、
電源 入 だけを SwitchBot の赤外線で送れます。ほかの操作は今まで通り REST API です。

1. SwitchBot アプリで、ハブにテレビ（赤外線のリモコン）を登録する
2. アプリの「プロフィール → 設定」でアプリのバージョンを 10 回たたくと
   「開発者向けオプション」が出るので、トークンとクライアントシークレットを `.env` の
   `SWITCHBOT_TOKEN` と `SWITCHBOT_SECRET` に書く
3. テレビのデバイス ID を調べて `SWITCHBOT_DEVICE_ID` に書く。
   `set -a; . ./.env; set +a; uv run tools/switchbot_devices.py` で、
   赤外線の機器の名前と ID の一覧が出ます（読むだけで、何も操作しません）
4. `docker compose up -d` で作り直す。ログに「電源 入 は SwitchBot（赤外線）で送ります」と出ます

赤外線の電源ボタンは入/切の切り替えのことがあるので、送る前にテレビに電源の状態を聞き、
オンなら送りません。送ってから 15 秒のうちも送りません（二度押しで切れないように）。
ふつうは `turnOn`（電源ボタン）を送ります。リモコンのボタンを覚えさせた「DIY」の
テレビでも、電源ボタンは `turnOn` で届きます（K-55XR50 で確認）。`SWITCHBOT_BUTTON` は、
「その他」の機器に好きな名前で覚えさせたボタンを送るときだけ書きます。DIY のテレビで
電源ボタンの名前を書くと、SwitchBot が `internal server error（190）` を返して送れません。

SwitchBot のクラウド（`api.switch-bot.com`）を通るので、このサーバーからインターネットに
出られる必要があります。1 日に呼べる回数（1 万回）に限りがありますが、
SwitchBot を呼ぶのは電源 入 を押したときだけです。

### ホスト名で指定する

`BRAVIA_HOST` には IP アドレスのほか、ホスト名も書けます。
起動時のログに `テレビ: <名前> → <IP>` と、引けたアドレスが出ます。
引いたアドレスは 5 分使い回し、テレビにつながらなかったときはすぐ引き直します。

- **`.local` の名前（mDNS）**: BRAVIA は `Android.local` のような名前で mDNS に出ています。
  Docker のコンテナの中からは mDNS が引けないので、`compose.yaml` で
  ホストの avahi-daemon のソケット（`/run/avahi-daemon`）を読み取り専用で渡し、
  アプリが avahi に聞きます。ホストで avahi-daemon が動いている必要があります
  （`systemctl is-active avahi-daemon`）。名前が引けるかは
  `avahi-resolve -4 -n Android.local` で、テレビの出している名前は
  `avahi-browse -rt _androidtvremote2._tcp` で確かめられます。
  `avahi-browse` で見える `Android_<英数字>.local` という長い名前は、テレビが
  待機や再起動のときに変えることがあるので、`BRAVIA_HOST` には `Android.local` を書いてください。
- **ほかの名前**: ふつうの名前解決（コンテナの DNS → ホストの DNS 設定）で引きます。
  ルーターの DNS にテレビの名前を登録したときなどはこちらです。

### 更新

```bash
git pull
docker compose up -d --build
```

### Docker を使わずに動かす

[uv](https://docs.astral.sh/uv/) があれば、そのまま動きます（依存はありません）。

```bash
set -a; . ./.env; set +a; uv run app.py    # http://localhost:8080
```

`.env` を読み込むのは、キーをシェルの履歴に残さないためです。

## 実機なしで試す

偽のテレビ（`tools/mock_bravia.py`）があります。

```bash
uv run tools/mock_bravia.py --port 8099 --psk 1234 &
BRAVIA_HOST=127.0.0.1:8099 BRAVIA_PSK=1234 uv run app.py
python3 -m unittest discover -s tests -v
```

## 中身

| ファイル | 役目 |
|---|---|
| `app.py` | Web サーバー本体。`static/` を配り、`/api/` でテレビを操作する |
| `bravia.py` | BRAVIA REST API と IRCC のクライアント、ホスト名の解決 |
| `wake.py` | 電源 入 を SwitchBot の赤外線で送る |
| `static/` | ページ（HTML / JS / CSS） |
| `compose.yaml` / `Dockerfile` | Docker で動かす設定 |
| `.env.example` | 設定の見本。これをコピーして `.env` を作る |
| `tools/mock_bravia.py` | 偽のテレビ |
| `tools/switchbot_devices.py` | SwitchBot の機器のデバイス ID を調べる |
| `tests/` | 偽のテレビを使った試験 |

## API

ページの裏で使っている API です。`POST` は `Content-Type: application/json` が必須です。
ページから送れる値は、テレビが返した一覧・候補・範囲の中のものだけで、ほかは 400 になります。

| メソッド | パス | 本文 |
|---|---|---|
| GET | `/api/config` | |
| GET | `/api/tv/status` | |
| POST | `/api/tv/power` | `{"on": true}`（SwitchBot の設定があれば、入はそちらで送る） |
| POST | `/api/tv/volume` | `{"step": 1}`（−1 で下げる）か `{"level": 20}` |
| POST | `/api/tv/mute` | `{"mute": true}` |
| POST | `/api/tv/input` | `{"uri": "extInput:hdmi?port=2"}` |
| GET | `/api/tv/remote` | 押せるボタンの一覧 |
| POST | `/api/tv/remote` | `{"button": "Up"}` |
| GET | `/api/tv/apps` | |
| POST | `/api/tv/app` | `{"uri": "<一覧の uri>"}` |
| GET | `/api/tv/channels` | 放送の種類ごとの局の一覧 |
| POST | `/api/tv/channel` | `{"uri": "<一覧の uri>"}` |
| POST | `/api/tv/screen` | `{"off": true}`（画面だけ消す）/ `{"off": false}` |
| GET | `/api/tv/settings` | 画質と音の設定（今の値と候補） |
| POST | `/api/tv/picture` | `{"target": "brightness", "value": 30}` |
| POST | `/api/tv/sound` | `{"target": "outputTerminal", "value": "speaker"}` |
| GET | `/api/tv/recordings` | 録画の状態と予約の一覧 |
| GET | `/healthz` | |

BRAVIA の API の仕様は、ソニーの
[REST API Reference](https://pro-bravia.sony.net/remote-display-control/rest-api/reference/)
にあります（リモコンのボタン、チャンネル、画質の一部は、実機の応答を見て使っています）。
