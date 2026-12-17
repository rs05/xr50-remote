# CLAUDE.md

このリポジトリで作業する Claude 向けのメモ。人向けの説明は README.md。

## 概要

xr50-remote: ソニー BRAVIA K-55XR50 専用の、REST API（IP 制御、事前共有キー）の Web フロントエンド。スマホのブラウザから操作する。Docker compose（`restart: unless-stopped` + ヘルスチェック）で動かし、LAN か自分だけの VPN の中で使う。ソースは公開リポジトリ。ソニーとは関係のない非公式のツール。

## 守ること

- **標準ライブラリだけで書く。** 依存を足さない。`app.py` と `tools/` のスクリプトには PEP 723 のメタデータを書く（ユーザーは uv を使う）。`requires-python = ">=3.11"`。
- **秘密の値をリポジトリに入れない。** 事前共有キー（`BRAVIA_PSK`）は `.env`（`.gitignore` と `.dockerignore` で除外）か `BRAVIA_PSK_FILE` で渡す。見本の `.env.example` のキーは空のままにする。ログにも出さない。
- **公開リポジトリなので、作者の環境を書かない。** 実際の IP アドレス、テレビの mDNS 名、tailnet 名、ホームラボの構成などは、コード・文書・試験・コミットメッセージに入れない。例は `192.168.0.50` や `Android.local` のような一般的なものにする。
- **ネットワークの外に出す作りにしない。** ソースは公開するが、ページにログインは無い。外から入れるようにする変更（ポート開放、トンネル、公開用のリバースプロキシ）はしない。README の注意書きも消さない。
- **非公式であることを保つ。** BRAVIA はソニーの商標。名前やページに BRAVIA を製品名のように使わず、ソニーのロゴや画像も入れない。README の断り書きを残す。
- **POST は JSON だけ受ける。** ほかのサイトから勝手に操作させないため（JSON の POST はブラウザの事前確認が要り、このサーバーは CORS を許可しない）。CORS ヘッダーを足さない。
- **ページから送れる操作は決めたものだけ。** テレビは `App.tv_action()` の分岐。入力は `extInput:` で始まる URI だけ。リモコンは `app.REMOTE_BUTTONS` のボタンだけ（電源・録画・デモ用は入れない）。アプリとチャンネルはテレビが返した一覧にある URI だけ。画質・音質はテレビが返した候補か範囲の値だけ（`check_setting()`）。録画は読むだけ。増やすときは試験も足す。
- 戻せない操作（録画予約やコンテンツの削除、アプリの削除、requestReboot など）はボタンにしない。
- ユーザー向けの文言（ページ、ログ、README）は日本語。

## BRAVIA REST API（公式 API Reference で確認済み）

`POST http://<TV>/sony/<service>`、本文 `{"method", "id", "params", "version"}`、ヘッダー `X-Auth-PSK`。失敗は `{"error": [code, message], "id"}`。

