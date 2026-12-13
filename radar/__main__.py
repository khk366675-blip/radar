import json
import sys
from argparse import ArgumentParser
from pathlib import Path

from . import business, changes, contracts, customs, financials, keys
from .collect import collect
from .report import report
from .trade import load, screen


def main():
    p = ArgumentParser(description="Radar · 국내 상장사 리서치")
    p.add_argument(
        "mode",
        choices=[
            "daily",
            "trade",
            "report",
            "keys",
            "forget",
            "contracts",
            "market",
            "focus",
            "customs",
            "business",
            "changes",
            "interim",
            "auto",
            "attention",
        ],
    )
    p.add_argument("--data", type=Path, default=Path("data"))
    p.add_argument("--days", type=int, default=7)
    p.add_argument(
        "--ask-key", action="store_true", help="키 입력 및 연결 확인 후 수집"
    )
    p.add_argument("--refresh-customs", action="store_true", help="관세청 캐시 갱신")
    p.add_argument("--pdf", action="store_true", help="KIND PDF 다운로드 및 중복 검사")
    p.add_argument("--limit", type=int, help="기업 수 (17번 기본 전체, 수동 기본 60)")
    p.add_argument("--quarter", help="예: 2026Q3")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true")
    group.add_argument("--refresh", action="store_true")
    args = p.parse_args()
    auto_limit = args.limit
    if args.limit is None:
        args.limit = 60
    if not 1 <= args.limit <= 5000:
        p.error("--limit 범위는 1~5000")
    if not 1 <= args.days <= 31:
        p.error("--days 범위는 1~31")
    if args.mode != "trade" and (
        args.offline
        or args.refresh
        or (args.quarter and args.mode not in {"market", "focus"})
    ):
        p.error(
            "--offline 및 --refresh는 trade 전용, --quarter는 trade, market, focus 전용"
        )
    root = args.data
    rc = 0
    if args.mode == "forget":
        keys.delete_saved()
        return 0
    if args.mode in ("daily", "keys", "customs"):
        try:
            portal = keys.configure(args.ask_key or args.mode == "keys")
            if (
                args.mode == "keys"
                and input("지금 일일 수집을 시작할까요? [y/N] ").strip().lower() != "y"
            ):
                return 0
        except (KeyboardInterrupt, EOFError, RuntimeError, Warning):
            print("\n입력을 중단했습니다. 일반 터미널에서 실행하세요.")
            return 1
        if portal:
            try:
                summary = customs.run(root, portal, refresh=args.refresh_customs)
                print(customs.summary_text(summary))
                if summary["errors"]:
                    print("첫 미확인 사유 ·", next(iter(summary["errors"].values())))
                    rc = 2
            except Exception:
                print("관세청 수집 중단 · 기존 데이터와 저장 위치를 확인하세요.")
                rc = 2
        else:
            print("공공데이터포털 키 미설정 · 관세청 수집 생략")
            if args.mode == "customs":
                print("2번에서 키를 등록하세요.")
                return 1
    if args.mode in ("daily", "keys"):
        stats = collect(root, args.days, args.pdf)
        if any(v[0].startswith("오류") for v in stats.values()):
            rc = 2
        if stats.get("dart", [""])[0] == "정상":
            rc = max(rc, financials.run(root, "market", args.days))
    if args.mode == "attention" or (
        args.mode in ("daily", "keys") and (root / "attention.json").is_file()
    ):
        from . import attention
        try:
            if args.mode == "attention":
                portal = keys.configure(False)
            rc = max(rc, attention.run(root, portal))
        except (OSError, ValueError):
            print("거래 관심도 갱신 실패 · 기존 결과 유지")
            rc = 2
    automated = args.mode == "auto" or (
        args.mode in ("daily", "keys") and (root / "business" / "auto.json").is_file()
    )
    if automated:
        from . import auto
        if args.mode == "auto":
            keys.configure(False)
        try:
            status = auto.run(root, auto_limit if args.mode == "auto" else 20)
            if status == 1 and args.mode == "auto":
                return 1
            if status:
                rc = 2
        except Exception as exc:
            print("자동 수집 중단 · 저장 기록 유지 ·", type(exc).__name__)
            rc = 2
    if args.mode == "business" or (not automated and
        args.mode in ("daily", "keys") and (root / "business" / "index.json").exists()
    ):
        if args.mode == "business":
            keys.configure(False)
        try:
            status = business.run(root, args.limit if args.mode == "business" else 20)
            if status == 1 and args.mode == "business":
                return 1
            if status:
                rc = 2
        except Exception as ex:
            print("사업 내용 수집 중단 · 이전 결과 유지", type(ex).__name__)
            rc = 2
    if args.mode == "changes" or (not automated and
        args.mode in ("daily", "keys") and (root / "business" / "changes.json").exists()
    ):
        if args.mode == "changes":
            keys.configure(False)
        try:
            status = changes.run(root, args.limit if args.mode == "changes" else 20)
            if status == 1 and args.mode == "changes":
                return 1
            if status:
                rc = 2
        except Exception as ex:
            print("연간 비교 중단 · 14번 자료 유지", type(ex).__name__)
            rc = 2
    if args.mode == "interim":
        from . import continuity
        keys.configure(False)
        try:
            rc = continuity.resume(root, args.limit)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            print("분기 대조 중단 · 연간 결과 유지 ·", type(exc).__name__)
            rc = 2
    if args.mode in {"market", "focus"}:
        if args.mode == "market":
            keys.configure(False)
        rc = financials.run(root, args.mode, args.days, args.quarter, refresh=True)
    if args.mode == "contracts":
        rc = contracts.from_saved_list(root, args.days)
        if rc == 1:
            return rc
    if args.mode == "trade":
        if not args.quarter:
            p.error("--quarter 필요")
        t = screen(
            load(root / "trade", args.quarter, args.offline, args.refresh),
            int(args.quarter[:4]),
        )
        t["period"] = args.quarter
        (root / "trade.json").write_text(
            json.dumps(t, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print("비교 품목", t["compared"], "후보", len(t["candidates"]))
    report(root, args.days)
    print((root / "report.html").resolve())
    if args.mode == "keys" and sys.platform == "win32":
        import os

        os.startfile(str((root / "report.html").resolve()))
    return rc


if __name__ == "__main__":
    sys.exit(main())
