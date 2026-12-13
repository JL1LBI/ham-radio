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