| service | method | version | 認証 | params |
|---|---|---|---|---|
| system | getPowerStatus | 1.0 | none | `[]` → `[{"status": "active" / "standby"}]` |
| system | setPowerStatus | 1.0 | generic | `[{"status": true}]` |
| audio | getVolumeInformation | 1.0 | none | `[]` → `[[{"target", "volume", "mute", "maxVolume", "minVolume"}]]` |
| audio | setAudioVolume | 1.2 | generic | `[{"target": "speaker", "volume": "+1" / "-1" / "20", "ui": "on"}]` |
| audio | setAudioMute | 1.0 | generic | `[{"status": true}]` |
| avContent | getCurrentExternalInputsStatus | 1.1（無ければ 1.0） | none | `[]` → `[[{"uri", "title", "label", "connection", "icon", "status"}]]` |
| avContent | setPlayContent | 1.0 | generic | `[{"uri": "extInput:hdmi?port=2"}]` |
| avContent | getPlayingContentInfo | 1.0 | private | `[]` → `[{"uri", "source", "title"}]`（放送中は `dispNum`, `programTitle`, `startDateTime`, `durationSec` も） |
| system | getRemoteControllerInfo | 1.0 | none | `[]` → `[{"bundled", "type"}, [{"name", "value"}]]` |
| （IRCC） | `POST /sony/ircc` | — | generic | SOAP `X_SendIRCC`、`IRCCCode` に上の value |
| appControl | getApplicationList | 1.0 | private | `[]` → `[[{"title", "uri", "icon"}]]` |
| appControl | setActiveApp | 1.0 | generic | `[{"uri": ...}]` |
| avContent | getSourceList | 1.0 | none | `[{"scheme": "tv"}]` → `[[{"source": "tv:isdbt"}, ...]]` |
| avContent | getContentList | 1.5 | private | `[{"uri": "tv:isdbt", "stIdx", "cnt"}]` → `[[{"uri", "title", "dispNum", "visibility", ...}]]` |
| system | getPowerSavingMode / setPowerSavingMode | 1.0 | none / generic | `{"mode": "off" / "low" / "high" / "pictureOff"}` |
| video | getPictureQualitySettings / setPictureQualitySettings | 1.0 | generic | get `[{"target": ""}]` → `[[{"target", "currentValue", "isAvailable", "candidate"}]]`、set `[{"settings": [{"target", "value"}]}]` |
| audio | getSoundSettings / setSoundSettings | 1.1 | generic | 同じ形。実機は `outputTerminal` だけで candidate を返さない |
| recording | getScheduleList（1.1、無ければ 1.0）/ getRecordingStatus | 1.0 | private | `[{"stIdx", "cnt"}]` → `[[{"title", "channelName", "startDateTime", "durationSec", "repeatType", ...}]]` |

getRemoteControllerInfo 以下の行は、公式資料ではなく実機の応答と getMethodTypes（2026-12-14）から書いた。認証の欄は偽のテレビに合わせた目安。

- 待機中は音量・入力の問い合わせがエラーになる機種があるので、`tv_status()` は電源が `active` のときだけ聞く。
- テレビ放送やアプリの表示中は `getPlayingContentInfo` が入力を返さないことがある。エラーにしない。
- テレビへの呼び出しは `App.tv_lock` で一度に 1 つにしている。
- 「画面を消す」は省電力モードを pictureOff にする。消す前のモード（実機はふだん `low`）を覚えておき、つけるときに戻す。アプリを再起動して忘れたときは `off` に戻す。
- 電源 入 は、`SWITCHBOT_TOKEN` / `SWITCHBOT_SECRET` / `SWITCHBOT_DEVICE_ID` がそろっていれば SwitchBot API v1.1（`POST /v1.1/devices/{id}/commands`、`turnOn`、`SWITCHBOT_BUTTON` があればその customize）で送る（`wake.py`、`App.wake_tv()`）。そろっていなければ今まで通り setPowerStatus。赤外線の電源は切り替えのことがあるので、送る前に getPowerStatus を聞いてオンなら送らず、送ってから `WAKE_COOLDOWN` 秒も送らない。SwitchBot へは `tv_lock` の外で送る。トークンとシークレットはログやエラーに出さない。
- 音の出力先の値（`speaker`, `speaker_hdmi`, `hdmi`, `audioSystem`）は実機が候補を返さないので `SOUND_VALUES` に書いてある。`speaker` 以外は実機で未確認。

## 実機の情報（K-55XR50、2026-12 時点）

