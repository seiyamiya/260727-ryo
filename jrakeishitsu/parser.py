"""JRA の HTML を構造化データに変換するパーサ.

方針: 列の並び順に依存せず、ヘッダ文字列で列を特定する。
JRA が列を足したり並べ替えても壊れにくい。
外部依存なし(標準ライブラリ html.parser のみ)。
"""

from __future__ import annotations

import html as html_mod
import re
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple

# --------------------------------------------------------------------- 基本ユーティリティ

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[\s　]+")

DO_ACTION_RE = re.compile(
    r"""doAction\(\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]*)['"]""", re.I
)

TRACK_NAMES = [
    "札幌", "函館", "福島", "新潟", "東京", "中山", "中京", "京都", "阪神", "小倉",
]
# 洋芝(西洋芝)が使われる JRA の開催場
YOSHIBA_TRACKS = {"札幌", "函館"}


def text_of(fragment: str) -> str:
    """HTML 断片からプレーンテキストを取り出して正規化する."""
    frag = re.sub(r"(?i)<br\s*/?>", " ", fragment)
    frag = re.sub(r"(?is)<script.*?</script>", " ", frag)
    frag = re.sub(r"(?is)<style.*?</style>", " ", frag)
    # 画像は alt を残す(馬場状態などが画像で出る場合がある)
    frag = re.sub(r"""(?is)<img[^>]*\balt\s*=\s*["']([^"']*)["'][^>]*>""", r" \1 ", frag)
    frag = _TAG_RE.sub(" ", frag)
    frag = html_mod.unescape(frag)
    frag = unicodedata.normalize("NFKC", frag)
    return _WS_RE.sub(" ", frag).strip()


def norm_header(s: str) -> str:
    """ヘッダ比較用に空白と記号を落とす."""
    s = unicodedata.normalize("NFKC", html_mod.unescape(_TAG_RE.sub("", s)))
    return re.sub(r"[\s　()（）\[\]]", "", s)


def to_float(s: str) -> Optional[float]:
    m = re.search(r"-?\d+(?:\.\d+)?", (s or "").replace(",", ""))
    return float(m.group()) if m else None


def to_int(s: str) -> Optional[int]:
    m = re.search(r"-?\d+", (s or "").replace(",", ""))
    return int(m.group()) if m else None


# --------------------------------------------------------------------- テーブル抽出


def _serialize_attrs(attrs) -> str:
    """属性を再直列化する。二重引用符だけを escape し、doAction 内の
    シングルクォートは温存する(壊すと cname が取れなくなる)。"""
    out = []
    for k, v in attrs:
        val = (v or "").replace("&", "&amp;").replace('"', "&quot;")
        out.append(f' {k}="{val}"')
    return "".join(out)


