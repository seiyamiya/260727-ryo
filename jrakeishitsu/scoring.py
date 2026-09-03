"""脚質判定(スピード / スタミナ / パワー)のスコアリング.

各軸 10 点満点。仕様は次のとおり。

スピード : 上がり 3F がそのレースの平均より速いほど高い
スタミナ : 逃げ・先行の割合が高いほど高い
パワー   : 重・稍重の勝率が良の勝率を上回るほど高い
           + 札幌 / 函館(洋芝)の成績が良ければ加点

サンプル数が少ない馬が極端な値にならないよう、全軸で縮小推定
(pseudo-count によるスムージング)をかけている。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .parser import RaceRow

# --------------------------------------------------------------------- 定数

# レース平均が取れない場合に使う推定上がり 3F の基準値(秒)
BASELINE_AGARI = {"芝": 35.2, "ダート": 37.6}
# 馬場悪化による上がり基準の補正(芝は時計を要し、ダートは締まって速くなる)
GOING_ADJ = {
    ("芝", "heavy"): +0.8,
    ("ダート", "heavy"): -0.5,
}

STYLE_NIGE = "逃げ"
STYLE_SENKO = "先行"
STYLE_SASHI = "差し"
STYLE_OIKOMI = "追込"
STYLE_ORDER = [STYLE_NIGE, STYLE_SENKO, STYLE_SASHI, STYLE_OIKOMI]

# 本馬 : 父 : 母父 のブレンド比(父と母父の取り分は 5:3)
SIRE_SHARE, BMS_SHARE = 5.0, 3.0


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


@dataclass
class Axis:
    """1 軸ぶんのスコアと根拠."""

    score: float = 5.0
    samples: int = 0
    source: str = "none"
    detail: Dict[str, object] = field(default_factory=dict)


@dataclass
class Gait:
    """1 頭ぶんの脚質判定結果."""

    name: str = ""
    speed: Axis = field(default_factory=Axis)
    stamina: Axis = field(default_factory=Axis)
    power: Axis = field(default_factory=Axis)
    races_total: int = 0
    style_counts: Dict[str, int] = field(default_factory=dict)
    note: str = ""

    def as_dict(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "races_total": self.races_total,
            "style_counts": self.style_counts,
            "speed": {
                "score": round(self.speed.score, 2),
                "samples": self.speed.samples,
                "source": self.speed.source,
                "detail": self.speed.detail,
            },
            "stamina": {
                "score": round(self.stamina.score, 2),
                "samples": self.stamina.samples,
                "source": self.stamina.source,
                "detail": self.stamina.detail,
            },
            "power": {
                "score": round(self.power.score, 2),
                "samples": self.power.samples,
                "source": self.power.source,
                "detail": self.power.detail,
            },
            "note": self.note,
        }


# --------------------------------------------------------------------- 脚質分類


def classify_style(row: RaceRow) -> Optional[str]:
    """コーナー通過順位から 逃げ / 先行 / 差し / 追込 を判定する."""
    pos = row.last_corner
    if pos is None or not row.field_size or row.field_size <= 0:
        return None
    if pos == 1:
        return STYLE_NIGE
    ratio = pos / row.field_size
    if ratio <= 1 / 3:
        return STYLE_SENKO
    if ratio <= 2 / 3:
        return STYLE_SASHI
    return STYLE_OIKOMI


def usable_races(races: List[RaceRow], include_jump: bool = False) -> List[RaceRow]:
    """着順が確定していて、平地(既定)のレースだけを残す."""
    out = []
    for r in races:
        if not r.is_valid:
            continue
        if not include_jump and r.surface == "障害":
            continue
        out.append(r)
    return out


# --------------------------------------------------------------------- スピード


def baseline_agari(row: RaceRow) -> Optional[float]:
    base = BASELINE_AGARI.get(row.surface)
    if base is None:
        return None
    return base + GOING_ADJ.get((row.surface, row.going_group), 0.0)


def score_speed(races: List[RaceRow], race_avg: Optional[Dict[str, float]] = None) -> Axis:
    """上がり 3F のレース平均との差でスピードを採点する.

    race_avg: レース識別キー -> そのレースの出走馬平均上がり3F。
    実測平均が取れたレースを優先し、無いレースだけ基準値にフォールバックする。
    """
    race_avg = race_avg or {}
    deltas: List[float] = []
    used_real = 0
    used_base = 0
    per_race: List[Dict[str, object]] = []

    for r in races:
        if r.agari3f is None:
            continue
        key = race_key(r)
        avg = race_avg.get(key)
        src = "race_avg"
        if avg is None:
            avg = baseline_agari(r)
            src = "baseline"
        if avg is None:
            continue
        delta = avg - r.agari3f  # 正 = 平均より速い
        deltas.append(delta)
        used_real += src == "race_avg"
        used_base += src == "baseline"
        per_race.append(
            {
                "date": r.date,
                "race": r.race_name,
                "agari": r.agari3f,
                "avg": round(avg, 2),
                "delta": round(delta, 2),
                "source": src,
            }
        )

    axis = Axis(samples=len(deltas))
    if not deltas:
        axis.score = 5.0
        axis.source = "none"
        axis.detail = {"reason": "上がり3Fのデータが無い"}
        return axis

    mean_delta = sum(deltas) / len(deltas)
    shrink = len(deltas) / (len(deltas) + 2.0)
    axis.score = clamp(5.0 + 3.0 * mean_delta * shrink, 0.0, 10.0)
    axis.source = "race_avg" if used_real >= used_base else "baseline"
    axis.detail = {
        "mean_delta_sec": round(mean_delta, 3),
        "races_with_race_average": used_real,
        "races_with_baseline": used_base,
        "per_race": per_race[:20],
    }
    return axis


def race_key(row: RaceRow) -> str:
    """レース平均をキャッシュするためのキー."""
    return f"{row.date}|{row.meeting}|{row.race_no}|{row.race_name}"


# --------------------------------------------------------------------- スタミナ


def score_stamina(races: List[RaceRow]) -> Axis:
    """逃げ・先行の比率でスタミナを採点する."""
    counts = {s: 0 for s in STYLE_ORDER}
    n = 0
    for r in races:
        st = classify_style(r)
        if st is None:
            continue
        counts[st] += 1
        n += 1

    axis = Axis(samples=n)
    axis.detail = {"style_counts": counts}
    if n == 0:
        axis.score = 5.0
        axis.source = "none"
        axis.detail["reason"] = "コーナー通過順位のデータが無い"
        return axis

    front = counts[STYLE_NIGE] + counts[STYLE_SENKO]
    raw_rate = front / n
    smoothed = (front + 1.5) / (n + 3.0)  # サンプルが少ないと 0.5 に寄る
    axis.score = clamp(10.0 * smoothed, 0.0, 10.0)
    axis.source = "corners"
    axis.detail.update(
        {
            "front_running_races": front,
            "rated_races": n,
            "front_rate": round(raw_rate, 3),
            "smoothed_rate": round(smoothed, 3),
        }
    )
    return axis


# --------------------------------------------------------------------- パワー


def score_power(races: List[RaceRow]) -> Axis:
    """道悪適性(重・稍重 vs 良)と洋芝実績でパワーを採点する."""
    heavy_s = heavy_w = good_s = good_w = 0
    yo_s = yo_w = yo_place = 0

    for r in races:
        grp = r.going_group
        won = r.finish == 1
        if grp == "heavy":
            heavy_s += 1
            heavy_w += won
        elif grp == "good":
            good_s += 1
            good_w += won
        if r.is_yoshiba:
            yo_s += 1
            yo_w += won
            yo_place += r.finish is not None and r.finish <= 2

    axis = Axis(samples=heavy_s + good_s)

    r_heavy = (heavy_w + 0.5) / (heavy_s + 3.0)
    r_good = (good_w + 0.5) / (good_s + 3.0)
    diff = r_heavy - r_good
    going_component = clamp(diff * 14.0, -3.0, 3.0)

    yoshiba_bonus = 0.0
    yo_rate = None
    if yo_s > 0:
        yo_rate = yo_place / yo_s  # 洋芝での連対率
        yoshiba_bonus = clamp((yo_rate - 0.30) * 6.0, 0.0, 2.0) * (yo_s / (yo_s + 2.0))

    axis.score = clamp(5.0 + going_component + yoshiba_bonus, 0.0, 10.0)
    axis.source = "going" if (heavy_s or good_s) else "none"
    axis.detail = {
        "heavy_starts": heavy_s,
        "heavy_wins": heavy_w,
        "heavy_win_rate": round(heavy_w / heavy_s, 3) if heavy_s else None,
        "good_starts": good_s,
        "good_wins": good_w,
        "good_win_rate": round(good_w / good_s, 3) if good_s else None,
        "smoothed_diff": round(diff, 3),
        "going_component": round(going_component, 2),
        "yoshiba_starts": yo_s,
        "yoshiba_wins": yo_w,
        "yoshiba_top2": yo_place,
        "yoshiba_top2_rate": round(yo_rate, 3) if yo_rate is not None else None,
        "yoshiba_bonus": round(yoshiba_bonus, 2),
    }
    return axis


# --------------------------------------------------------------------- まとめ


def evaluate(
    name: str,
    races: List[RaceRow],
    race_avg: Optional[Dict[str, float]] = None,
) -> Gait:
    """1 頭ぶんの 3 軸スコアを算出する."""
    usable = usable_races(races)
    counts = {s: 0 for s in STYLE_ORDER}
    for r in usable:
        st = classify_style(r)
        if st:
            counts[st] += 1

    return Gait(
        name=name,
        speed=score_speed(usable, race_avg),
        stamina=score_stamina(usable),
        power=score_power(usable),
        races_total=len(usable),
        style_counts=counts,
    )


# --------------------------------------------------------------------- 血統ブレンド


def self_weight(n_races: int) -> float:
    """出走数が少ないほど血統の比重を上げる (0.30 〜 0.60)."""
    return 0.30 + 0.30 * clamp(n_races / 10.0, 0.0, 1.0)


@dataclass
class BlendedResult:
    name: str
    speed: float
    stamina: float
    power: float
    weights: Dict[str, float]
    self_gait: Gait
    sire_gait: Optional[Gait] = None
    bms_gait: Optional[Gait] = None

    def as_dict(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "final": {
                "speed": round(self.speed, 1),
                "stamina": round(self.stamina, 1),
                "power": round(self.power, 1),
            },
            "weights": {k: round(v, 3) for k, v in self.weights.items()},
            "self": self.self_gait.as_dict(),
            "sire": self.sire_gait.as_dict() if self.sire_gait else None,
            "broodmare_sire": self.bms_gait.as_dict() if self.bms_gait else None,
        }


def blend(
    self_gait: Gait,
    sire_gait: Optional[Gait] = None,
    bms_gait: Optional[Gait] = None,
) -> BlendedResult:
    """本馬・父・母父のスコアを重み付き平均する."""
    def has_data(g: Optional[Gait]) -> bool:
        return g is not None and g.races_total > 0

    w_self = self_weight(self_gait.races_total)
    rest = 1.0 - w_self

    parts = []
    if has_data(sire_gait):
        parts.append(("sire", SIRE_SHARE))
    if has_data(bms_gait):
        parts.append(("bms", BMS_SHARE))

    weights = {"self": w_self, "sire": 0.0, "bms": 0.0}
    if parts:
        total = sum(s for _, s in parts)
        for key, share in parts:
            weights[key] = rest * share / total
    else:
        weights["self"] = 1.0

    def mix(attr: str) -> float:
        acc = weights["self"] * getattr(self_gait, attr).score
        if weights["sire"] and sire_gait:
            acc += weights["sire"] * getattr(sire_gait, attr).score
        if weights["bms"] and bms_gait:
            acc += weights["bms"] * getattr(bms_gait, attr).score
        return clamp(acc, 0.0, 10.0)

    return BlendedResult(
        name=self_gait.name,
        speed=mix("speed"),
        stamina=mix("stamina"),
        power=mix("power"),
        weights=weights,
        self_gait=self_gait,
        sire_gait=sire_gait,
        bms_gait=bms_gait,
    )
