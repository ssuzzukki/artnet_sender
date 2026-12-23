# artnet_sender
Art-Net送信用の簡易的なアプリケーション

## 起動
- ソースから起動: `uv run artnet_sender`
- 実行ファイル(.exe)から起動: [GitHub Releases](https://github.com/ssuzzukki/artnet_sender/releases) から `artnet_sender.exe` をダウンロードしてそのまま実行できます. 

## アップデート (.exe 利用時)
上部の`Update`ボタンをクリックすると, GitHub Releases の最新バージョンを確認します.  
新しいバージョンがある場合は確認ダイアログのあと自動でダウンロード・置換して再起動します.  
(オフラインの現場でも起動の妨げにならないよう, ボタン押下時のみ確認を行います.) 
## 使い方
### 接続
Target IP欄に送信先のIPアドレスを入力して`Apply`(またはEnter)をクリック.  
ポートはArt-Net標準の6454です.  
ブロードキャストにはまだ対応していません. 
### ページの追加/切替/管理
タブをクリックしてページを切り替えられます(他ページに切り替えても送信中の値は維持されます).  
`+ Page`をクリックすると新しいページが追加され, `+ Add Fader`は現在開いているページにフェーダを追加します.  
`Page`入力欄を編集して`Rename`(またはEnter)でページ名を変更できます.  
`Delete Page`で現在のページを削除できます(最後の1ページは削除できません. ページを削除しても送信中の値は残ります). 
### フェーダの追加/設定
`+ Add Fader`をクリックして現在のページにフェーダを追加.  
直前のフェーダ(現在ページが空なら前のページの末尾)の次の`Channel`(512の次は次の`Universe`の1)が自動で設定されます.  
`Name`欄でフェーダの表示名を変更できます(空欄確定時は`Fader`に戻ります).  
操作したい`Universe`, `Channel`を入力または▲▼ボタンのクリックで設定.  
Universeは0, Channelは1から始まります.  
`Universe`や`Channel`を変更すると, 変更前に出力していたチャンネルの値は`0`に戻ります. 
### フェーダ操作
ツマミをドラッグ, もしくは下部の数値入力欄に直接値を入力・▲▼ボタンのクリックで値を上下できます. 
### フェーダ削除
下部のxボタンをクリック.  
フェーダを削除しても送信中の値は残ります. 
### 状態のインポート (JSON)
`Import JSON`をクリックしてJSONファイルを選択すると, 送信先IPと全ページ・フェーダの配置・名前・値を一括で読み込みます.  
読み込み時は現在のページ/フェーダと送信状態がすべて置き換わります(読み込みや検証に失敗した場合は現在の状態を維持します). 
### 状態のエクスポート (JSON)
`Export JSON`をクリックして保存先を指定すると, 現在の送信先IPと全ページ・全フェーダ(ページ名・フェーダ名・Universe・Channel・値)をJSONファイルとして書き出します.  
書き出したファイルはそのまま手編集して`Import JSON`で再読み込みできます. 

## 設定ファイル (JSON) の記述規則
文字コードは **UTF-8** の JSON オブジェクト形式で記述します. 

### ルートオブジェクト
| キー | 型 | 必須 | デフォルト | 説明 / 制約 |
| :--- | :--- | :--- | :--- | :--- |
| `target_ip` | string | 任意 | `"127.0.0.1"` | 送信先のIPv4アドレス (例: `"192.168.1.50"`). 前後の空白は自動で除去されます |
| `pages` | array | 条件付き必須 | - | ページ設定オブジェクトの配列 (1ページ以上必須). `faders`と同時指定不可 |
| `faders` | array | 条件付き必須 | - | 後方互換用の単一ページ形式. 指定時は `"Page 1"` として読み込まれます |

### `pages` 配列の各要素
| キー | 型 | 必須 | デフォルト | 説明 / 制約 |
| :--- | :--- | :--- | :--- | :--- |
| `name` | string | 任意 | `"Page 1"`, `"Page 2"`... | ページのタブ表示名. 空白のみの場合はデフォルト名になります |
| `faders` | array | **必須** | - | そのページに配置するフェーダ設定オブジェクトの配列 (`[]` も指定可) |

### `faders` 配列の各要素
| キー | 型 | 必須 | デフォルト | 説明 / 制約 |
| :--- | :--- | :--- | :--- | :--- |
| `name` | string | 任意 | `"Fader"` | フェーダの表示名. 空白のみの場合は `"Fader"` になります |
| `universe` | integer | 任意 | `0` | DMX Universe番号 (`0`〜`32767` の整数) |
| `channel` | integer | **必須** | - | DMX チャンネル番号 (`1`〜`512` の整数) |
| `value` | integer | 任意 | `0` | 初期フェーダ値 (`0`〜`255` の整数) |

### 記述上の注意
- **未知のキーはエラー**: タイポ防止のため, 上表にないキーが含まれている場合はインポートエラーになります.
- **数値の型**: `universe` / `channel` / `value` は整数のみ有効です(小数・文字列・`true`/`false` は不可).
- **JSON 標準準拠**: コメント(`//` 等)や末尾のカンマは使用できません.

### 記述例
複数ページ構成 (推奨形式):
```json
{
  "target_ip": "192.168.1.50",
  "pages": [
    {
      "name": "Front",
      "faders": [
        { "name": "Front L", "universe": 0, "channel": 1, "value": 200 },
        { "name": "Front R", "universe": 0, "channel": 2, "value": 200 }
      ]
    },
    {
      "name": "Spot",
      "faders": [
        { "name": "Spot 1", "universe": 1, "channel": 1, "value": 255 }
      ]
    }
  ]
}
```

単一ページの最小構成 (従来互換・`target_ip`, `name`, `universe`, `value` を省略):
```json
{
  "faders": [
    { "channel": 1 },
    { "channel": 2, "value": 128 }
  ]
}
```

## テスト
` uv run python -m unittest discover -s tests `

## 実行ファイル (.exe) のビルドとリリース
### ローカルビルド
```powershell
uv sync --dev
uv run python scripts/build_exe.py
```
ビルドが完了すると `dist/artnet_sender.exe` が生成されます. 

### GitHub Releases での自動ビルド・配布
`src/artnet_sender/__init__.py` と `pyproject.toml` のバージョンを更新したうえで `v*` タグ (例: `v0.2.0`) をプッシュすると, GitHub Actions (`.github/workflows/release.yml`) がテスト実行後に `artnet_sender.exe` をビルドして GitHub Release に自動公開します.