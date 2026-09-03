"""JRA ホームページの「馬名検索」から競走馬ページに辿り着く処理.

JRA はフォーム POST + doAction(cname) でページ遷移するため、
フォームの action / hidden 項目をその場で読み取って追従する方式にしてある。
トークンをハードコードしないので、サイト側の cname が変わっても動きやすい。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .http_client import JraClient
from .parser import DO_ACTION_RE, Horse, parse_horse_page, text_of

# 馬名検索フォームが置かれている可能性のある入口ページ
ENTRY_PAGES = [
    "https://www.jra.go.jp/datafile/seiseki/",
    "https://www.jra.go.jp/datafile/",
    "https://www.jra.go.jp/JRADB/accessU.html",
    "https://www.jra.go.jp/",
]

# 馬名入力欄として使われがちな name 属性
NAME_FIELD_HINTS = (
    "bamei", "uma", "horse", "keyword", "word", "name", "kensaku", "search", "txt",
)

_FORM_RE = re.compile(r"(?is)<form\b([^>]*)>(.*?)</form>")
_ATTR_RE = re.compile(r"""(?is)([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")
_INPUT_RE = re.compile(r"(?is)<input\b([^>]*?)/?>")
_SELECT_RE = re.compile(r"(?is)<select\b([^>]*)>(.*?)</select>")
_OPTION_RE = re.compile(r"""(?is)<option\b([^>]*)>(.*?)</option>""")
_ANCHOR_RE = re.compile(r"(?is)<a\b([^>]*)>(.*?)</a>")


def _attrs(s: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for m in _ATTR_RE.finditer(s or ""):
        key = m.group(1).lower()
        out[key] = m.group(2) or m.group(3) or m.group(4) or ""
    return out


@dataclass
class Form:
    action: str
    method: str
    fields: Dict[str, str] = field(default_factory=dict)
    text_fields: List[str] = field(default_factory=list)
    html: str = ""


def extract_forms(html: str) -> List[Form]:
    forms: List[Form] = []
    for m in _FORM_RE.finditer(html):
        a = _attrs(m.group(1))
        body = m.group(2)
        f = Form(
            action=a.get("action", ""),
            method=(a.get("method") or "get").lower(),
            html=body,
        )
        for im in _INPUT_RE.finditer(body):
            ia = _attrs(im.group(1))
            nm = ia.get("name")
            if not nm:
                continue
            itype = (ia.get("type") or "text").lower()
            if itype in ("submit", "button", "image", "reset"):
                continue
            if itype in ("checkbox", "radio") and "checked" not in ia:
                continue
            f.fields[nm] = ia.get("value", "")
            if itype in ("text", "search"):
                f.text_fields.append(nm)
        for sm in _SELECT_RE.finditer(body):
            sa = _attrs(sm.group(1))
            nm = sa.get("name")
            if not nm:
                continue
            options = _OPTION_RE.findall(sm.group(2))
            chosen = ""
            for oattr, otext in options:
                oa = _attrs(oattr)
                if "selected" in oa:
                    chosen = oa.get("value", text_of(otext))
                    break
            if not chosen and options:
                oa = _attrs(options[0][0])
                chosen = oa.get("value", text_of(options[0][1]))
            f.fields[nm] = chosen
        forms.append(f)
    return forms


def _score_form(f: Form) -> int:
    """馬名検索フォームらしさを点数化する."""
    if not f.text_fields:
        return -1
    score = 0
    blob = unicodedata.normalize("NFKC", f.html)
    if "馬名" in blob:
        score += 5
    if "競走馬" in blob:
        score += 3
    if "検索" in blob:
        score += 1
    for nm in f.text_fields:
        low = nm.lower()
        if any(h in low for h in NAME_FIELD_HINTS):
            score += 2
    return score


def _best_name_field(f: Form) -> str:
    for nm in f.text_fields:
        low = nm.lower()
        if any(h in low for h in ("bamei", "uma", "horse")):
            return nm
    for nm in f.text_fields:
        low = nm.lower()
        if any(h in low for h in NAME_FIELD_HINTS):
            return nm
    return f.text_fields[0]


def find_do_action_links(html: str) -> List[Tuple[str, str, str]]:
    """(リンク文字列, path, cname) を列挙する."""
    out: List[Tuple[str, str, str]] = []
    for m in _ANCHOR_RE.finditer(html):
        a = _attrs(m.group(1))
        label = text_of(m.group(2))
        href = a.get("href", "") + " " + a.get("onclick", "")
        dm = DO_ACTION_RE.search(href)
        if dm:
            out.append((label, dm.group(1), dm.group(2)))
    return out


class HorseNotFound(RuntimeError):
    pass


class SearchFormNotFound(RuntimeError):
    pass


def _normalize_name(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    return re.sub(r"[\s　・･]", "", s).upper()


def search_horse(
    client: JraClient,
    horse_name: str,
    entry_pages: Optional[List[str]] = None,
    verbose: bool = False,
) -> Horse:
    """馬名からJRAの競走馬ページを引いて Horse を返す."""
    target = _normalize_name(horse_name)
    last_error: Optional[Exception] = None

    for entry in entry_pages or ENTRY_PAGES:
        try:
            page = client.fetch(entry)
        except Exception as exc:  # ネットワーク/403 など
            last_error = exc
            continue

        forms = [f for f in extract_forms(page.text) if _score_form(f) > 0]
        forms.sort(key=_score_form, reverse=True)
        if verbose:
            print(f"[search] {entry}: 候補フォーム {len(forms)} 件")

        for f in forms:
            field_name = _best_name_field(f)
            data = dict(f.fields)
            data[field_name] = horse_name
            action = f.action or page.url
            try:
                if f.method == "post":
                    res = client.fetch(action, data=data, referer=page.url)
                else:
                    sep = "&" if "?" in action else "?"
                    import urllib.parse as _up

                    res = client.fetch(
                        action + sep + _up.urlencode(data, encoding="utf-8"),
                        referer=page.url,
                    )
            except Exception as exc:
                last_error = exc
                continue

            horse = _resolve_from_result(client, res.text, res.url, target, verbose)
            if horse is not None:
                return horse

    if last_error is not None:
        raise HorseNotFound(
            f"「{horse_name}」の検索に失敗しました。最後のエラー: {last_error}"
        )
    raise HorseNotFound(
        f"「{horse_name}」が JRA の馬名検索で見つかりませんでした。"
        " --url または --cname で直接指定するか、--from-html で保存済みHTMLを渡してください。"
    )


def _resolve_from_result(
    client: JraClient,
    html: str,
    url: str,
    target: str,
    verbose: bool,
) -> Optional[Horse]:
    """検索結果ページ、または直接ヒットした馬ページから Horse を作る."""
    # 検索結果を経ずに馬ページそのものが返ってきた場合
    direct = parse_horse_page(html, url)
    if direct.races and (not target or _normalize_name(direct.name) == target):
        return direct

    links = find_do_action_links(html)
    if verbose:
        print(f"[search] doAction リンク {len(links)} 件")

    exact = [l for l in links if _normalize_name(l[0]) == target]
    partial = [l for l in links if target and target in _normalize_name(l[0])]
    for label, path, cname in exact or partial:
        try:
            page = client.do_action(path, cname, referer=url)
        except Exception:
            continue
        horse = parse_horse_page(page.text, page.url)
        if horse.races:
            if not horse.name:
                horse.name = label
            return horse
    return None


def load_horse_by_cname(client: JraClient, cname: str, path: str = "/JRADB/accessU.html") -> Horse:
    page = client.do_action(path, cname)
    return parse_horse_page(page.text, page.url)


def load_horse_by_url(client: JraClient, url: str) -> Horse:
    page = client.fetch(url)
    return parse_horse_page(page.text, page.url)


def load_horse_from_file(path: str) -> Horse:
    with open(path, "rb") as fh:
        raw = fh.read()
    from .http_client import _decode

    return parse_horse_page(_decode(raw, None), f"file://{path}")
