# clavis-asagi

Clavis の ASAGI プラグインです。HUL の DTL 1本の上の AGASA v3 を、1個の Clavis 基板として登録します。チャンネルは 1..16 です。

デーモンは登録をメモリにだけ持ちます。止めると登録も、覚えていたチャンネル値も消えます。プラグインのコードを更新したあとは、デーモンを起動し直し、基板を登録し直します。

## 依存関係

Python 3.10 以上。このパッケージは `clavis` と `pydantic` に依存します。`clavis` は FastAPI、HTTPX、Textual、Typer、Uvicorn を使います。テストには pytest を入れます。

同じディレクトリに、Clavis 本体のチェックアウト `clavis/` が並んでいる前提です。

## インストール

仮想環境が無いときだけ、先に作ります。

```bash
cd /home/oper/clavis-slowcontrol
python3 -m venv venv
```

有効化してから入れます。

```bash
cd /home/oper/clavis-slowcontrol
source venv/bin/activate
python -m pip install -e clavis -e 'clavis-asagi[test]'
```

## 起動

端末を1つ開いたままにする。

```bash
cd /home/oper/clavis-slowcontrol
source venv/bin/activate
clavisd --uds /tmp/clavisd.sock
```

別の端末で、同じ仮想環境とソケットを使う。`script/set.sh` は、有効化した環境の `python` を起動します。

```bash
cd /home/oper/clavis-slowcontrol
source venv/bin/activate
export CLAVIS_UDS=/tmp/clavisd.sock
cd clavis-asagi
```

`CLAVIS_UDS` を付けないと、クライアントは `/run/clavis/clavisd.sock` を見ます。

## 使い方

セレクタは `all`、IP の末尾か全アドレス、検出器名、`検出器-レイヤー`、登録名です。レイヤーは `CDC-1` と書きます。引数なしはエラーです。

### list

台帳は `board_lists.txt` です。1行が1台の AGASA で、列は `IP  DTL  検出器  レイヤー  番号` です。`#` 以降と空行は読み飛ばします。登録名は `{検出器}-{レイヤー}-{番号}` です。同じ IP と DTL の1行目は group 0（`0x00`）、2行目は group 1（`0x20`）です。

デーモンに入っている登録は、次で見ます。TUI では `r` で読み直します。

```bash
clavis boards list
clavis tui
```

### register

台帳の行を、作成、接続、初期値の順で登録します。初期値は `asagi-defaults.txt` のその検出器の欄です。ファームウェアは `firmware_id=19472`、`firmware_version=1.1` です。

```bash
script/set.sh register CDC
script/set.sh register CDC-1
script/set.sh register all
script/set.sh register CDC-1-0
```

通信が3回失敗した1台は、デーモンを止めたまま作り直せます。作り直した値は、その検出器の初期値に戻ります。

```bash
script/set.sh replace SDC-8-0
```

### default

`asagi-defaults.txt` に、検出器ごとの初期値を書きます。`register` はその `[検出器]` を全チャネルへ書きます。

```text
[CDC]
csa-r=2
csa-c=2
pzc-r=4
pzc-c=8
shp-r=2
shp-c=8
thr=-0.015
aout=0
```

抵抗の段は 1..8、容量の段は 1..16 です。`thr` は -1.8..1.8 V です。`aout` が `0` のときは全チャネルオフ、`1`..`16` はそのチャネルだけオンです。

あとから8個の数で同じ項目を書くコマンドは `init` です。順は CSA の抵抗と容量、PZC の抵抗と容量、SHP の抵抗と容量、閾値、アナログ出力のチャネルです。

```bash
script/set.sh init CDC 2 2 4 4 2 8 -0.015 1
```

### set

接続済みのボードへ、台帳の順に送ります。失敗したボードで止まります。短い名前は `csa-r`、`csa-c`、`pzc-r`、`pzc-c`、`shp-r`、`shp-c`、`thr` です。閾値は -1.8 V から 0.0035 V 刻みの最も近い値に直してから送ります。`-0.014` は `-0.015` になります。

```bash
script/set.sh set all thr=-0.015
script/set.sh set E15TC thr=-0.015
script/set.sh set CDC-1 thr=-0.015 csa-r=2
script/set.sh set 200 csa-r=2
script/set.sh set E15TC-1-1 thr=-0.015
script/set.sh set E15TC-1-1 3 thr=-0.015
```

打ったコマンドは `script/set.log` に残ります。デーモンが覚えた値が変わったときだけ、`log/thr.log` のようにパラメータごとのファイルへ追記します。

### aout

アナログ出力は、検出器ごとに1台の1チャネルだけがオンになります。同じ検出器で新しくオンにすると、その検出器でオンだった ASAGI はオフになります。

```bash
script/aout.sh E15TC-1-1 3
script/aout.sh off
```

### testpulse

1. `register` が、全チャネルへその検出器の初期値を書く。
2. `tp_en=on` で、受け付けるチャネルを選ぶ。そのチャネルは CSA 8/2、PZC 8/8、SHP 8/8、threshold -0.099 V になり、それまでの値は覚えておく。
3. 見たいチャネルを `script/aout.sh` でオンにする。
4. `tp_gen=on` で発生させる。既定は周期 1 ms、10000 回です。`set` は発生を始めたら戻るので、同じ端末から `tp_gen=off` で止められます。Ctrl+C で止めるときは `script/set.sh pulse` を使う。
5. `tp_en=off` で、オンにする前の RC と threshold に戻る。

```bash
script/set.sh register CDC
script/set.sh set all tp_en=on
script/aout.sh CDC-1-0 3
script/set.sh set CDC-1-0 testpulse_period_ms=100 testpulse_count=10
script/set.sh set CDC-1 tp_gen=on
script/set.sh pulse CDC-1
script/set.sh set CDC-1 tp_gen=off
script/set.sh set all tp_en=off
```

`tp_gen=on` は、セレクタに入った DTL へ出ます。同じ HUL の別の検出器には出ません。発生中、その検出器は `tp_gen=off` 以外を受け付けません。
