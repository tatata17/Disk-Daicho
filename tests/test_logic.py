#!/usr/bin/env python3
"""画面を出さずに確かめられる部分のテスト。

  python tests/test_logic.py

設定の保存・復元、詳細設定の要約、csv読み取りの引き継ぎ、接続中ディスクの判定、
再記録の差分を確かめる。tkinter が無い環境でも動く(画面は使わない)。
記録データは一時フォルダに作り、手元の disk_daicho.db には触れない。
"""
import os
import queue
import shutil
import sys
import tempfile
import threading
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

try:
    import tkinter  # noqa: F401
except ImportError:  # 画面の部品は使わないので、無ければ代わりを置く
    for name in ("tkinter", "tkinter.filedialog", "tkinter.messagebox",
                 "tkinter.simpledialog", "tkinter.ttk"):
        sys.modules[name] = mock.MagicMock()
    sys.modules["tkinter"].Tk = object

WORK = tempfile.mkdtemp(prefix="disk_daicho_test_")
sys.argv = [os.path.join(WORK, "disk_daicho.pyw")]   # db はこのフォルダに作られる
app = SourceFileLoader("disk_daicho", str(ROOT / "disk_daicho.pyw")).load_module()

PASSED = 0


def check(label, got, want):
    global PASSED
    if got != want:
        raise AssertionError(f"{label}\n  期待: {want!r}\n  実際: {got!r}")
    PASSED += 1


def scan(root, name, folders_only=False, max_depth=None, replace_id=None, read_info=True, read_zip=True):
    q = queue.Queue()
    app.scan_disk(root, name, folders_only, max_depth, replace_id, threading.Event(), q, read_info, read_zip)
    msg = q.get()
    while msg[0] == "progress":
        msg = q.get()
    assert msg[0] == "done", msg
    return msg