- curl で getPowerStatus、getVolumeInformation、setAudioVolume（"+1"）、setPowerStatus（切と、待機からの入）が動いた。
- 品番は K-55XR50（mDNS の `_androidtvremote2._tcp` の `model=` で確認、2026-12-14）。
- mDNS では `Android.local` と `Android_<英数字>.local` の 2 つの名前で出ている。長い方は待機中に別の名前に変わった（2026-12-14）ので、`BRAVIA_HOST` には `Android.local` を勧める。
- 入力一覧（getCurrentExternalInputsStatus）と getPlayingContentInfo も実機で応答した（2026-12-14、`/api/tv/status` 経由）。入力は HDMI 1〜4（HDMI 3 が eARC/ARC）。テレビ放送の表示中、getPlayingContentInfo は `tv:isdbt?...` の URI と局名を返した。
- 実機の `guide` / getSupportedApiInfo（2026-12-14）で、上の表のメソッドと版はすべて対応していた。ほかに対応していたもの（機能を足すときの候補）:
  - system: getRemoteControllerInfo 1.0（IRCC のリモコンボタン）, getSystemInformation 1.0/1.7, getLEDIndicatorStatus 1.0, setLEDIndicatorStatus 1.1, getPowerSavingMode / setPowerSavingMode 1.0, getWolMode / setWolMode 1.0, getCurrentTime 1.0/1.1, requestReboot 1.0
  - audio: getSoundSettings 1.1, setSoundSettings 1.1, setAudioVolume 1.0 も
  - avContent: getContentList 1.0/1.2/1.5, getSourceList 1.0, getSchemeList 1.0, setPlayTvContent 1.0/1.1
  - appControl: getApplicationList 1.0, setActiveApp 1.0, getApplicationStatusList 1.0
  - video: getPictureQualitySettings / setPictureQualitySettings 1.0/1.1
  - recording: 録画予約の一覧・追加・削除もあるが、戻せない操作（予約の削除、deleteContent、uninstallApp、requestReboot など）はボタンにしない。
- 2026-12-15、テレビの省電力まわりの設定を変えたあと: 待機中に setPowerStatus（入）を送ると、ほとんど `Illegal State（7）` で入らない（切ってから 4 秒〜3 分 20 秒後の 6 回）。ただし 2 回は入った（エラーなしで 1 回、7 を返して 20 秒後に 1 回）。決まりは分からなかった。待機中も getPowerStatus などには応答する。getWolMode は待機中 `{"enabled": false}`、WoL のマジックパケット（ホストから LAN のブロードキャストへ）では入らなかった。ネットワークは有線。電源 入 は SwitchBot の赤外線で送ることにした。
- 2026-12-16、SwitchBot（ハブ 2、DIY TV として電源ボタンを覚えさせた機器）から `turnOn` を送ると、待機中のテレビが 5 秒でついた。同じ機器に customize でボタン名「電源」を送ると `internal server error（190）` で送れなかった。
- 2026-12-17、番組表（EPG）を返す API は無い。getMethodTypes（応答は `result` でなく `results` に入る）で system / avContent / audio / video / appControl / recording の全メソッドを見たが、番組表のものは無かった（recording も予約・重なり・履歴だけ）。getContentList の局の項目は局名・番号・URI・`visibility` だけで番組は無く、局の URI を渡すと 1.5 は局の一覧、1.0 / 1.2 は Illegal Argument（3）。番組の情報は getPlayingContentInfo の今映している局の今の番組だけ。番組表はリモコンの GGuide でテレビに出す。
- 2026-12-14、上の読むだけのメソッドは実機ですべて応答した（ボタン 40 個中 40 個あり、アプリ 36、局は地デジ 22・BS 60・CS 57・BS4K 10・CS4K 3、録画予約 0 件）。同じ日に、ページの API 経由で setPowerSavingMode（low → pictureOff → low に戻る）、setPictureQualitySettings（明るさ 35 → 36 → 35）、IRCC（Up）が動いた。setActiveApp（アプリの起動）、選局（setPlayContent に tv: の URI）、setSoundSettings（音の出力先の変更）も、ページから実機で動いた（2026-12-14、ユーザーが確認）。

## 確かめ方

`python3 -m unittest discover -s tests -v`。`tests/test_app.py` が偽のテレビ（`tools/mock_bravia.py`）を立てて、`/api` を通しで試す。手で触るときは README の「実機なしで試す」。

実機では `docker compose logs -f` と、curl で `/api/tv/status` を見る。
