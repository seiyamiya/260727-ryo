#!/usr/bin/env python3
"""ネットワークを使わずに、取得→採点→md キャッシュの全経路を検証する.

JraClient をフィクスチャ配信のフェイクに差し替えて end-to-end を通す。
実行: python3 tests/test_offline.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jrakeishitsu import pipeline, scoring, search  # noqa: E402
from jrakeishitsu.http_client import Response  # noqa: E402
from jrakeishitsu.parser import (  # noqa: E402
    RaceRow,
    parse_distance_cell,
    parse_going_cell,
    parse_horse_page,
    parse_race_result_agari,
)
from jrakeishitsu.pedigree_md import load_horse_md, save_horse_md  # noqa: E402

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")

CNAME_TO_FILE = {
    "pw01dde1001": "horse_target.html",
    "pw01dde2001": "horse_sire.html",
    "pw01dde3001": "horse_bms.html",
}


def read_fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return fh.read()


class FakeClient:
    """JRA を模したフェイククライアント。リクエストを記録する。"""

    def __init__(self):
        self.requests = []
        self.offline = False

    def fetch(self, url, data=None, referer=None):
        self.requests.append((url, dict(data) if data else None))
        if data is None:
            if "accessU" in url:
                raise RuntimeError("GET でのアクセスは想定外")
            return Response(url=url, text=read_fixture("entry.html"))

        cname = data.get("cname", "")
        if cname in CNAME_TO_FILE:
            return Response(url=url, text=read_fixture(CNAME_TO_FILE[cname]))
        if cname.startswith("pw01sde"):
            return Response(url=url, text=read_fixture(f"race_{cname}.html"))

        bamei = data.get("bamei", "")
        path = os.path.join(FIX, f"search_{bamei}.html")
        if bamei and os.path.exists(path):
            return Response(url=url, text=read_fixture(f"search_{bamei}.html"))
        raise RuntimeError(f"該当なし: {data}")

    def do_action(self, path, cname, referer=None):
        return self.fetch(path, data={"cname": cname}, referer=referer)


class TestParser(unittest.TestCase):
    def test_distance_cell(self):
        self.assertEqual(parse_distance_cell("芝1800"), ("芝", 1800))
        self.assertEqual(parse_distance_cell("ダ1200m"), ("ダート", 1200))
        self.assertEqual(parse_distance_cell("障芝3000"), ("障害", 3000))
        self.assertEqual(parse_distance_cell("ダート1600"), ("ダート", 1600))

    def test_going_cell(self):
        for raw, want in [("良", "良"), ("稍重", "稍重"), ("やや重", "稍重"),
                          ("重", "重"), ("不良", "不良"), ("", "")]:
            self.assertEqual(parse_going_cell(raw), want, raw)

    def test_horse_page(self):
        horse = parse_horse_page(read_fixture("horse_target.html"), "http://x")
        self.assertEqual(horse.name, "テストホース")
        self.assertEqual(horse.sire, "テストサイアー")
        self.assertEqual(horse.dam, "テストメア")
        self.assertEqual(horse.broodmare_sire, "テストブルードメアサイアー")
        self.assertEqual(len(horse.races), 14)

        r = horse.races[0]
        self.assertTrue(r.date)
        self.assertIn(r.surface, ("芝", "ダート"))
        self.assertIsNotNone(r.distance)
        self.assertIsNotNone(r.agari3f)
        self.assertTrue(r.corners)
        self.assertTrue(r.race_cname.startswith("pw01sde"))
        self.assertEqual(r.race_path, "/JRADB/accessU.html")

    def test_race_result_agari(self):
        cname = parse_horse_page(read_fixture("horse_target.html")).races[0].race_cname
        vals = parse_race_result_agari(read_fixture(f"race_{cname}.html"))
        self.assertGreaterEqual(len(vals), 10)
        self.assertTrue(all(30 < v < 45 for v in vals))

    def test_yoshiba_flag(self):
        horse = parse_horse_page(read_fixture("horse_target.html"))
        yoshiba = [r for r in horse.races if r.is_yoshiba]
        self.assertTrue(yoshiba, "札幌・函館の芝レースが検出されること")
        self.assertTrue(all(r.track in ("札幌", "函館") for r in yoshiba))


class TestScoring(unittest.TestCase):
    def _row(self, **kw):
        base = dict(field_size=16, corners=[5, 5, 5, 5], finish=3, going="良",
                    surface="芝", distance=2000, track="東京", agari3f=35.0)
        base.update(kw)
        return RaceRow(**base)

    def test_style_classification(self):
        self.assertEqual(scoring.classify_style(self._row(corners=[1, 1, 1, 1])), "逃げ")
        self.assertEqual(scoring.classify_style(self._row(corners=[4, 4, 4, 4])), "先行")
        self.assertEqual(scoring.classify_style(self._row(corners=[9, 9, 9, 9])), "差し")
        self.assertEqual(scoring.classify_style(self._row(corners=[15, 15, 15, 15])), "追込")
        self.assertIsNone(scoring.classify_style(self._row(corners=[])))

    def test_speed_faster_than_average_scores_higher(self):
        rows = [self._row(agari3f=33.5) for _ in range(8)]
        avg = {scoring.race_key(r): 35.0 for r in rows}
        fast = scoring.score_speed(rows, avg)

        slow_rows = [self._row(agari3f=36.5) for _ in range(8)]
        slow = scoring.score_speed(slow_rows, {scoring.race_key(r): 35.0 for r in slow_rows})

        self.assertGreater(fast.score, 7.0)
        self.assertLess(slow.score, 3.0)
        self.assertEqual(fast.source, "race_avg")

    def test_speed_falls_back_to_baseline(self):
        rows = [self._row(agari3f=34.0) for _ in range(5)]
        axis = scoring.score_speed(rows, {})
        self.assertEqual(axis.source, "baseline")
        self.assertGreater(axis.score, 5.0)

    def test_stamina_front_runner_scores_higher(self):
        front = [self._row(corners=[1, 1, 1, 1]) for _ in range(10)]
        closer = [self._row(corners=[14, 14, 14, 14]) for _ in range(10)]
        self.assertGreater(scoring.score_stamina(front).score, 8.0)
        self.assertLess(scoring.score_stamina(closer).score, 2.0)

    def test_stamina_no_corner_data_is_neutral(self):
        rows = [self._row(corners=[]) for _ in range(5)]
        axis = scoring.score_stamina(rows)
        self.assertEqual(axis.score, 5.0)
        self.assertEqual(axis.source, "none")

    def test_power_mud_specialist_scores_higher(self):
        mud = [self._row(going="重", finish=1) for _ in range(8)]
        mud += [self._row(going="良", finish=6) for _ in range(8)]
        dry = [self._row(going="重", finish=8) for _ in range(8)]
        dry += [self._row(going="良", finish=1) for _ in range(8)]
        self.assertGreater(scoring.score_power(mud).score, scoring.score_power(dry).score + 3.0)

    def test_power_yoshiba_bonus_only_adds(self):
        base = [self._row(going="良", finish=5, track="東京") for _ in range(6)]
        with_yoshiba = base + [
            self._row(going="良", finish=1, track="札幌") for _ in range(4)
        ]
        without = base + [self._row(going="良", finish=1, track="東京") for _ in range(4)]
        a = scoring.score_power(with_yoshiba)
        b = scoring.score_power(without)
        self.assertGreater(a.detail["yoshiba_bonus"], 0.5)
        self.assertEqual(b.detail["yoshiba_bonus"], 0.0)
        self.assertGreater(a.score, b.score)

    def test_bad_yoshiba_record_never_penalises(self):
        rows = [self._row(going="良", finish=12, track="函館") for _ in range(6)]
        self.assertEqual(scoring.score_power(rows).detail["yoshiba_bonus"], 0.0)

    def test_scores_stay_in_range(self):
        extreme = [self._row(agari3f=20.0, corners=[1, 1, 1, 1], going="重", finish=1)
                   for _ in range(30)]
        g = scoring.evaluate("極端", extreme, {})
        for axis in (g.speed, g.stamina, g.power):
            self.assertGreaterEqual(axis.score, 0.0)
            self.assertLessEqual(axis.score, 10.0)

    def test_blend_weights(self):
        many = scoring.evaluate("多走", [self._row() for _ in range(20)], {})
        few = scoring.evaluate("少走", [self._row() for _ in range(1)], {})
        sire = scoring.evaluate("父", [self._row(corners=[1, 1, 1, 1]) for _ in range(10)], {})
        bms = scoring.evaluate("母父", [self._row(corners=[1, 1, 1, 1]) for _ in range(10)], {})

        b_many = scoring.blend(many, sire, bms)
        b_few = scoring.blend(few, sire, bms)
        self.assertAlmostEqual(b_many.weights["self"], 0.60, places=2)
        self.assertLess(b_few.weights["self"], b_many.weights["self"])
        self.assertAlmostEqual(sum(b_many.weights.values()), 1.0, places=6)
        self.assertGreater(b_many.weights["sire"], b_many.weights["bms"])

    def test_blend_without_pedigree_uses_self_only(self):
        g = scoring.evaluate("単独", [self._row() for _ in range(5)], {})
        b = scoring.blend(g, None, None)
        self.assertEqual(b.weights["self"], 1.0)
        self.assertAlmostEqual(b.speed, g.speed.score, places=6)

    def test_blend_skips_ancestor_with_no_races(self):
        g = scoring.evaluate("本馬", [self._row() for _ in range(5)], {})
        empty = scoring.evaluate("データ無し父", [], {})
        b = scoring.blend(g, empty, None)
        self.assertEqual(b.weights["sire"], 0.0)
        self.assertEqual(b.weights["self"], 1.0)


class TestSearchForm(unittest.TestCase):
    def test_form_discovery_picks_horse_name_form(self):
        forms = search.extract_forms(read_fixture("entry.html"))
        scored = sorted(forms, key=search._score_form, reverse=True)
        best = scored[0]
        self.assertEqual(best.action, "/JRADB/accessU.html")
        self.assertEqual(best.method, "post")
        self.assertEqual(search._best_name_field(best), "bamei")
        self.assertEqual(best.fields.get("cname"), "pw01dli00/F3")
        self.assertEqual(best.fields.get("kubun"), "1")

    def test_do_action_links(self):
        links = search.find_do_action_links(read_fixture("search_テストホース.html"))
        self.assertEqual(len(links), 2)
        self.assertEqual(links[0], ("テストホース", "/JRADB/accessU.html", "pw01dde1001"))

    def test_search_prefers_exact_name_match(self):
        client = FakeClient()
        horse = search.search_horse(client, "テストホース", entry_pages=["/entry"])
        self.assertEqual(horse.name, "テストホース")
        self.assertEqual(len(horse.races), 14)


class TestPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.sires = os.path.join(self.tmp, "sires")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_end_to_end_and_pedigree_cache(self):
        # --- 1 回目: JRA(フェイク)から取得し、父・母父を md 保存する
        c1 = FakeClient()
        r1 = pipeline.analyze(
            c1, name="テストホース", sires_dir=self.sires, max_races=6, verbose=False
        )
        self.assertEqual(r1.name, "テストホース")
        self.assertIsNotNone(r1.sire_gait)
        self.assertIsNotNone(r1.bms_gait)
        self.assertEqual(r1.sire_gait.name, "テストサイアー")
        self.assertEqual(r1.bms_gait.name, "テストブルードメアサイアー")
        for v in (r1.speed, r1.stamina, r1.power):
            self.assertGreaterEqual(v, 0.0)
            self.assertLessEqual(v, 10.0)

        files = sorted(os.listdir(self.sires))
        self.assertIn("テストサイアー.md", files)
        self.assertIn("テストブルードメアサイアー.md", files)

        # 父・母父の検索リクエストが実際に飛んでいること
        self.assertTrue(any(d and d.get("bamei") == "テストサイアー" for _, d in c1.requests))

        # --- 2 回目: md キャッシュを優先し、父・母父は取りに行かない
        c2 = FakeClient()
        r2 = pipeline.analyze(
            c2, name="テストホース", sires_dir=self.sires, max_races=6, verbose=False
        )
        self.assertFalse(
            any(d and d.get("bamei") in ("テストサイアー", "テストブルードメアサイアー")
                for _, d in c2.requests),
            "2 回目は父・母父を JRA から取りに行かないこと",
        )
        self.assertAlmostEqual(r1.speed, r2.speed, places=6)
        self.assertAlmostEqual(r1.stamina, r2.stamina, places=6)
        self.assertAlmostEqual(r1.power, r2.power, places=6)

        # --- 3 回目: --refresh-pedigree 相当では取り直す
        c3 = FakeClient()
        pipeline.analyze(
            c3, name="テストホース", sires_dir=self.sires, max_races=6,
            refresh_pedigree=True, verbose=False,
        )
        self.assertTrue(any(d and d.get("bamei") == "テストサイアー" for _, d in c3.requests))

    def test_race_average_actually_used(self):
        client = FakeClient()
        r = pipeline.analyze(
            client, name="テストホース", sires_dir=self.sires, max_races=14, verbose=False
        )
        detail = r.self_gait.speed.detail
        self.assertGreater(detail["races_with_race_average"], 5)
        self.assertEqual(r.self_gait.speed.source, "race_avg")
        # フィクスチャでは本馬がレース最速上がりなので平均より速い側に出る
        self.assertGreater(detail["mean_delta_sec"], 0)
        self.assertGreater(r.self_gait.speed.score, 5.0)

    def test_skip_race_average_avoids_race_pages(self):
        client = FakeClient()
        pipeline.analyze(
            client, name="テストホース", sires_dir=self.sires,
            skip_race_average=True, verbose=False,
        )
        self.assertFalse(
            any(d and d.get("cname", "").startswith("pw01sde") for _, d in client.requests),
            "--skip-race-average ではレース結果ページを取得しないこと",
        )

    def test_report_renders(self):
        client = FakeClient()
        r = pipeline.analyze(
            client, name="テストホース", sires_dir=self.sires, max_races=4, verbose=False
        )
        text = pipeline.format_report(r)
        for token in ("脚質判定", "スピード", "スタミナ", "パワー", "洋芝", "加重平均"):
            self.assertIn(token, text)

    def test_md_roundtrip_preserves_scores(self):
        horse = parse_horse_page(read_fixture("horse_sire.html"), "http://x")
        gait_before = scoring.evaluate(horse.name, horse.races, {})
        path = save_horse_md(self.sires, horse, "父", {})
        self.assertTrue(os.path.exists(path))

        with open(path, encoding="utf-8") as fh:
            md = fh.read()
        self.assertIn("# テストサイアー", md)
        self.assertIn("| 逃げ | 先行 | 差し | 追込 |", md)
        self.assertIn("```json", md)

        loaded, avg = load_horse_md(self.sires, "テストサイアー")
        self.assertEqual(loaded.name, horse.name)
        self.assertEqual(len(loaded.races), len(horse.races))
        gait_after = scoring.evaluate(loaded.name, loaded.races, avg)
        self.assertAlmostEqual(gait_before.speed.score, gait_after.speed.score, places=6)
        self.assertAlmostEqual(gait_before.stamina.score, gait_after.stamina.score, places=6)
        self.assertAlmostEqual(gait_before.power.score, gait_after.power.score, places=6)

    def test_missing_md_returns_none(self):
        self.assertIsNone(load_horse_md(self.sires, "存在しない馬"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
