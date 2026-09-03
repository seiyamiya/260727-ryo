"""JRA サイト用の最小 HTTP クライアント.

JRA のページ遷移は `javascript:doAction('/JRADB/accessU.html', '<cname>')` という
形式のリンクを POST で叩くのが基本なので、Cookie を保持したセッションが要る。

外部依存は任意。requests があれば使い、無ければ標準ライブラリ urllib で動く。
取得した HTML はディスクにキャッシュするので、2 回目以降は速いしサイトにも優しい。
"""

from __future__ import annotations

import gzip
import hashlib
import io
import os
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Dict, Optional

try:  # pragma: no cover - 環境依存
    import requests  # type: ignore

    _HAS_REQUESTS = True
except Exception:  # pragma: no cover
    requests = None  # type: ignore
    _HAS_REQUESTS = False

import urllib.request
import urllib.error
import http.cookiejar

BASE = "https://www.jra.go.jp"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

_META_CHARSET = re.compile(
    rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_\-]+)""", re.I
)


def _decode(raw: bytes, header_charset: Optional[str]) -> str:
    """meta charset / HTTP ヘッダ / 総当たりの順で文字コードを決めてデコードする."""
    candidates = []
    m = _META_CHARSET.search(raw[:4096])
    if m:
        candidates.append(m.group(1).decode("ascii", "ignore"))
    if header_charset:
        candidates.append(header_charset)
    candidates += ["utf-8", "cp932", "euc_jp", "shift_jis"]

    seen = set()
    for enc in candidates:
        key = enc.lower().replace("-", "_")
        if not enc or key in seen:
            continue
        seen.add(key)
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


@dataclass
class Response:
    url: str
    text: str
    status: int = 200


@dataclass
class JraClient:
    """Cookie 付きセッション + ディスクキャッシュ."""

    cache_dir: str = ".cache_jra"
    sleep_sec: float = 1.0
    timeout: int = 30
    use_cache: bool = True
    offline: bool = False
    _last_request_at: float = field(default=0.0, repr=False)
    _session: object = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.cache_dir:
            os.makedirs(self.cache_dir, exist_ok=True)
        if _HAS_REQUESTS:
            s = requests.Session()  # type: ignore[union-attr]
            s.headers.update({"User-Agent": USER_AGENT})
            self._session = s
        else:
            jar = http.cookiejar.CookieJar()
            self._session = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(jar)
            )

    # ------------------------------------------------------------------ cache
    def _cache_path(self, method: str, url: str, data: Optional[Dict[str, str]]) -> str:
        key = f"{method}|{url}|{sorted((data or {}).items())}"
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        return os.path.join(self.cache_dir, f"{digest}.html.gz")

    def _read_cache(self, path: str) -> Optional[str]:
        if not (self.use_cache and os.path.exists(path)):
            return None
        try:
            with gzip.open(path, "rb") as fh:
                return fh.read().decode("utf-8")
        except OSError:
            return None

    def _write_cache(self, path: str, text: str) -> None:
        if not self.use_cache or not self.cache_dir:
            return
        try:
            with gzip.open(path, "wb") as fh:
                fh.write(text.encode("utf-8"))
        except OSError:
            pass

    # ----------------------------------------------------------------- polite
    def _throttle(self) -> None:
        wait = self.sleep_sec - (time.time() - self._last_request_at)
        if wait > 0:
            time.sleep(wait)
        self._last_request_at = time.time()

    # ------------------------------------------------------------------ fetch
    def fetch(
        self,
        url: str,
        data: Optional[Dict[str, str]] = None,
        referer: Optional[str] = None,
    ) -> Response:
        """GET (data=None) または POST。キャッシュがあればそれを返す。"""
        url = urllib.parse.urljoin(BASE, url)
        method = "POST" if data is not None else "GET"
        cpath = self._cache_path(method, url, data)

        cached = self._read_cache(cpath)
        if cached is not None:
            return Response(url=url, text=cached)

        if self.offline:
            raise OfflineError(
                f"offline モードですがキャッシュがありません: {method} {url}"
            )

        self._throttle()
        headers = {"User-Agent": USER_AGENT}
        if referer:
            headers["Referer"] = referer

        if _HAS_REQUESTS:
            sess = self._session
            if method == "POST":
                r = sess.post(url, data=data, headers=headers, timeout=self.timeout)  # type: ignore[attr-defined]
            else:
                r = sess.get(url, headers=headers, timeout=self.timeout)  # type: ignore[attr-defined]
            text = _decode(r.content, r.encoding)
            resp = Response(url=r.url, text=text, status=r.status_code)
        else:
            body = (
                urllib.parse.urlencode(data, encoding="utf-8").encode("ascii")
                if data is not None
                else None
            )
            if body is not None:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            req = urllib.request.Request(url, data=body, headers=headers, method=method)
            with self._session.open(req, timeout=self.timeout) as fh:  # type: ignore[attr-defined]
                raw = fh.read()
                charset = fh.headers.get_content_charset()
                resp = Response(url=fh.geturl(), text=_decode(raw, charset), status=fh.status)

        self._write_cache(cpath, resp.text)
        return resp

    def do_action(self, path: str, cname: str, referer: Optional[str] = None) -> Response:
        """JRA の doAction 相当。cname を POST してページを取る。"""
        return self.fetch(path, data={"cname": cname}, referer=referer)


class OfflineError(RuntimeError):
    """offline モードでキャッシュが無かったときに送出."""
