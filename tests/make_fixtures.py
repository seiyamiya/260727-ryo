#!/usr/bin/env python3
"""JRA のページ構造を模したテスト用 HTML を生成する.

列名・doAction リンク・血統表の形は実サイトの競走馬成績ページに合わせてある。
"""

import os
import random

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")

HEAD = """<!DOCTYPE html>
<html lang="ja"><head><meta charset="UTF-8"><title>{title}｜JRA</title></head><body>
"""
FOOT = "</body></html>\n"

RESULT_HEADERS = [
    "年月日", "開催", "天気", "R", "競走名", "映像", "頭数", "枠番", "馬番",
    "オッズ", "人気", "着順", "騎手", "斤量", "距離", "馬場", "タイム", "着差",
    "コーナー通過順位", "推定上がり", "馬体重", "勝ち馬(2着馬)",
]


def entry_page():
    return HEAD.format(title="競走馬検索") + """
<h1>データファイル</h1>
<form name="searchForm" action="/JRADB/accessU.html" method="post">
  <p>馬名から競走馬を検索できます。</p>
  <input type="hidden" name="cname" value="pw01dli00/F3">
  <input type="hidden" name="sponsor" value="jra">
  <label for="bamei">馬名</label>
  <input type="text" id="bamei" name="bamei" size="24" value="">
  <select name="kubun"><option value="1" selected>前方一致</option><option value="2">完全一致</option></select>
  <input type="submit" value="検索">
</form>
<form action="/other.html" method="get">
  <input type="text" name="q"><input type="submit" value="サイト内検索">
</form>
""" + FOOT


def search_result_page(entries):
    rows = "".join(
        f'<tr><td><a href="javascript:doAction(\'/JRADB/accessU.html\',\'{cname}\')">{name}</a></td>'
        f"<td>牡5</td><td>美浦・テスト</td></tr>"
        for name, cname in entries
    )
    return HEAD.format(title="競走馬検索結果") + f"""
<h1>競走馬検索結果</h1>
<table class="basic narrow-p">
<tr><th>馬名</th><th>性齢</th><th>厩舎</th></tr>
{rows}
</table>
""" + FOOT


def horse_page(name, sire, dam, bms, races):
    head = "".join(f"<th>{h}</th>" for h in RESULT_HEADERS)
    body = []
    for r in races:
        race_link = (
            f"<a href=\"javascript:doAction('/JRADB/accessU.html','{r['cname']}')\">{r['race']}</a>"
            if r.get("cname")
            else r["race"]
        )
        cells = [
            r["date"], r["meeting"], "晴", r["no"], race_link, "-", str(r["field"]),
            "3", "5", "3.4", str(r["pop"]), r["finish"], "テスト騎手", "57.0",
            r["dist"], r["going"], "1:58.4", "0.2", r["corners"],
            (f"{r['agari']:.1f}" if r.get("agari") is not None else "-"),
            "480(+2)", "テストホース",
        ]
        body.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")

    return HEAD.format(title=f"{name} 競走馬データ") + f"""
<div class="horse_title"><h1 class="horse_name">{name}</h1></div>
<table class="blood">
<tr><th>父</th><td>{sire}</td></tr>
<tr><th>母</th><td>{dam}</td></tr>
<tr><th>母の父</th><td>{bms}</td></tr>
</table>
<h2>競走成績</h2>
<table class="basic narrow-p">
<tr>{head}</tr>
{''.join(body)}
</table>
""" + FOOT


def race_result_page(race_name, agaris):
    rows = "".join(
        f"<tr><td>{i + 1}</td><td>3</td><td>{i + 1}</td><td>テスト馬{i + 1}</td>"
        f"<td>牡4</td><td>57.0</td><td>騎手{i + 1}</td><td>1:58.{i}</td>"
        f"<td>0.{i}</td><td>{a:.1f}</td><td>480(0)</td><td>調教師</td><td>{i + 1}</td></tr>"
        for i, a in enumerate(agaris)
    )
    return HEAD.format(title=race_name) + f"""
<h1>{race_name} レース結果</h1>
<table class="basic narrow-p">
<tr><th>着順</th><th>枠番</th><th>馬番</th><th>馬名</th><th>性齢</th><th>負担重量</th>
<th>騎手</th><th>タイム</th><th>着差</th><th>推定上り</th><th>馬体重</th><th>調教師</th><th>単勝人気</th></tr>
{rows}
</table>
""" + FOOT


