"""父・母父の戦績を Markdown ファイルにキャッシュする.

2 回目以降の実行では JRA を叩かず、この Markdown を優先して読む。
人が読める表と、機械が読む JSON ブロックの両方を 1 ファイルに持たせている。
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import asdict
from datetime import date
from typing import Dict, List, Optional, Tuple

from .parser import Horse, RaceRow
from .scoring import STYLE_ORDER, Gait, classify_style, evaluate

JSON_BLOCK_RE = re.compile(r"(?s)```json\s*(\{.*?\})\s*```")
SCHEMA_VERSION = 1


def safe_filename(name: str) -> str:
    name = unicodedata.normalize("NFKC", name or "unknown").strip()
    name = re.sub(r"[^\wぁ-んァ-ヶ一-龠ー'\. -]", "_", name)
    return (name or "unknown")[:80]


def md_path(dirpath: str, name: str) -> str:
    return os.path.join(dirpath, f"{safe_filename(name)}.md")


# --------------------------------------------------------------------- 保存


def _races_to_json(races: List[RaceRow]) -> List[Dict[str, object]]:
    return [asdict(r) for r in races]


def _races_from_json(items: List[Dict[str, object]]) -> List[RaceRow]:
    out: List[RaceRow] = []
    fields = set(RaceRow.__dataclass_fields__.keys())
    for it in items:
        out.append(RaceRow(**{k: v for k, v in it.items() if k in fields}))
    return out


def _score_table(g: Gait) -> str:
    rows = [
        ("スピード", g.speed, "上がり3F がレース平均より速いほど高い"),
        ("スタミナ", g.stamina, "逃げ・先行の比率が高いほど高い"),
        ("パワー", g.power, "重・稍重の勝率が良を上回るほど高い / 洋芝実績で加点"),
    ]
    lines = ["| 軸 | スコア (10点満点) | 判定に使った走数 | 根拠 |", "| --- | ---: | ---: | --- |"]
    for label, axis, why in rows:
        lines.append(f"| {label} | {axis.score:.1f} | {axis.samples} | {why} |")
    return "\n".join(lines)


def _style_table(g: Gait) -> str:
    total = sum(g.style_counts.values()) or 1
    head = "| " + " | ".join(STYLE_ORDER) + " |"
    sep = "| " + " | ".join(["---:"] * len(STYLE_ORDER)) + " |"
    vals = "| " + " | ".join(
        f"{g.style_counts.get(s, 0)} ({g.style_counts.get(s, 0) / total:.0%})"
        for s in STYLE_ORDER
    ) + " |"
    return "\n".join([head, sep, vals])


def _race_table(races: List[RaceRow], limit: int = 60) -> str:
    lines = [
        "| 年月日 | 開催 | R | 競走名 | 頭数 | 着順 | 距離 | 馬場 | 通過順 | 上がり3F | 脚質 |",
        "| --- | --- | ---: | --- | ---: | ---: | --- | --- | --- | ---: | --- |",
    ]
    for r in races[:limit]:
        dist = f"{r.surface}{r.distance}" if r.distance else r.surface
        corners = "-".join(str(c) for c in r.corners) if r.corners else "-"
        agari = f"{r.agari3f:.1f}" if r.agari3f is not None else "-"
        style = classify_style(r) or "-"
        lines.append(
            f"| {r.date} | {r.meeting} | {r.race_no} | {r.race_name} | "
            f"{r.field_size or '-'} | {r.finish_raw or r.finish or '-'} | {dist} | "
            f"{r.going or '-'} | {corners} | {agari} | {style} |"
        )
    if len(races) > limit:
        lines.append(f"| … | 他 {len(races) - limit} 走 | | | | | | | | | |")
    return "\n".join(lines)


def save_horse_md(
    dirpath: str,
    horse: Horse,
    role: str,
    race_avg: Optional[Dict[str, float]] = None,
    gait: Optional[Gait] = None,
) -> str:
    """Horse を Markdown にして保存し、そのパスを返す."""
    os.makedirs(dirpath, exist_ok=True)
    g = gait or evaluate(horse.name, horse.races, race_avg)
    path = md_path(dirpath, horse.name)

    payload = {
        "schema_version": SCHEMA_VERSION,
        "name": horse.name,
        "role": role,
        "sire": horse.sire,
        "dam": horse.dam,
        "broodmare_sire": horse.broodmare_sire,
        "source_url": horse.source_url,
        "fetched_at": date.today().isoformat(),
        "race_avg": race_avg or {},
        "races": _races_to_json(horse.races),
    }

    body = f"""# {horse.name}

> JRA 競走馬データのキャッシュ。次回以降の実行ではこのファイルを優先して読み込みます。
> 再取得したい場合はこのファイルを削除するか `--refresh-pedigree` を付けて実行してください。

| 項目 | 内容 |
| --- | --- |
| 役割 | {role} |
| 父 | {horse.sire or '-'} |
| 母 | {horse.dam or '-'} |
| 母の父 | {horse.broodmare_sire or '-'} |
| 平地出走数 | {g.races_total} |
| 取得日 | {payload['fetched_at']} |
| 出典 | {horse.source_url or '-'} |

## 脚質スコア

{_score_table(g)}

## 脚質構成

{_style_table(g)}

## 戦績

{_race_table(horse.races)}

<!-- 以下は機械可読データです。手で編集しないでください。 -->

```json
{json.dumps(payload, ensure_ascii=False, indent=2)}
```
"""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body)
    return path


# --------------------------------------------------------------------- 読み込み


def load_horse_md(dirpath: str, name: str) -> Optional[Tuple[Horse, Dict[str, float]]]:
    """保存済み Markdown から Horse と レース平均上がり を復元する."""
    path = md_path(dirpath, name)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None

    m = JSON_BLOCK_RE.search(text)
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    if data.get("schema_version") != SCHEMA_VERSION:
        return None

    horse = Horse(
        name=data.get("name", name),
        sire=data.get("sire", ""),
        dam=data.get("dam", ""),
        broodmare_sire=data.get("broodmare_sire", ""),
        source_url=data.get("source_url", ""),
        races=_races_from_json(data.get("races", [])),
    )
    return horse, data.get("race_avg", {}) or {}
