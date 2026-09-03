#!/usr/bin/env python3
"""JRA の馬名検索から戦績・父・母父を取得して脚質(スピード/スタミナ/パワー)を判定する.

使い方:
    python3 keishitsu.py イクイノックス
    python3 keishitsu.py イクイノックス --json --out result.json
    python3 keishitsu.py --from-html saved_horse.html      # 保存済みHTMLから判定
    python3 keishitsu.py イクイノックス --refresh-pedigree # 父・母父を再取得

父・母父の戦績は sires/ 配下に Markdown で保存され、2 回目以降はそちらを優先します。
"""

from __future__ import annotations

import argparse
import json
import sys

from jrakeishitsu.http_client import JraClient
from jrakeishitsu.pipeline import analyze, format_report
from jrakeishitsu.search import HorseNotFound


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="JRA 競走馬の脚質(スピード/スタミナ/パワー)を10点満点で判定します。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("horse", nargs="?", help="対象馬の馬名 (例: イクイノックス)")
    p.add_argument("--url", help="競走馬ページの URL を直接指定する")
    p.add_argument("--cname", help="JRA の doAction cname を直接指定する")
    p.add_argument("--from-html", dest="html_file", help="保存済みの競走馬ページ HTML を使う")

    p.add_argument("--sires-dir", default="sires", help="父・母父 md の保存先 (既定: sires)")
    p.add_argument("--cache-dir", default=".cache_jra", help="HTML キャッシュの保存先")
    p.add_argument("--no-cache", action="store_true", help="HTML キャッシュを使わない")
    p.add_argument("--offline", action="store_true", help="ネットワークを使わずキャッシュのみで動かす")
    p.add_argument(
        "--refresh-pedigree",
        action="store_true",
        help="父・母父の md を無視して JRA から取り直す",
    )
    p.add_argument(
        "--max-races",
        type=int,
        default=20,
        help="レース平均上がり3Fを取りに行く最大レース数 (既定: 20)",
    )
    p.add_argument(
        "--skip-race-average",
        action="store_true",
        help="レース結果ページを取得せず、基準値だけでスピードを採点する(高速)",
    )
    p.add_argument("--sleep", type=float, default=1.0, help="リクエスト間隔(秒, 既定: 1.0)")
    p.add_argument("--json", action="store_true", help="JSON で出力する")
    p.add_argument("--out", help="結果の出力先ファイル")
    p.add_argument("-q", "--quiet", action="store_true", help="進捗ログを出さない")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if not any([args.horse, args.url, args.cname, args.html_file]):
        build_parser().print_help()
        return 2

    client = JraClient(
        cache_dir=args.cache_dir,
        sleep_sec=args.sleep,
        use_cache=not args.no_cache,
        offline=args.offline,
    )

    try:
        result = analyze(
            client,
            name=args.horse,
            url=args.url,
            cname=args.cname,
            html_file=args.html_file,
            sires_dir=args.sires_dir,
            max_races=args.max_races,
            refresh_pedigree=args.refresh_pedigree,
            skip_race_average=args.skip_race_average,
            verbose=not args.quiet,
        )
    except HorseNotFound as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"エラー: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    text = (
        json.dumps(result.as_dict(), ensure_ascii=False, indent=2)
        if args.json
        else format_report(result)
    )
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(f"出力しました: {args.out}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