def write(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def test_settings():
    conn = app.connect()
    check("初期値", app.load_rec_options(conn),
          {"folders_only": False, "depth_mode": False, "depth": 2, "info_csv": True, "read_zip": True})
    opts = {"folders_only": True, "depth_mode": True, "depth": 5, "info_csv": False, "read_zip": False}
    app.save_rec_options(conn, opts)
    conn.close()
    conn = app.connect()   # 起動し直したのと同じ
    check("保存した値が戻る", app.load_rec_options(conn), opts)
    with conn:
        conn.execute("UPDATE settings SET value='abc' WHERE key='rec_depth'")
    check("壊れた階層数は初期値", app.load_rec_options(conn)["depth"], 2)
    app.save_rec_options(conn, {"folders_only": False, "depth_mode": False, "depth": 2, "info_csv": True,
                                "read_zip": True})
    conn.close()


def test_summary():
    check("初期値の要約", app.rec_summary(False, False, 2, True),
          ("フォルダ＋ファイル / 全階層 / csv読取ON / zip読取ON", True))
    check("フォルダのみは要約から分かる", app.rec_summary(True, False, 2, True),
          ("フォルダのみ / 全階層 / csv読取ON / zip読取ON", False))
    check("階層指定とcsvOFF", app.rec_summary(False, True, 3, False),
          ("フォルダ＋ファイル / 3階層まで / csv読取OFF / zip読取ON", False))
    check("zipを読まない設定は要約から分かる", app.rec_summary(False, False, 2, True, False),
          ("フォルダ＋ファイル / 全階層 / csv読取ON / zip読取OFF", False))


def sidecar(path, title):
    with open(path, "w", encoding="utf-16", newline="") as f:
        f.write(f"00001.m2ts\t{title}\t2026/11/01\t19:00:00\tテスト放送\t内容\r\n")


def test_info_csv_inherit():
    root = os.path.join(WORK, "diskA")
    write(os.path.join(root, "rec", "番組A.mkv"))
    sidecar(os.path.join(root, "rec", "番組A.csv"), "番組A")
    conn = app.connect()

    d1 = scan(root, "A", read_info=True)[1]
    check("ONで記録 → 保存値ON", (app.disk_info_csv(conn, d1), app.info_csv_source(conn, d1)), (True, "saved"))
    check("番組情報が入る", conn.execute("SELECT COUNT(*) FROM programs WHERE disk_id=?", (d1,)).fetchone()[0], 1)

    d2 = scan(root, "A", replace_id=d1, read_info=False)[1]
    check("OFFで更新 → 保存値OFF", (app.disk_info_csv(conn, d2), app.info_csv_source(conn, d2)), (False, "saved"))
    check("古いディスクの保存値は消える",
          conn.execute("SELECT COUNT(*) FROM settings WHERE key=?", (f"info_csv_{d1}",)).fetchone()[0], 0)

    # ワンクリック更新と同じ呼び方: 前回の値(OFF)を引き継ぐ
    d3 = scan(root, "A", replace_id=d2, read_info=app.disk_info_csv(conn, d2))[1]
    check("OFFを引き継ぐ", app.disk_info_csv(conn, d3), False)

    # 旧記録(保存値なし): 番組情報があれば ON と推定
    d4 = scan(root, "A", replace_id=d3, read_info=True)[1]
    with conn:
        conn.execute("DELETE FROM settings WHERE key=?", (f"info_csv_{d4}",))
    check("旧記録・番組情報あり", (app.disk_info_csv(conn, d4), app.info_csv_source(conn, d4)), (True, "programs"))
    d5 = scan(root, "A", replace_id=d4, read_info=app.disk_info_csv(conn, d4))[1]
    check("推定ONで更新しても番組情報が残る",
          conn.execute("SELECT COUNT(*) FROM programs WHERE disk_id=?", (d5,)).fetchone()[0], 1)

    # 旧記録(保存値なし)で番組情報も無い: 既定(ON)
    other = os.path.join(WORK, "diskPlain")
    write(os.path.join(other, "a.txt"))
    d6 = scan(other, "Plain")[1]
    with conn:
        conn.execute("DELETE FROM settings WHERE key=?", (f"info_csv_{d6}",))
    check("旧記録・番組情報なし", (app.disk_info_csv(conn, d6), app.info_csv_source(conn, d6)), (True, "default"))
    conn.close()


def test_connected_records():
    conn = app.connect()
    with conn:
        for table in ("disks", "entries", "programs", "notes"):   # 前のテストの記録を片づける
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM settings WHERE key LIKE 'info_csv_%'")
        rows = [  # name, source(記録時のパス), serial, subpath(小文字), recorded_at, sort_order
            ("動画保管01", "E:\\", 111, "", 100.0, 2),
            ("録画フォルダ", "E:\\Rec\\Anime", 111, "rec\\anime", 200.0, 1),
            ("外したHDD", "F:\\", 222, "", 300.0, 3),
            ("消えたフォルダ", "E:\\Old", 111, "old", 400.0, 4),
            ("動画保管01の古い記録", "D:\\", 111, "", 50.0, 5),
            ("番号なしの旧記録", "E:\\", None, "", 500.0, 6),
        ]
        conn.executemany("INSERT INTO disks(name,source,serial,subpath,recorded_at,sort_order) "
                         "VALUES(?,?,?,?,?,?)", rows)
    # 今は G: に繋がっている(記録したときは E: だった)
    drives = [("G:  TEST", "G:\\", "TEST", 111), ("C:  OS", "C:\\", "OS", 999)]
    exists = {"G:\\", "G:\\Rec\\Anime"}
    got = app.connected_records(conn, drives, isdir=lambda p: p in exists)
    check("今のドライブ文字で組み立て、実在するものだけ・並び順どおり",
          [(name, path) for _id, name, path, _t in got],
          [("録画フォルダ", "G:\\Rec\\Anime"), ("動画保管01", "G:\\")])
    check("繋がっていなければ空", app.connected_records(conn, [("C:", "C:\\", "", 999)]), [])
    check("シリアル番号が取れない環境では空", app.connected_records(conn, [("X", "/mnt/x", "", None)]), [])
    with conn:
        conn.execute("DELETE FROM disks")
    conn.close()


def test_diff():
    root = os.path.join(WORK, "diskD")
    write(os.path.join(root, "a.bin"), b"1" * 100)
    write(os.path.join(root, "sub", "b.bin"), b"2" * 200)
    write(os.path.join(root, "sub", "c.bin"), b"3" * 300)
    first = scan(root, "D")
    check("初回の記録に差分は無い", first[6], None)

    write(os.path.join(root, "sub", "new.bin"), b"4" * 1000)       # 追加
    r = scan(root, "D", replace_id=first[1])
    check("ファイル追加", r[6], (1, 0, 0, 1000, False))
    check("追加の文", app.fmt_diff(r[6]), "新規 1件 / 削除 0件 / サイズ変化 0件 / 合計 +1000 B")

    os.remove(os.path.join(root, "a.bin"))                         # 削除
    r2 = scan(root, "D", replace_id=r[1])
    check("ファイル削除", r2[6], (0, 1, 0, -100, False))

    write(os.path.join(root, "sub", "b.bin"), b"2" * 250)          # サイズ変化
    write(os.path.join(root, "sub2", "d.bin"), b"5" * 10)          # 新しいフォルダに追加
    os.remove(os.path.join(root, "sub", "c.bin"))
    r3 = scan(root, "D", replace_id=r2[1])
    check("追加・削除・サイズ変化が同時", r3[6], (1, 1, 1, 50 + 10 - 300, False))

    r4 = scan(root, "D", replace_id=r3[1])
    check("変化なし", r4[6], (0, 0, 0, 0, False))
    check("変化なしの文", app.fmt_diff(r4[6]), "前回の記録からファイルの変化はありません (合計 ±0)")

    # フォルダのみの記録は、フォルダで比べる
    f1 = scan(root, "Dfolders", folders_only=True)
    os.makedirs(os.path.join(root, "sub3"))
    shutil.rmtree(os.path.join(root, "sub2"))
    f2 = scan(root, "Dfolders", folders_only=True, replace_id=f1[1])
    check("フォルダのみ: フォルダで比較", f2[6], (1, 1, 0, -10, True))

    conn = app.connect()
    check("古い記録は残らない",
          conn.execute("SELECT COUNT(*) FROM disks WHERE name='D'").fetchone()[0], 1)
    conn.close()


def test_same_name_labels():
    check("シリアルの表示形式", app.fmt_serial(0xA3F29B1C), "A3F2-9B1C")
    check("先頭のゼロを落とさない", app.fmt_serial(0x00012ABC), "0001-2ABC")
    check("None は空文字", app.fmt_serial(None), "")
    check("0 は空文字", app.fmt_serial(0), "")

    check("記録時のつづりで出す", app.recorded_subpath("E:\\Rec\\Anime", "rec\\anime"), "Rec\\Anime")
    check("ドライブ直下の記録は空", app.recorded_subpath("E:\\", ""), "")
    check("食い違うときは保存値", app.recorded_subpath("E:\\Other", "rec\\anime"), "rec\\anime")

    rows = [  # 名前, シリアル, subpath, source
        ("動画保管01", 0xA3F29B1C, "", "E:\\"),
        ("音楽HDD", 0x11112222, "", "F:\\"),
        ("作業用", 0xA3F29B1C, "rec\\anime", "E:\\Rec\\Anime"),
    ]
    check("重複が無ければ従来どおり", app.disk_labels(rows), ["動画保管01", "音楽HDD", "作業用"])
    rows += [
        ("動画保管01", 0x5555AAAA, "", "G:\\"),                    # 別のディスクが同名
        ("作業用", 0xA3F29B1C, "rec\\drama", "E:\\Rec\\Drama"),      # 同じボリュームの別フォルダが同名
        ("旧記録", None, "", "H:\\"), ("旧記録", None, "old\\x", "H:\\Old\\X"),
    ]
    check("同名のときだけ見分けを添える", app.disk_labels(rows), [
        "動画保管01 (A3F2-9B1C)", "音楽HDD", "作業用 (A3F2-9B1C / Rec\\Anime)",
        "動画保管01 (5555-AAAA)", "作業用 (A3F2-9B1C / Rec\\Drama)",
        "旧記録", "旧記録 (Old\\X)"])
    check("片方を消すと添え表示も消える", app.disk_labels(rows[1:3] + rows[3:4]),
          ["音楽HDD", "作業用", "動画保管01"])


def test_name_clash_message():
    msg = app.name_clash_message("動画保管01", (0xA3F29B1C, 2 * 1024 ** 4, 0, "E:\\"),
                                 ("G:\\", 0x5555AAAA, "NEWHDD", 4 * 1024 ** 4), others=0)
    for part in ("シリアル番号が違うため、別のディスクと思われます。",
                 "【既存の記録】", "シリアル: A3F2-9B1C", "容量: 2.00 TB", "記録元: E:\\",
                 "【今回のディスク】", "場所: G:\\", "シリアル: 5555-AAAA", "ラベル: NEWHDD", "容量: 4.00 TB"):
        check(f"確認文に「{part}」がある", part in msg, True)
    check("ほかの同名が無ければ注記なし", "ほかに" in msg, False)
    check("「はい・いいえ」の説明は入れない(ボタンで選ぶため)", "はい:" in msg or "いいえ:" in msg, False)
    same_vol = app.name_clash_message("作業用", (0xA3F29B1C, 2 * 1024 ** 4, 0, "E:\\Rec\\Anime"),
                                      ("E:\\Rec\\Drama", 0xA3F29B1C, "HDD", 2 * 1024 ** 4))
    check("同じボリュームの別フォルダでは「シリアル番号が違う」と言わない",
          ("シリアル番号が違う" in same_vol, "同じディスク(ボリューム)の中の、別の場所" in same_vol), (False, True))
    check("同じボリュームでも、両方の場所が分かる", "記録元: E:\\Rec\\Anime" in same_vol and "場所: E:\\Rec\\Drama" in same_vol, True)
    old = app.name_clash_message("X", (None, None, None, ""), ("G:\\", 1, "", None), others=2)
    check("シリアル不明の旧記録では言い切らない", "確かめられません" in old and "別のディスクと思われます" not in old, True)
    check("ほかの同名の件数を知らせる", "ほかに 2 件" in old, True)


def test_hidden_export():
    root = os.path.join(WORK, "diskH")
    write(os.path.join(root, "公開", "a.mkv"), b"1" * 100)
    write(os.path.join(root, "公開", "ひみつ", "x.mkv"), b"2" * 1000)
    write(os.path.join(root, "公開", "ひみつ", "深い", "y.mkv"), b"3" * 2000)
    write(os.path.join(root, "公開", "b.txt"), b"4" * 10)
    write(os.path.join(root, "はずかしい.iso"), b"5" * 500)
    write(os.path.join(root, "ひみつでない", "z.mkv"), b"6" * 7)
    did = scan(root, "H")[1]
    conn = app.connect()

    def mark(path):
        eid, parent = None, 0
        for part in path.split("\\"):
            eid = parent = conn.execute("SELECT id FROM entries WHERE disk_id=? AND parent_id=? AND name=?",
                                        (did, parent, part)).fetchone()[0]
        with conn:
            conn.execute("INSERT INTO hidden(disk_id,path,entry_id) VALUES(?,?,?)", (did, path, eid))

    def export(hide=True):
        stats = {}
        rows = list(app.export_rows(conn, did, "H", hide, stats))
        return {r[1]: r[4] for r in rows}, stats.get("skipped", 0)

    everything, _ = export()
    check("設定が無ければ全部出る", len(everything), 10)
    check("フォルダの合計(隠す前)", (everything["公開"], everything["公開\\ひみつ"]), (3110, 3000))

    mark("公開\\ひみつ")           # フォルダ(中身ごと)
    mark("公開\\ひみつ\\深い")     # その中をさらに設定しても、二重に引かない
    mark("はずかしい.iso")         # ファイル
    got, skipped = export()
    check("隠したフォルダ・その中身・隠したファイルが出ない", sorted(got),
          ["ひみつでない", "ひみつでない\\z.mkv", "公開", "公開\\a.mkv", "公開\\b.txt"])
    check("名前が似ているだけのフォルダは出る", "ひみつでない" in got, True)
    check("除いた行数", skipped, 5)
    check("上のフォルダの合計から、隠した分を引く", got["公開"], 110)
    check("どの行にも隠した名前が残らない", [p for p in got if "ひみつ\\" in p or p.endswith("ひみつ") or "はずかしい" in p], [])
    full, skipped_full = export(hide=False)
    check("「全部書き出す」なら今までどおり", (len(full), skipped_full, full["公開"]), (10, 0, 3110))

    # 記録し直しても、同じ場所に付いたまま
    write(os.path.join(root, "公開", "ひみつ", "新しい.mkv"), b"7" * 50)
    r = scan(root, "H", replace_id=did)
    did = r[1]
    check("記録し直しても設定は残る(見つからないもの無し)", r[7], [])
    got, _ = export()
    check("あとから足したファイルも隠れる", sorted(got),
          ["ひみつでない", "ひみつでない\\z.mkv", "公開", "公開\\a.mkv", "公開\\b.txt"])
    check("合計も引き直される", got["公開"], 110)

    # フォルダの名前を変えると、設定の場所が見つからなくなる → 知らせる
    os.rename(os.path.join(root, "公開", "ひみつ"), os.path.join(root, "公開", "改名した"))
    r = scan(root, "H", replace_id=did)
    did = r[1]
    check("名前を変えたら、見つからない設定として返す", sorted(r[7]), ["公開\\ひみつ", "公開\\ひみつ\\深い"])
    marks = app.hidden_marks(conn, [did])
    check("設定は消さずに残す(見つからない印つき)",
          [(p, e is not None) for _d, p, e in marks],
          [("はずかしい.iso", True), ("公開\\ひみつ", False), ("公開\\ひみつ\\深い", False)])
    r = scan(root, "H", replace_id=did)
    check("同じ知らせを繰り返さない", r[7], [])
    os.rename(os.path.join(root, "公開", "改名した"), os.path.join(root, "公開", "ひみつ"))
    r = scan(root, "H", replace_id=r[1])
    got = {row[1] for row in app.export_rows(conn, r[1], "H", True)}
    check("元の名前に戻せば、また隠れる", any("ひみつ\\" in p for p in got), False)
    conn.close()


def make_zip(path, names, sjis=False):
    """テスト用の zip を作る。sjis=True なら、古いWindowsのように Shift_JIS の名前(UTF-8の印なし)で書く"""
    import zipfile
    os.makedirs(os.path.dirname(path), exist_ok=True)
    orig = zipfile.ZipInfo._encodeFilenameFlags
    if sjis:
        zipfile.ZipInfo._encodeFilenameFlags = lambda self: (self.filename.encode("cp932"), self.flag_bits & ~0x800)
    try:
        with zipfile.ZipFile(path, "w") as z:
            for name, data in names:
                z.writestr(zipfile.ZipInfo(name, date_time=(2026, 11, 1, 12, 0, 0)), data)
    finally:
        zipfile.ZipInfo._encodeFilenameFlags = orig


def test_zip_contents():
    root = os.path.join(WORK, "diskZ")
    zp = os.path.join(root, "保管", "まとめ.zip")
    make_zip(zp, [("docs/readme.txt", b"a" * 10), ("docs/sub/写真.jpg", b"b" * 200), ("top.mkv", b"c" * 3000),
                  ("empty/", b"")])
    listing = app.zip_listing(zp)
    check("zipの中身(親が先・途中のフォルダを補う・フォルダは中の合計)",
          [(p, d, sz) for p, d, sz, _t in listing],
          [(("docs",), True, 210), (("empty",), True, 0), (("top.mkv",), False, 3000),
           (("docs", "readme.txt"), False, 10), (("docs", "sub"), True, 200),
           (("docs", "sub", "写真.jpg"), False, 200)])
    check("更新日時も読む", listing[2][3] is not None, True)
    old = os.path.join(root, "古い.zip")
    make_zip(old, [("表紙\\ソフト一覧.txt", b"x"), ("能力/予定表.txt", b"y")], sjis=True)
    check("Shift_JISの名前(「表」「ソ」「能」など)が壊れない、\\区切りも分ける",
          [p for p, d, _s, _t in app.zip_listing(old) if not d],
          [("能力", "予定表.txt"), ("表紙", "ソフト一覧.txt")])
    write(os.path.join(root, "壊れた.zip"), b"this is not a zip")
    check("壊れたzipは読まずに済ませる", app.zip_listing(os.path.join(root, "壊れた.zip")), None)
    before = open(zp, "rb").read()

    r = scan(root, "Z")
    did = r[1]
    conn = app.connect()
    check("記録できたzip 2個、読めなかったzip 1個(壊れた.zip)、一部のみは無し。初回なので知らせる",
          r[8], (2, [], ["壊れた.zip"], True))
    zip_size = os.path.getsize(zp)
    used = conn.execute("SELECT n_files,n_dirs,used FROM disks WHERE id=?", (did,)).fetchone()
    check("件数と合計に、zipの中身は入れない", used,
          (3, 1, zip_size + os.path.getsize(old) + len(b"this is not a zip")))
    check("zipには何も書き込まない", open(zp, "rb").read() == before, True)

    def path_of(eid):
        parts = []
        while eid:
            pid, name = conn.execute("SELECT parent_id,name FROM entries WHERE id=?", (eid,)).fetchone()
            parts.append(name)
            eid = pid
        return "\\".join(reversed(parts))

    hit = conn.execute("SELECT id FROM entries WHERE disk_id=? AND name LIKE '%写真%'", (did,)).fetchall()
    check("中のファイル名で見つかり、場所がzipの中と分かる", [path_of(h[0]) for h in hit],
          ["保管\\まとめ.zip\\docs\\sub\\写真.jpg"])
    rows = {row[1]: (row[2], row[4]) for row in app.export_rows(conn, did, "Z", True)}
    check("CSVに中身が出る", rows["保管\\まとめ.zip\\docs\\readme.txt"], ("ファイル", 10))
    check("CSVのzip自体はファイルのまま", rows["保管\\まとめ.zip"], ("ファイル", zip_size))

    # 差分: zipの中身は数えない
    make_zip(zp, [("docs/readme.txt", b"a" * 10), ("新しい.txt", b"n" * 5)])
    r2 = scan(root, "Z", replace_id=did)
    check("zipを作り直しても、差分は「zip 1件のサイズ変化」だけ", r2[6][:3], (0, 0, 1))
    did = r2[1]

    # 隠す設定: zipごと隠すと中身も出ない
    eid = conn.execute("SELECT id FROM entries WHERE disk_id=? AND name='まとめ.zip'", (did,)).fetchone()[0]
    with conn:
        conn.execute("INSERT INTO hidden(disk_id,path,entry_id) VALUES(?,?,?)", (did, "保管\\まとめ.zip", eid))
    got = [row[1] for row in app.export_rows(conn, did, "Z", True)]
    check("zipを隠すと、中身ごと出ない", [p for p in got if "まとめ.zip" in p], [])

    # 読まない設定・階層の制限・引き継ぎ
    r3 = scan(root, "Z", replace_id=did, read_zip=False)
    check("読まない設定なら中身は記録しない",
          (r3[8], conn.execute("SELECT COUNT(*) FROM entries WHERE disk_id=?", (r3[1],)).fetchone()[0]),
          ((0, [], [], False), 4))
    check("読まない設定を引き継ぐ", app.disk_read_zip(conn, r3[1]), False)
    r4 = scan(root, "Z", replace_id=r3[1], max_depth=1)
    check("階層の上限より深いzipは読まない(直下のzipも、中身は次の階層なので読まない)", r4[8][0], 0)
    r5 = scan(root, "Z", replace_id=r4[1], max_depth=2)
    check("上限が2階層なら、直下のzipの中身までは読む", r5[8][0], 1)
    with conn:
        conn.execute("DELETE FROM settings WHERE key=?", (f"zip_{r5[1]}",))
    check("保存値の無い旧記録は「読む」", app.disk_read_zip(conn, r5[1]), True)
    conn.close()


def test_zip_states():
    """zip の中身を「すべて記録・一部のみ・読めなかった・空」に正しく分けること"""
    import zipfile
    root = os.path.join(WORK, "diskZS")
    make_zip(os.path.join(root, "ふつう.zip"), [("a.txt", b"1"), ("b.txt", b"2")])
    make_zip(os.path.join(root, "sub", "多い.zip"), [(f"f{i:02d}.txt", b"x") for i in range(7)])
    make_zip(os.path.join(root, "ちょうど.zip"), [(f"g{i}.txt", b"x") for i in range(5)])
    os.makedirs(os.path.join(root, "sub"), exist_ok=True)
    with zipfile.ZipFile(os.path.join(root, "空.zip"), "w"):
        pass
    write(os.path.join(root, "sub", "壊れた.zip"), b"PK\x03\x04 broken")
    write(os.path.join(root, "名前だけ.zip"), b"")
    write(os.path.join(root, "ただの.txt"), b"t")

    saved = app.ZIP_MAX_ENTRIES
    app.ZIP_MAX_ENTRIES = 5   # テストでは上限を5件にする
    try:
        info = {}
        listing = app.zip_listing(os.path.join(root, "sub", "多い.zip"), info=info)
        check("上限を超えた分は読まず、全部で何件あったかは分かる", (len(listing), info["total"]), (5, 7))

        def state(*parts):
            return app.zip_rows(os.path.join(root, *parts), 1, 1, 100)[2]
        check("すべて記録", state("ふつう.zip"), "ok")
        check("上限ちょうどは「すべて記録」", state("ちょうど.zip"), "ok")
        check("上限を超えたら「一部のみ」", state("sub", "多い.zip"), "partial")
        check("壊れたzipは「読めなかった」", state("sub", "壊れた.zip"), "failed")
        check("0バイトのzipも「読めなかった」", state("名前だけ.zip"), "failed")
        check("中身が無いzipは「空」(失敗ではない)", state("空.zip"), "empty")

        r = scan(root, "ZS")
        ok, partial, failed, news = r[8]
        sub = "sub" + os.sep
        check("記録の集計: すべて記録 2個", ok, 2)
        check("記録の集計: 一部のみ(ディスク内のパス)", partial, [sub + "多い.zip"])
        check("記録の集計: 読めなかった(空のzipは入らない)", sorted(failed), sorted(["名前だけ.zip", sub + "壊れた.zip"]))
        check("初回は知らせる", news, True)
        conn = app.connect()
        n = conn.execute("SELECT COUNT(*) FROM entries e JOIN entries z ON z.id=e.parent_id "
                         "WHERE z.disk_id=? AND z.name='多い.zip'", (r[1],)).fetchone()[0]
        check("一部のみのzipは、上限の件数まで記録されている", n, 5)
        check("読めなかったzipも、ファイルとしては記録されている",
              conn.execute("SELECT COUNT(*) FROM entries WHERE disk_id=? AND name='壊れた.zip'", (r[1],)).fetchone()[0], 1)

        r2 = scan(root, "ZS", replace_id=r[1])
        check("同じ顔ぶれなら、次は知らせない(集計は毎回出す)", (r2[8][0], len(r2[8][1]), len(r2[8][2]), r2[8][3]),
              (2, 1, 2, False))
        write(os.path.join(root, "新しく壊れた.zip"), b"zzz")
        r3 = scan(root, "ZS", replace_id=r2[1])
        check("顔ぶれが変わったら、また知らせる", (len(r3[8][2]), r3[8][3]), (3, True))
        for name in ("新しく壊れた.zip", "名前だけ.zip"):
            os.remove(os.path.join(root, name))
        os.remove(os.path.join(root, "sub", "壊れた.zip"))
        os.remove(os.path.join(root, "sub", "多い.zip"))
        r4 = scan(root, "ZS", replace_id=r3[1])
        check("問題のzipが無くなれば、知らせない", r4[8], (2, [], [], False))
        check("控えも残さない", conn.execute("SELECT COUNT(*) FROM settings WHERE key IN (?,?)",
                                           (f"zipwarn_{r4[1]}", f"zipwarn_{r3[1]}")).fetchone()[0], 0)
        r5 = scan(root, "ZS", replace_id=r4[1], read_zip=False)
        check("読まない設定のzipは、失敗に数えない", r5[8], (0, [], [], False))
        conn.close()
    finally:
        app.ZIP_MAX_ENTRIES = saved
    check("上限そのものは 20,000 件のまま", app.ZIP_MAX_ENTRIES, 20000)


def test_export_by_type():
    check("拡張子の入力を読む", app.parse_ext_list("nfo, .URL　*.txt;; "), {"nfo", "url", "txt"})
    allow, label = app.make_ext_filter(app.EXPORT_CATEGORIES, True)
    check("全部選べば絞り込みなし", (allow, label), (None, "すべての種類"))
    allow, label = app.make_ext_filter(["音声", "動画"], False, {"nfo", "mkv"})
    check("説明の文(並びは画面の順、追加は種類に無いものだけ)", label, "動画・音声・追加(nfo)")
    check("判定", [allow(x) for x in ("mkv", "MP3", "nfo", "txt", "", "xyz")],
          [True, True, True, False, False, False])
    allow, _ = app.make_ext_filter([], True)
    check("「その他」は、どの種類にも無い拡張子と拡張子なし", [allow(x) for x in ("xyz", "", "mkv", "txt")],
          [True, True, False, False])

    root = os.path.join(WORK, "diskT")
    write(os.path.join(root, "録画", "番組A.mkv"), b"v" * 1000)
    sidecar(os.path.join(root, "録画", "番組A.csv"), "番組A")
    write(os.path.join(root, "録画", "メモ.txt"), b"t" * 10)
    write(os.path.join(root, "録画", "深い", "b.mp4"), b"v" * 300)
    write(os.path.join(root, "書類", "a.pdf"), b"p" * 50)
    write(os.path.join(root, "書類", "一覧.csv"), b"x,y\n")          # 動画に紐づかない、ただのcsv
    write(os.path.join(root, "空っぽ", "readme"), b"r" * 5)           # 拡張子なし
    write(os.path.join(root, "曲.flac"), b"a" * 70)
    make_zip(os.path.join(root, "まとめ.zip"), [("中の動画.mkv", b"z" * 400), ("docs/説明.txt", b"d" * 20)])
    make_zip(os.path.join(root, "書類だけ.zip"), [("x.txt", b"d")])
    did = scan(root, "T")[1]
    conn = app.connect()
    zip_size = os.path.getsize(os.path.join(root, "まとめ.zip"))

    def export(cats, others=False, extras=(), hide=True):
        allow, _ = app.make_ext_filter(cats, others, set(extras))
        stats = {}
        rows = list(app.export_rows(conn, did, "T", hide, stats, allow))
        return {r[1]: r for r in rows}, stats["skipped"]

    full, _ = export(app.EXPORT_CATEGORIES, True)
    got, skipped = export(["動画"])
    check("動画だけ: 動画と、それが入っているフォルダ・zip だけ出る", sorted(got),
          sorted(["録画", "録画\\番組A.mkv", "録画\\深い", "録画\\深い\\b.mp4",
                  "まとめ.zip", "まとめ.zip\\中の動画.mkv"]))
    check("除いた行数", skipped, len(full) - 6)
    check("番組情報は動画の行にそのまま残る", got["録画\\番組A.mkv"][7:11],
          ["番組A", "2026/11/01", "19:00:00", "テスト放送"])
    check("フォルダの合計は、書き出すファイルの合計", (got["録画"][4], got["録画\\深い"][4]), (1300, 300))
    check("入れ物として出すzipは、zipそのものの大きさ", got["まとめ.zip"][4], zip_size)
    check("絞り込みなしなら、今までどおり全部(フォルダの合計も元のまま)",
          (len(full), full["録画"][4] > 1310, "書類\\一覧.csv" in full, "空っぽ" in full), (len(full), True, True, True))
    check("絞り込みなしは、引数を渡さないときと同じ結果",
          [r[:5] for r in full.values()], [r[:5] for r in app.export_rows(conn, did, "T", True)])

    got, _ = export(["文書"])
    check("文書だけ: 動画に紐づかないcsvは文書として出る。動画に紐づくcsvは行として無い(動画の番組情報になっている)",
          sorted(got), sorted(["録画", "録画\\メモ.txt", "書類", "書類\\a.pdf", "書類\\一覧.csv",
                               "まとめ.zip", "まとめ.zip\\docs", "まとめ.zip\\docs\\説明.txt",
                               "書類だけ.zip", "書類だけ.zip\\x.txt"]))
    check("zipの中のフォルダの合計も、書き出す分だけ", got["まとめ.zip\\docs"][4], 20)
    got, _ = export(["圧縮"])
    check("圧縮だけ: zip自体だけ(中身は当てはまらないので出ない)", sorted(got), sorted(["まとめ.zip", "書類だけ.zip"]))
    got, _ = export(["圧縮", "動画"])
    check("圧縮と動画: zipは1回だけ数える", "まとめ.zip\\中の動画.mkv" in got and len([p for p in got if p == "まとめ.zip"]) == 1, True)
    got, _ = export([], others=True)
    check("その他だけ: 拡張子なしのファイル", sorted(got), sorted(["空っぽ", "空っぽ\\readme"]))
    got, _ = export([], extras={"flac", "pdf"})
    check("追加の拡張子だけ", sorted(got), sorted(["書類", "書類\\a.pdf", "曲.flac"]))
    got, _ = export(["字幕・台本"])
    check("当てはまるものが無ければ0行", got, {})

    # 「CSVで隠す」と一緒に使う
    eid = conn.execute("SELECT id FROM entries WHERE disk_id=? AND name='深い'", (did,)).fetchone()[0]
    with conn:
        conn.execute("INSERT INTO hidden(disk_id,path,entry_id) VALUES(?,?,?)", (did, "録画\\深い", eid))
    got, _ = export(["動画"])
    check("隠す設定と併用: 隠したフォルダは出ず、合計にも入らない",
          ("録画\\深い" in got, "録画\\深い\\b.mp4" in got, got["録画"][4]), (False, False, 1000))
    got, _ = export(["動画"], hide=False)
    check("「全部書き出す」を選べば、隠したものも種類で絞って出る", got["録画"][4], 1300)

    # フォルダのみの記録では、ファイルが無いので何も出ない
    fo = scan(root, "Tf", folders_only=True)[1]
    allow, _ = app.make_ext_filter(["動画"])
    check("フォルダのみの記録を種類で絞ると0行", list(app.export_rows(conn, fo, "Tf", True, None, allow)), [])
    conn.close()


EVENT_225 = """<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System>
<Provider Name='Microsoft-Windows-Kernel-PnP' Guid='{9c205a39-1250-487d-abd7-e831c6290539}'/><EventID>225</EventID>
<Level>3</Level><TimeCreated SystemTime='2026-12-06T17:40:00.0000000Z'/><Channel>System</Channel></System>
<EventData><Data Name='ProcessId'>%d</Data><Data Name='DeviceInstanceLength'>46</Data>
<Data Name='DeviceInstance'>USB\\VID_1234&amp;PID_5678\\0123456789AB</Data><Data Name='ProcessNameLength'>58</Data>
<Data Name='ProcessName'>%s</Data></EventData></Event>"""


def test_eject():
    check("ドライブ文字", [app.drive_letter_of(x) for x in ("e:\\", "G:\\Rec\\Anime", "/mnt/x", "", "\\\\srv\\share")],
          ["E", "G", "", "", ""])
    check("取り出しの命令は、指定したドライブだけを対象にする", "ParseName('G:')" in app.eject_script("G") and "Eject" in app.eject_script("G"), True)

    one = EVENT_225 % (1234, "\\Device\\HarddiskVolume3\\Program Files\\Player\\player.exe")
    two = one + EVENT_225 % (4, "System") + one
    check("止めたソフトを読み取る", app.parse_removal_events(one),
          [("\\Device\\HarddiskVolume3\\Program Files\\Player\\player.exe", 1234)])
    check("複数あれば全部、同じものは1つに", [(app.ntpath.basename(n), p) for n, p in app.parse_removal_events(two)],
          [("player.exe", 1234), ("System", 4)])
    check("記録が無ければ空", app.parse_removal_events(""), [])
    check("別の種類の記録は無視する", app.parse_removal_events(one.replace("Kernel-PnP", "Disk")), [])
    unnamed = one.replace(" Name='ProcessId'", "").replace(" Name='ProcessName'", "")
    check("項目名が無い形でも、実行ファイルと番号を拾う", [(app.ntpath.basename(n), p) for n, p in app.parse_removal_events(unnamed)],
          [("player.exe", 1234)])

    check("ふつうのソフトの説明", app.describe_blocker("\\Device\\HarddiskVolume3\\x\\player.exe", 1234).split("\n")[0],
          "player.exe  (プロセス番号 1234)")
    check("エクスプローラーは、ウィンドウを閉じる案内", "エクスプローラー" in app.describe_blocker("C:\\Windows\\explorer.exe", 50), True)
    check("Windows自身は、待つ案内", "Windows 自身" in app.describe_blocker("System", 4), True)
    check("このソフト自身", "ディスク台帳" in app.describe_blocker("C:\\Py\\pythonw.exe", 77, own_pid=77), True)

    def fake(present_after, events="", out="DONE", fail=False, info=None, suspects="[]"):
        """取り出しのまねをする。present_after: 取り出しのあとドライブが見えるか"""
        state = {"now": 1000.0, "ran": [], "ejected": False}

        def run(script):
            state["ran"].append(script)
            if fail:
                raise OSError("no powershell")
            if "InvokeVerb" in script:
                state["ejected"] = True
                return out
            if "Win32_DiskDrive" in script:
                return app.json.dumps(info or {"type": 3, "iface": "", "pnp": "", "model": ""})
            if "Win32_Process" in script:
                return suspects
            return events

        def exists(path):
            return present_after if state["ejected"] else True

        def sleep(sec):
            state["now"] += sec

        return state, dict(run=run, exists=exists, sleep=sleep, clock=lambda: state["now"], native={})

    def ran(st, mark):
        return [x for x in st["ran"] if mark in x]

    st, kw = fake(present_after=False)
    r = app.eject_drive("G:\\", **kw)
    check("取り出せた", r["ok"], True)
    check("取り出せたときは、止めたソフトを調べに行かない", (len(ran(st, "Id=225")), len(ran(st, "Win32_Process"))), (0, 0))
    st, kw = fake(present_after=True, events=one)
    r = app.eject_drive("G:\\Rec\\Anime", **kw)
    check("取り出せず、止めたソフトが分かる", (r["ok"], [(app.ntpath.basename(n), p) for n, p in r["blockers"]]),
          (False, [("player.exe", 1234)]))
    check("フォルダで記録したものも、ドライブごと取り出す", "ParseName('G:')" in ran(st, "InvokeVerb")[0], True)
    check("決めた時間だけ待ってから調べる", st["now"] - 1000.0 >= app.EJECT_WAIT_SEC, True)
    st, kw = fake(present_after=True)
    r = app.eject_drive("G:\\", **kw)
    check("取り出せず、ソフトは分からない", (r["ok"], r["blockers"], r["suspects"]), (False, [], []))
    check("何をしたかの記録が残る", any("エクスプローラーの取り出し: DONE" in x for x in r["log"])
          and any("取り出せていない" in x for x in r["log"]) and any("ID 225" in x for x in r["log"]), True)
    st, kw = fake(present_after=True, fail=True)
    r = app.eject_drive("G:\\", **kw)
    check("PowerShellを動かせないとき", (r["ok"], "実行できませんでした" in r["error"]), (False, True))
    st, kw = fake(present_after=True, out="ERROR アクセスが拒否されました")
    check("取り出しでエラー", app.eject_drive("G:\\", **kw)["error"], "取り出しを実行できませんでした。アクセスが拒否されました")
    check("ドライブ文字が無いパスは何もしない", app.eject_drive("/mnt/x", **fake(True)[1])["ok"], False)

    # 使っていそうなソフト(心当たり)
    sus = app.json.dumps([{"name": "vlc.exe", "pid": 4321, "why": "cmd", "path": ""},
                          {"name": "tool.exe", "pid": 77, "why": "exe", "path": ""},
                          {"name": "pythonw.exe", "pid": 999, "why": "cmd", "path": ""},
                          {"name": "explorer.exe", "pid": 0, "why": "window", "path": "G:\\録画"}])
    check("心当たりを読み取る(自分自身は除く)", app.parse_suspects(sus, own_pid=999),
          [("vlc.exe", 4321, "cmd", ""), ("tool.exe", 77, "exe", ""), ("explorer.exe", 0, "window", "G:\\録画")])
    check("1件だけ(配列でない形)でも読める", app.parse_suspects('{"name":"a.exe","pid":5,"why":"exe"}'), [("a.exe", 5, "exe", "")])
    check("空や壊れた出力は空", (app.parse_suspects(""), app.parse_suspects("xx [oops"), app.parse_suspects("[]")), ([], [], []))
    check("エクスプローラーのウィンドウの案内", "G:\\録画" in app.describe_suspect("explorer.exe", 0, "window", "G:\\録画"), True)
    st, kw = fake(present_after=True, suspects=sus)
    r = app.eject_drive("G:\\", own_pid=999, **kw)
    check("Windowsの記録に無くても、心当たりを返す", [x[0] for x in r["suspects"]], ["vlc.exe", "tool.exe", "explorer.exe"])
    check("調べるのは、取り出すドライブだけ", "$d='G:\\'" in ran(st, "Win32_Process")[0], True)

    # USB の機器: 「安全な取り外し」と同じ要求を使う
    usb = {"type": 3, "iface": "USB", "pnp": "USBSTOR\\DISK&VEN_X\\123&0", "model": "X"}
    calls = []

    def pnp_ok(pnp_id):
        calls.append(pnp_id)
        st["ejected"] = True
        return {"stage": "eject", "cr": 0, "veto_type": 0, "veto_name": "", "parent": "USB\\VID_1&PID_2\\123"}

    st, kw = fake(present_after=False, info=usb)
    kw["native"] = {"pnp": pnp_ok}
    r = app.eject_drive("G:\\", **kw)
    check("USBなら安全な取り外しの要求を使い、エクスプローラーの取り出しは使わない",
          (r["ok"], calls, len(ran(st, "InvokeVerb"))), (True, [usb["pnp"]], 0))

    def pnp_veto(pnp_id):
        st["ejected"] = True
        return {"stage": "eject", "cr": 23, "veto_type": 5, "veto_name": "STORAGE\\Volume\\x", "parent": "USB\\V"}

    st, kw = fake(present_after=True, info=usb, events=one)
    kw["native"] = {"pnp": pnp_veto}
    r = app.eject_drive("G:\\", **kw)
    check("断られたら、断った種類と止めたソフトを返す",
          (r["ok"], r["veto"], [app.ntpath.basename(n) for n, _p in r["blockers"]], len(ran(st, "InvokeVerb"))),
          (False, (5, "STORAGE\\Volume\\x"), ["player.exe"], 0))
    check("断った種類の説明", app.PNP_VETO_NAMES[5], "開いたままのファイルがある")

    st, kw = fake(present_after=False, info=dict(usb, iface="IDE"))
    kw["native"] = {"pnp": lambda pnp_id: {"stage": "not_usb", "cr": None, "parent": "PCI\\VEN_8086"}}
    r = app.eject_drive("G:\\", **kw)
    check("親がUSBでない機器(内蔵ディスクなど)には要求せず、エクスプローラーの取り出しにする",
          (r["ok"], len(ran(st, "InvokeVerb")), any("not_usb" in x for x in r["log"])), (True, 1, True))

    def boom(pnp_id):
        raise OSError("dll")

    st, kw = fake(present_after=False, info=usb)
    kw["native"] = {"pnp": boom}
    check("要求そのものが失敗しても、エクスプローラーの取り出しに切り替える",
          (app.eject_drive("G:\\", **kw)["ok"], len(ran(st, "InvokeVerb"))), (True, 1))

    # CD・DVD
    def media(result):
        def run_media(letter):
            if result == "ejected":
                st["ejected"] = True
            return {"stage": result, "winerror": 0 if result == "ejected" else 5}
        return run_media

    st, kw = fake(present_after=False, info={"type": 5, "iface": "", "pnp": "", "model": ""})
    kw["native"] = {"media": media("ejected")}
    check("CD・DVDはディスクを出す", (app.eject_drive("G:\\", **kw)["ok"], len(ran(st, "InvokeVerb"))), (True, 0))
    st, kw = fake(present_after=True, info={"type": 5, "iface": "", "pnp": "", "model": ""}, suspects=sus)
    kw["native"] = {"media": media("lock_failed")}
    st["ejected"] = True
    r = app.eject_drive("G:\\", **kw)
    check("CD・DVDが使用中なら無理に出さず、心当たりを返す", (r["ok"], len(r["suspects"]), len(ran(st, "InvokeVerb"))), (False, 4, 0))

    # 待てば空きそうな相手(ウイルス対策・Windows自身)のときは、やり直す
    av = EVENT_225 % (4504, "\\Device\\HarddiskVolume3\\Program Files\\AV\\coreServiceShell.exe") + EVENT_225 % (4, "System")
    check("ウイルス対策とWindows自身は「待てば空く」", [app.blocker_waitable("C:\\x\\coreServiceShell.exe", 4504),
          app.blocker_waitable("System", 4), app.blocker_waitable("C:\\x\\player.exe", 1234)], [True, True, False])
    check("ウイルス対策の説明", "ウイルスバスター" in app.describe_blocker("coreServiceShell.exe", 4504)
          and "終了させないで" in app.describe_blocker("coreServiceShell.exe", 4504), True)
    notes = []
    st, kw = fake(present_after=True, events=av)
    r = app.eject_drive("G:\\", note=notes.append, **kw)
    check("空かなければ、決めた回数だけやり直して知らせる",
          (r["ok"], r["retries"], len(ran(st, "InvokeVerb")), len(notes), len(r["blockers"])),
          (False, app.EJECT_RETRIES, app.EJECT_RETRIES + 1, app.EJECT_RETRIES, 2))
    check("やり直しの記録が残る", sum("やり直し" in x for x in r["log"]), app.EJECT_RETRIES)
    st, kw = fake(present_after=True, events=av)
    kw["exists"] = lambda path: len(ran(st, "InvokeVerb")) < 2   # 2回目の取り出しで外れる
    r = app.eject_drive("G:\\", **kw)
    check("やり直しで取り出せたら成功", (r["ok"], r["retries"], len(ran(st, "InvokeVerb"))), (True, 1, 2))
    st, kw = fake(present_after=True, events=one + av)
    r = app.eject_drive("G:\\", **kw)
    check("ふつうのソフトが混じっていたら、やり直さずにすぐ知らせる", (r["retries"], len(ran(st, "InvokeVerb"))), (0, 1))
    st, kw = fake(present_after=True)
    check("相手が分からないときも、やり直さない", app.eject_drive("G:\\", **kw)["retries"], 0)

    # PowerShell への渡し方
    seen = {}

    class Done:
        stdout = "結果".encode("utf-8")

    def fake_run(cmd, **kw2):
        seen["cmd"] = cmd
        return Done()

    with mock.patch.object(app.subprocess, "run", fake_run):
        out = app.run_powershell("'a \"b\" $c | d'")
    sent = app.base64.b64decode(seen["cmd"][-1]).decode("utf-16-le")
    check("命令は符号化して渡す(引用符や記号が途中で変わらない)",
          (seen["cmd"][-2], sent.endswith("'a \"b\" $c | d'"), out), ("-EncodedCommand", True, "結果"))
    src = open(str(ROOT / "disk_daicho.pyw"), encoding="utf-8").read()
    check("ほかのソフトを終了させる命令は入れていない",
          [w for w in ("taskkill", "Stop-Process", "TerminateProcess", ".kill(", ".terminate(") if w in src], [])


def main():
    try:
        for fn in (test_settings, test_summary, test_info_csv_inherit, test_connected_records, test_diff,
                   test_same_name_labels, test_name_clash_message, test_hidden_export, test_zip_contents,
                   test_zip_states, test_export_by_type, test_eject):
            fn()
            print(f"OK  {fn.__name__}")
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
    print(f"すべて通りました ({PASSED} 項目)")


if __name__ == "__main__":
    main()
