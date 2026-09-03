"""取得 → 採点 → レポートまでの一連の流れ."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .http_client import JraClient
from .parser import Horse, RaceRow, parse_race_result_agari
from .pedigree_md import load_horse_md, save_horse_md
from .scoring import (
    STYLE_ORDER,
    BlendedResult,
    Gait,
    blend,
    classify_style,
    evaluate,
    race_key,
    usable_races,
)
from .search import (
    HorseNotFound,
    load_horse_by_cname,
    load_horse_by_url,
    load_horse_from_file,
    search_horse,
)


def log(msg: str, verbose: bool = True) -> None:
    if verbose:
        print(msg, file=sys.stderr)


# --------------------------------------------------------------------- レース平均


def collect_race_averages(
    client: JraClient,
    races: List[RaceRow],
    max_races: int = 20,
    known: Optional[Dict[str, float]] = None,
    verbose: bool = False,
) -> Dict[str, float]:
    """各レースの結果ページを開いて出走馬平均の上がり3Fを求める.

    取得済みの値 (known) は再取得しない。失敗したレースは黙って基準値に落ちる。
    """
    avg: Dict[str, float] = dict(known or {})
    fetched = 0
    for r in races:
        if fetched >= max_races:
            break
        key = race_key(r)
        if key in avg or not r.race_cname:
            continue
        try:
            page = client.do_action(r.race_path or "/JRADB/accessU.html", r.race_cname)
        except Exception as exc:
            log(f"  レース結果の取得に失敗 ({r.date} {r.race_name}): {exc}", verbose)
            continue
        values = parse_race_result_agari(page.text)
        fetched += 1
        if len(values) >= 3:
            avg[key] = sum(values) / len(values)
            log(f"  {r.date} {r.race_name}: 平均上がり {avg[key]:.2f} ({len(values)}頭)", verbose)
    return avg


# --------------------------------------------------------------------- 馬の取得


@dataclass
class Loaded:
    horse: Horse
    race_avg: Dict[str, float]
    from_cache: bool = False


def load_target_horse(
    client: JraClient,
    name: Optional[str] = None,
    url: Optional[str] = None,
    cname: Optional[str] = None,
    html_file: Optional[str] = None,
    verbose: bool = False,
) -> Horse:
    if html_file:
        log(f"[本馬] ローカルHTMLから読み込み: {html_file}", verbose)
        return load_horse_from_file(html_file)
    if url:
        log(f"[本馬] URL 指定で取得: {url}", verbose)
        return load_horse_by_url(client, url)
    if cname:
        log(f"[本馬] cname 指定で取得: {cname}", verbose)
        return load_horse_by_cname(client, cname)
    if not name:
        raise ValueError("馬名 / --url / --cname / --from-html のいずれかが必要です")
    log(f"[本馬] 馬名検索: {name}", verbose)
    return search_horse(client, name, verbose=verbose)


def load_ancestor(
    client: JraClient,
    name: str,
    role: str,
    sires_dir: str,
    refresh: bool = False,
    max_races: int = 12,
    skip_race_average: bool = False,
    verbose: bool = False,
) -> Optional[Loaded]:
    """父 / 母父 を md キャッシュ優先で読み込む."""
    if not name:
        return None

    if not refresh:
        cached = load_horse_md(sires_dir, name)
        if cached is not None:
            horse, avg = cached
            log(f"[{role}] キャッシュ利用: {name} ({len(horse.races)}走)", verbose)
            return Loaded(horse=horse, race_avg=avg, from_cache=True)

    log(f"[{role}] JRA から取得: {name}", verbose)
    try:
        horse = search_horse(client, name, verbose=verbose)
    except (HorseNotFound, Exception) as exc:  # noqa: B014 - 取得失敗は致命的ではない
        log(f"[{role}] 取得できませんでした ({name}): {exc}", verbose)
        return None

    avg: Dict[str, float] = {}
    if not skip_race_average:
        avg = collect_race_averages(
            client, usable_races(horse.races), max_races, verbose=verbose
        )
    path = save_horse_md(sires_dir, horse, role, avg)
    log(f"[{role}] 保存: {path}", verbose)
    return Loaded(horse=horse, race_avg=avg, from_cache=False)


# --------------------------------------------------------------------- 全体実行


def analyze(
    client: JraClient,
    name: Optional[str] = None,
    url: Optional[str] = None,
    cname: Optional[str] = None,
    html_file: Optional[str] = None,
    sires_dir: str = "sires",
    max_races: int = 20,
    refresh_pedigree: bool = False,
    skip_race_average: bool = False,
    verbose: bool = False,
) -> BlendedResult:
    horse = load_target_horse(client, name, url, cname, html_file, verbose)
    if not horse.name:
        horse.name = name or "(馬名不明)"
    log(
        f"[本馬] {horse.name} / 父: {horse.sire or '-'} / 母の父: "
        f"{horse.broodmare_sire or '-'} / {len(horse.races)}走",
        verbose,
    )

    race_avg: Dict[str, float] = {}
    if not skip_race_average:
        log("[本馬] 各レースの平均上がり3Fを収集中…", verbose)
        race_avg = collect_race_averages(
            client, usable_races(horse.races), max_races, verbose=verbose
        )

    self_gait = evaluate(horse.name, horse.races, race_avg)

    ancestor_max = max(6, max_races // 2)
    sire_loaded = load_ancestor(
        client, horse.sire, "父", sires_dir, refresh_pedigree,
        ancestor_max, skip_race_average, verbose,
    )
    bms_loaded = load_ancestor(
        client, horse.broodmare_sire, "母父", sires_dir, refresh_pedigree,
        ancestor_max, skip_race_average, verbose,
    )

    sire_gait = (
        evaluate(sire_loaded.horse.name or horse.sire, sire_loaded.horse.races, sire_loaded.race_avg)
        if sire_loaded
        else None
    )
    bms_gait = (
        evaluate(
            bms_loaded.horse.name or horse.broodmare_sire,
            bms_loaded.horse.races,
            bms_loaded.race_avg,
        )
        if bms_loaded
        else None
    )

    return blend(self_gait, sire_gait, bms_gait)


# --------------------------------------------------------------------- レポート


def _bar(score: float, width: int = 20) -> str:
    filled = int(round(score / 10.0 * width))
    return "█" * filled + "·" * (width - filled)


def _gait_line(g: Optional[Gait], label: str) -> str:
    if g is None:
        return f"| {label} | - | - | - | データなし |"
    return (
        f"| {label} | {g.speed.score:.1f} | {g.stamina.score:.1f} | "
        f"{g.power.score:.1f} | {g.races_total}走 |"
    )


def format_report(result: BlendedResult) -> str:
    r = result
    lines: List[str] = []
    lines.append(f"# {r.name} 脚質判定")
    lines.append("")
    lines.append("## 総合スコア (本馬 + 父 + 母父)")
    lines.append("")
    lines.append("```")
    for label, val in (("スピード", r.speed), ("スタミナ", r.stamina), ("パワー  ", r.power)):
        lines.append(f"{label} {val:4.1f} / 10  {_bar(val)}")
    lines.append("```")
    lines.append("")

    lines.append("## 内訳")
    lines.append("")
    lines.append("| 対象 | スピード | スタミナ | パワー | 集計走数 |")
    lines.append("| --- | ---: | ---: | ---: | ---: |")
    lines.append(_gait_line(r.self_gait, f"本馬 {r.self_gait.name}"))
    lines.append(_gait_line(r.sire_gait, f"父 {r.sire_gait.name if r.sire_gait else ''}"))
    lines.append(_gait_line(r.bms_gait, f"母父 {r.bms_gait.name if r.bms_gait else ''}"))
    lines.append(
        f"| **加重平均** | **{r.speed:.1f}** | **{r.stamina:.1f}** | **{r.power:.1f}** | |"
    )
    lines.append("")
    w = r.weights
    lines.append(
        f"重み: 本馬 {w['self']:.0%} / 父 {w['sire']:.0%} / 母父 {w['bms']:.0%}"
        " (本馬の出走数が少ないほど血統の比重が上がります)"
    )
    lines.append("")

    g = r.self_gait
    total = sum(g.style_counts.values())
    if total:
        lines.append("## 本馬の脚質構成")
        lines.append("")
        lines.append("| " + " | ".join(STYLE_ORDER) + " |")
        lines.append("| " + " | ".join(["---:"] * len(STYLE_ORDER)) + " |")
        lines.append(
            "| "
            + " | ".join(
                f"{g.style_counts[s]} ({g.style_counts[s] / total:.0%})" for s in STYLE_ORDER
            )
            + " |"
        )
        lines.append("")

    lines.append("## 判定根拠")
    lines.append("")
    sp, st, pw = g.speed, g.stamina, g.power
    lines.append(
        f"- **スピード**: 上がり3Fがレース平均より平均 "
        f"{sp.detail.get('mean_delta_sec', 0) or 0:+.2f} 秒"
        f" (実測平均 {sp.detail.get('races_with_race_average', 0)}走 / "
        f"基準値補完 {sp.detail.get('races_with_baseline', 0)}走)"
    )
    lines.append(
        f"- **スタミナ**: 逃げ・先行が {st.detail.get('front_running_races', 0)}/"
        f"{st.detail.get('rated_races', 0)}走 "
        f"(前々で運んだ割合 {(st.detail.get('front_rate') or 0):.0%})"
    )
    pd = pw.detail
    hw = pd.get("heavy_win_rate")
    gw = pd.get("good_win_rate")
    lines.append(
        f"- **パワー**: 重・稍重 {pd.get('heavy_starts', 0)}走 勝率 "
        f"{f'{hw:.0%}' if hw is not None else '-'} / 良 {pd.get('good_starts', 0)}走 勝率 "
        f"{f'{gw:.0%}' if gw is not None else '-'} → 道悪補正 {pd.get('going_component', 0):+.2f}"
    )
    lines.append(
        f"- **洋芝(札幌・函館)**: {pd.get('yoshiba_starts', 0)}走 "
        f"{pd.get('yoshiba_wins', 0)}勝 / 連対 {pd.get('yoshiba_top2', 0)} "
        f"→ 加点 {pd.get('yoshiba_bonus', 0):+.2f}"
    )
    lines.append("")
    return "\n".join(lines)