class _TableParser(HTMLParser):
    """<table> をネスト対応で拾い、セルの生 HTML を保持する."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.tables: List[List[List[Tuple[str, str]]]] = []  # table -> row -> (tagname, inner html)
        self._stack: List[List[List[Tuple[str, str]]]] = []
        self._row: Optional[List[Tuple[str, str]]] = None
        self._cell_tag: Optional[str] = None
        self._buf: List[str] = []
        self._depth = 0

    # -- 収集中セルへの書き込み
    def _emit(self, s: str) -> None:
        if self._cell_tag is not None:
            self._buf.append(s)

    def handle_starttag(self, tag, attrs):
        attr_s = _serialize_attrs(attrs)
        if tag == "table":
            self._close_cell()
            self._close_row()
            self._stack.append([])
            self._depth += 1
            return
        if tag == "tr" and self._stack:
            self._close_cell()
            self._close_row()
            self._row = []
            return
        if tag in ("td", "th") and self._stack:
            self._close_cell()
            if self._row is None:
                self._row = []
            self._cell_tag = tag
            self._buf = []
            return
        self._emit(f"<{tag}{attr_s}>")

    def handle_startendtag(self, tag, attrs):
        attr_s = _serialize_attrs(attrs)
        self._emit(f"<{tag}{attr_s}/>")

    def handle_endtag(self, tag):
        if tag == "table":
            self._close_cell()
            self._close_row()
            if self._stack:
                self.tables.append(self._stack.pop())
                self._depth = max(0, self._depth - 1)
            return
        if tag == "tr":
            self._close_cell()
            self._close_row()
            return
        if tag in ("td", "th"):
            self._close_cell()
            return
        self._emit(f"</{tag}>")

    def handle_data(self, data):
        self._emit(data)

    def handle_entityref(self, name):
        self._emit(f"&{name};")

    def handle_charref(self, name):
        self._emit(f"&#{name};")

    def _close_cell(self) -> None:
        if self._cell_tag is not None:
            if self._row is None:
                self._row = []
            self._row.append((self._cell_tag, "".join(self._buf)))
            self._cell_tag = None
            self._buf = []

    def _close_row(self) -> None:
        if self._row is not None:
            if self._row and self._stack:
                self._stack[-1].append(self._row)
            self._row = None

    def close(self):  # noqa: D102
        self._close_cell()
        self._close_row()
        while self._stack:
            self.tables.append(self._stack.pop())
        super().close()


@dataclass
class Table:
    headers: List[str]
    rows: List[Dict[str, str]] = field(default_factory=list)       # 正規化ヘッダ -> テキスト
    raw_rows: List[Dict[str, str]] = field(default_factory=list)   # 正規化ヘッダ -> 生 HTML

    def has(self, *names: str) -> bool:
        hs = set(self.headers)
        return all(n in hs for n in names)


def extract_tables(html: str) -> List[Table]:
    """HTML 内の全テーブルを (ヘッダ名 -> 値) の辞書リストにして返す."""
    p = _TableParser()
    p.feed(html)
    p.close()

    out: List[Table] = []
    for raw_table in p.tables:
        if not raw_table:
            continue
        header: List[str] = []
        body_start = 0
        # ヘッダ行 = th が過半、または最初の行
        for i, row in enumerate(raw_table[:3]):
            th_count = sum(1 for tag, _ in row if tag == "th")
            if th_count >= max(2, len(row) // 2):
                header = [norm_header(cell) for _, cell in row]
                body_start = i + 1
                break
        if not header:
            header = [norm_header(cell) for _, cell in raw_table[0]]
            body_start = 1

        # 重複ヘッダに連番を振る
        seen: Dict[str, int] = {}
        uniq: List[str] = []
        for h in header:
            h = h or "col"
            if h in seen:
                seen[h] += 1
                uniq.append(f"{h}#{seen[h]}")
            else:
                seen[h] = 0
                uniq.append(h)

        tbl = Table(headers=uniq)
        for row in raw_table[body_start:]:
            if not row:
                continue
            rec, raw = {}, {}
            for idx, (_tag, cell) in enumerate(row):
                key = uniq[idx] if idx < len(uniq) else f"col{idx}"
                rec[key] = text_of(cell)
                raw[key] = cell
            tbl.rows.append(rec)
            tbl.raw_rows.append(raw)
        out.append(tbl)
    return out


def pick(rec: Dict[str, str], *candidates: str) -> str:
    """ヘッダ名の候補を順に試して最初に見つかった値を返す(部分一致も見る)."""
    for c in candidates:
        if c in rec and rec[c]:
            return rec[c]
    for c in candidates:
        for k, v in rec.items():
            if c and c in k and v:
                return v
    return ""


# --------------------------------------------------------------------- データモデル


@dataclass
class RaceRow:
    """1 走分の成績."""

    date: str = ""
    meeting: str = ""            # 例: 2回札幌4日
    track: str = ""              # 例: 札幌
    race_no: str = ""
    race_name: str = ""
    field_size: Optional[int] = None
    popularity: Optional[int] = None
    finish: Optional[int] = None
    finish_raw: str = ""
    surface: str = ""            # 芝 / ダート / 障害
    distance: Optional[int] = None
    going: str = ""              # 良 / 稍重 / 重 / 不良
    time_str: str = ""
    corners: List[int] = field(default_factory=list)
    agari3f: Optional[float] = None
    race_cname: str = ""         # レース結果ページを開くための cname
    race_path: str = ""

    @property
    def is_valid(self) -> bool:
        return self.finish is not None

    @property
    def last_corner(self) -> Optional[int]:
        return self.corners[-1] if self.corners else None

    @property
    def is_yoshiba(self) -> bool:
        """洋芝(札幌・函館の芝)かどうか."""
        return self.track in YOSHIBA_TRACKS and self.surface == "芝"

    @property
    def going_group(self) -> str:
        if self.going in ("稍重", "重", "不良"):
            return "heavy"
        if self.going == "良":
            return "good"
        return "other"


@dataclass
class Horse:
    name: str = ""
    sire: str = ""               # 父
    dam: str = ""                # 母
    broodmare_sire: str = ""     # 母の父
    sex_age: str = ""
    trainer: str = ""
    source_url: str = ""
    races: List[RaceRow] = field(default_factory=list)


# --------------------------------------------------------------------- 個別パース

_GOING_RE = re.compile(r"(不良|稍重|やや重|重|良)")
_SURFACE_MAP = {"芝": "芝", "ダ": "ダート", "ダート": "ダート", "障": "障害", "障害": "障害"}


def parse_distance_cell(s: str) -> Tuple[str, Optional[int]]:
    """'芝1800' / 'ダ1200m' / '障芝3000' → (馬場種別, 距離m)."""
    s = unicodedata.normalize("NFKC", s or "")
    surface = ""
    if "障" in s:
        surface = "障害"
    else:
        for k in ("ダート", "ダ", "芝"):
            if k in s:
                surface = _SURFACE_MAP[k]
                break
    return surface, to_int(s)


def parse_going_cell(s: str) -> str:
    m = _GOING_RE.search(unicodedata.normalize("NFKC", s or ""))
    if not m:
        return ""
    g = m.group(1)
    return "稍重" if g == "やや重" else g


def parse_corners(s: str) -> List[int]:
    s = unicodedata.normalize("NFKC", s or "")
    return [int(x) for x in re.findall(r"\d+", s)]


def parse_track(meeting: str) -> str:
    for t in TRACK_NAMES:
        if t in (meeting or ""):
            return t
    return ""


def parse_finish(s: str) -> Tuple[Optional[int], str]:
    """着順セル。取消/除外/中止/失格 は None を返す."""
    raw = unicodedata.normalize("NFKC", (s or "").strip())
    if re.search(r"(取消|除外|中止|失格)", raw):
        return None, raw
    n = to_int(raw)
    return n, raw


def _first_do_action(raw_html: str) -> Tuple[str, str]:
    m = DO_ACTION_RE.search(html_mod.unescape(raw_html or ""))
    return (m.group(1), m.group(2)) if m else ("", "")


# 競走成績テーブルを見分けるためのヘッダ集合
_RESULT_HEADER_HINTS = ("着順", "距離")


def parse_horse_page(html: str, url: str = "") -> Horse:
    """競走馬の成績ページ(競走馬データ)をパースする."""
    horse = Horse(source_url=url)
    horse.name = _extract_horse_name(html)
    horse.sire, horse.dam, horse.broodmare_sire = _extract_pedigree(html)

    tables = extract_tables(html)
    best: Optional[Table] = None
    for t in tables:
        if all(any(h.startswith(hint) or hint in h for h in t.headers) for hint in _RESULT_HEADER_HINTS):
            if best is None or len(t.rows) > len(best.rows):
                best = t
    if best is None:
        return horse

    for rec, raw in zip(best.rows, best.raw_rows):
        row = RaceRow()
        row.date = pick(rec, "年月日", "日付", "月日")
        row.meeting = pick(rec, "開催")
        row.track = parse_track(row.meeting)
        row.race_no = pick(rec, "R", "レース")
        row.race_name = pick(rec, "競走名", "レース名")
        row.field_size = to_int(pick(rec, "頭数"))
        row.popularity = to_int(pick(rec, "人気", "単勝人気"))
        row.finish, row.finish_raw = parse_finish(pick(rec, "着順"))
        row.surface, row.distance = parse_distance_cell(pick(rec, "距離"))
        row.going = parse_going_cell(pick(rec, "馬場", "馬場状態"))
        row.time_str = pick(rec, "タイム")
        row.corners = parse_corners(pick(rec, "コーナー通過順位", "通過順", "コーナー"))
        row.agari3f = to_float(pick(rec, "推定上がり", "上り", "上がり", "後3F", "推定上り"))
        raw_race_cell = raw.get("競走名", "") or raw.get("レース名", "")
        if not raw_race_cell:
            for k, v in raw.items():
                if "doAction" in (v or ""):
                    raw_race_cell = v
                    break
        row.race_path, row.race_cname = _first_do_action(raw_race_cell)

        if row.date or row.race_name or row.finish_raw:
            horse.races.append(row)
    return horse


_NAME_PATTERNS = [
    re.compile(r'(?is)<(?:h1|h2)[^>]*class="[^"]*horse[^"]*"[^>]*>(.*?)</(?:h1|h2)>'),
    re.compile(r'(?is)<div[^>]*class="[^"]*horse_?name[^"]*"[^>]*>(.*?)</div>'),
    re.compile(r'(?is)<(?:p|span)[^>]*class="[^"]*horse_?name[^"]*"[^>]*>(.*?)</(?:p|span)>'),
    re.compile(r"(?is)<h1[^>]*>(.*?)</h1>"),
    re.compile(r"(?is)<title[^>]*>(.*?)</title>"),
]


def _extract_horse_name(html: str) -> str:
    for pat in _NAME_PATTERNS:
        m = pat.search(html)
        if not m:
            continue
        name = text_of(m.group(1))
        name = re.split(r"[|｜/／]", name)[0].strip()
        name = re.sub(r"(競走馬|データ|成績|JRA).*$", "", name).strip()
        # 馬名は原則カタカナ 2-9 文字
        m2 = re.search(r"[ァ-ヶー]{2,18}", name)
        if m2:
            return m2.group()
    return ""


SIRE_LABELS = ("父",)
DAM_LABELS = ("母",)
BMS_LABELS = ("母の父", "母父", "BMS", "母父馬")


def label_value_pairs(html: str) -> List[Tuple[str, str]]:
    """<th>ラベル</th><td>値</td> 形式の 2 セル行を (ラベル, 値) で列挙する.

    血統表のようなラベル/値テーブルは列ヘッダを持たないので、
    extract_tables のヘッダ方式ではなく生の行構造から拾う。
    """
    p = _TableParser()
    p.feed(html)
    p.close()

    pairs: List[Tuple[str, str]] = []
    for table in p.tables:
        for row in table:
            if len(row) < 2:
                continue
            label = text_of(row[0][1])
            if not label or len(label) > 12:
                continue
            value = text_of(row[1][1])
            if value:
                pairs.append((label, value))
    return pairs


def _extract_pedigree(html: str) -> Tuple[str, str, str]:
    """血統表から 父 / 母 / 母の父 を取り出す."""
    sire = dam = bms = ""

    # 1) ラベル/値テーブル(<th>父</th><td>ディープインパクト</td>)
    for label, value in label_value_pairs(html):
        lab = re.sub(r"[\s：:]", "", label)
        if lab in BMS_LABELS and not bms:
            bms = _clean_name(value)
        elif lab in SIRE_LABELS and not sire:
            sire = _clean_name(value)
        elif lab in DAM_LABELS and not dam:
            dam = _clean_name(value)

    # 2) テキストからのフォールバック(ラベルが th でない構造向け)
    if not (sire and bms and dam):
        plain = text_of(html)
        name_pat = r"([ァ-ヶー]{2,18}|[A-Za-z][A-Za-z'\.]*(?:\s[A-Za-z'\.]+){0,3})"

        m = re.search(r"(?:母の父|母父馬|母父)[\s：:]*" + name_pat, plain)
        if m and not bms:
            bms = _clean_name(m.group(1))
        if m:
            plain = plain[: m.start()] + " " + plain[m.end():]

        m = re.search(r"(?<![の])母[\s：:]*" + name_pat, plain)
        if m and not dam:
            dam = _clean_name(m.group(1))
        if m:
            plain = plain[: m.start()] + " " + plain[m.end():]

        m = re.search(r"(?<![母祖])父[\s：:]*" + name_pat, plain)
        if m and not sire:
            sire = _clean_name(m.group(1))

    return sire, dam, bms


def _clean_name(s: str) -> str:
    s = text_of(s)
    s = re.sub(r"[（(].*?[)）]", "", s)
    s = re.sub(r"^(父|母の父|母父|母)\s*[：:]?\s*", "", s)
    return s.strip()


# --------------------------------------------------------------------- レース結果ページ


def parse_race_result_agari(html: str) -> List[float]:
    """レース結果ページから全出走馬の推定上がり 3F を集める."""
    values: List[float] = []
    for t in extract_tables(html):
        keys = [h for h in t.headers if ("上り" in h or "上がり" in h or "後3F" in h)]
        if not keys or not any("着順" in h or "馬名" in h for h in t.headers):
            continue
        for rec in t.rows:
            v = to_float(pick(rec, *keys))
            if v is not None and 25.0 <= v <= 60.0:
                values.append(v)
        if values:
            break
    return values