def make_races(seed, n, profile):
    """profile: front(逃げ先行寄り) / closer(差し追込寄り) / mud(道悪巧者) など."""
    rnd = random.Random(seed)
    tracks = profile.get("tracks", ["東京", "中山", "阪神"])
    races = []
    for i in range(n):
        track = tracks[i % len(tracks)]
        field = rnd.choice([12, 14, 16, 18])
        if profile["style"] == "front":
            pos = rnd.choice([1, 1, 2, 3, 3, 4])
        elif profile["style"] == "closer":
            pos = rnd.randint(max(2, field // 2), field)
        else:
            pos = rnd.randint(2, field)
        pos = min(pos, field)
        going = rnd.choice(profile.get("goings", ["良", "良", "良", "稍重", "重"]))
        heavy = going in ("稍重", "重", "不良")
        win_p = profile["heavy_win_p"] if heavy else profile["good_win_p"]
        finish = 1 if rnd.random() < win_p else rnd.randint(2, min(field, 8))
        agari = round(profile["agari_base"] + rnd.uniform(-0.5, 0.5), 1)
        races.append(
            {
                "date": f"202{3 + i // 12}.{(i % 12) + 1:02d}.15",
                "meeting": f"{(i % 5) + 1}回{track}{(i % 8) + 1}日",
                "no": str((i % 11) + 1),
                "race": f"テスト{profile['tag']}S{i + 1}",
                "field": field,
                "pop": rnd.randint(1, 6),
                "finish": str(finish),
                "dist": f"{profile.get('surface', '芝')}{rnd.choice([1600, 1800, 2000, 2400])}",
                "going": going,
                "corners": "-".join(str(max(1, pos + rnd.randint(-1, 1))) for _ in range(3)) + f"-{pos}",
                "agari": agari,
                "cname": f"pw01sde{seed}{i:02d}",
            }
        )
    return races


def main():
    os.makedirs(FIX, exist_ok=True)
    written = {}

    target_races = make_races(
        11, 14,
        {"style": "front", "tag": "A", "agari_base": 34.6, "good_win_p": 0.25,
         "heavy_win_p": 0.55, "tracks": ["札幌", "函館", "東京", "中山"]},
    )
    sire_races = make_races(
        22, 12,
        {"style": "closer", "tag": "B", "agari_base": 33.9, "good_win_p": 0.45,
         "heavy_win_p": 0.15, "tracks": ["東京", "京都"]},
    )
    bms_races = make_races(
        33, 10,
        {"style": "front", "tag": "C", "agari_base": 35.6, "good_win_p": 0.20,
         "heavy_win_p": 0.50, "tracks": ["中山", "阪神"], "surface": "ダ"},
    )

    files = {
        "entry.html": entry_page(),
        "search_テストホース.html": search_result_page(
            [("テストホース", "pw01dde1001"), ("テストホースII", "pw01dde1099")]
        ),
        "search_テストサイアー.html": search_result_page([("テストサイアー", "pw01dde2001")]),
        "search_テストブルードメアサイアー.html": search_result_page(
            [("テストブルードメアサイアー", "pw01dde3001")]
        ),
        "horse_target.html": horse_page(
            "テストホース", "テストサイアー", "テストメア", "テストブルードメアサイアー", target_races
        ),
        "horse_sire.html": horse_page(
            "テストサイアー", "グランドサイアー", "サイアーメア", "サイアーBMS", sire_races
        ),
        "horse_bms.html": horse_page(
            "テストブルードメアサイアー", "BMSの父", "BMSの母", "BMSの母父", bms_races
        ),
    }

    rnd = random.Random(99)
    for group in (target_races, sire_races, bms_races):
        for r in group:
            agaris = [round(r["agari"] + rnd.uniform(0.1, 1.6), 1) for _ in range(r["field"])]
            agaris[0] = r["agari"]
            files[f"race_{r['cname']}.html"] = race_result_page(r["race"], agaris)

    for fname, content in files.items():
        path = os.path.join(FIX, fname)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        written[fname] = len(content)

    print(f"{len(written)} 個のフィクスチャを {FIX} に生成しました")


if __name__ == "__main__":
    main()
