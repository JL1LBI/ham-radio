# QSO One Beacon Dashboard

QSO OneのBeaconルームを、レトロTUI風の6ペインダッシュボードで同時受信・監視できるWindows用ツールです。

![platform](https://img.shields.io/badge/platform-Windows-blue)

## ダウンロード

実行ファイル（EXE）は [Releases](../../releases) からダウンロードしてください。インストール不要で、起動するだけです。

## 主な機能

- 最大6ルームを同時受信し、音声をミキシングして再生（Japan / Japan-X / JP-Izumo_Room / JP-Kochi が初期設定）
- 各ルームの在籍局・リスナー数・発話中局をリアルタイム表示
- 監視局（Watch）登録：指定したコールサインの局が入室すると通知（`-WEB` 等のサフィックス付きも自動で一致）
- LAST HEARD（直近の発話履歴）タイムライン
- 接続品質バー表示、ルームごとのミュート／全ミュート
- システムトレイ常駐、常に前面表示、フォントサイズ切替
- 日本語／英語／フランス語の3言語切替

## 使い方

1. ReleasesからEXEをダウンロードして起動します。
2. ペインのルーム名をクリックすると、受信するルームを変更できます。
3. 在籍局のコールサインをクリックすると監視局に登録／解除できます。
4. `[Go Web]` ボタンで、そのルームのBeacon Webページを開けます。

受信専用（listen-only）で接続するため、送信はできません。交信にはQSO One本体をご利用ください。

## 仕組み

BeaconのWeb APIからlisten-onlyトークンを取得し、LiveKitで各ルームに受信専用接続しています。設定は `%APPDATA%\qso1-beacon-dashboard\config.json` に保存されます。

## 作者

JL1LBi — https://www.qrz.com/db/JL1LBI

---

## English

QSO One Beacon Dashboard is a small Windows tool for listening to QSO One Beacon rooms in a retro TUI-style 6-pane dashboard.

### Download

Download the executable (EXE) from [Releases](../../releases). No installation needed — just launch it.

### Features

- Listen to up to 6 Beacon rooms at the same time (listen-only), with the audio mixed together (Japan / Japan-X / JP-Izumo_Room / JP-Kochi by default)
- See at a glance who is talking and who is in each room, with listener counts, in real time
- Watch list: register the callsigns of stations you want to monitor and get a notification when they join a room (suffixes such as `-WEB` are matched automatically)
- LAST HEARD timeline of recent transmissions
- Connection quality bars, per-room mute / mute all
- System tray resident, always-on-top, font size switching
- Fully supports English (Japanese / English / French): after launching, click "JA" in the top right and switch it to "EN"

### How to use

1. Download the EXE from Releases and launch it. To use it in English, click "JA" in the top right and switch it to "EN".
2. Click a pane's room name to change which room it receives.
3. Click a callsign in a room to add or remove it from your watch list.
4. Use the `[Go Web]` button to open that room's Beacon web page.

It connects listen-only, so you cannot transmit with it. Please use the QSO One app itself for QSOs.

### How it works

It obtains a listen-only token from the Beacon Web API and connects to each room receive-only via LiveKit. Settings are saved in `%APPDATA%\qso1-beacon-dashboard\config.json`.

### Author

JL1LBi — https://www.qrz.com/db/JL1LBI
