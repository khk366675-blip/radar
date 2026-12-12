"""Comext DS-045409 screen. Missing observations never count as zero."""

import csv
import io
import re
from pathlib import Path

from .sources import fetch

BASE = "https://ec.europa.eu/eurostat/api/comext/dissemination/sdmx/2.1/data/DS-045409/M.EU27_2020."
PARTNERS = ("KR", "EXT_EU27_2020")
V = "VALUE_IN_EUROS"
W = "QUANTITY_IN_100KG"


def parse_tsv(data, year, q, partner, indicator):
    rows = csv.reader(io.StringIO(data.decode("utf-8-sig")), delimiter="\t")
    months = [m.strip() for m in next(rows)[1:]]
    if months != [f"{year}-{i:02d}" for i in range(3 * q - 2, 3 * q + 1)]:
        raise ValueError("분기 열 검증 실패")
    result = {}
    for line in rows:
        if not line:
            continue
        f, r, p, hs, flow, unit = line[0].split(",")
        if not re.fullmatch("[0-9]{6}", hs):
            continue
        if (f, r, p, flow, unit) != ("M", "EU27_2020", partner, "1", indicator):
            raise ValueError("통계 범위 오류")
        if len(line) != 4 or any(
            not x.strip() or x.strip().startswith(":") for x in line[1:]
        ):
            continue
        result[hs] = [float(v.split()[0]) for v in line[1:]]
    return result


def load(folder, period, offline=False, refresh=False):
    if not re.fullmatch("20[0-9]{2}Q[1-4]", period):
        raise ValueError("예: 2026Q3")
    year, q = int(period[:4]), int(period[-1])
    data = {}
    folder = Path(folder) / period
    folder.mkdir(parents=True, exist_ok=True)
    for metric, years in [(V, [year - 1, year]), (W, range(year - 3, year + 1))]:
        for y in years:
            for p in PARTNERS:
                target = folder / f"{p}_{y}_{metric}.tsv"
                url = (
                    BASE
                    + f"{p}..1.{metric}?format=TSV&startPeriod={y}-{3 * q - 2:02d}&endPeriod={y}-{3 * q:02d}"
                )
                if refresh or not target.exists():
                    if offline:
                        raise ValueError("로컬 원본 없음")
                    print("Comext", p, y, metric, flush=True)
                    raw = fetch(url)
                else:
                    raw = target.read_bytes()
                vals = parse_tsv(raw, y, q, p, metric)
                if not vals:
                    raise ValueError("통계 미발표 또는 누락")
                if refresh or not target.exists():
                    target.write_bytes(raw)
                data[metric, y, p] = vals
    return data


def screen(d, y):
    codes = sorted(
        set.intersection(*(set(v) for (metric, _, _), v in d.items() if metric == V))
    )
    rows = []
    for c in codes:
        a, b, g, h = (d[V, t, p][c] for p in PARTNERS for t in (y - 1, y))
        v, w, m, n = map(sum, (a, b, g, h))
        if min(v, m) <= 0:
            continue
        x, z = w / v - 1, n / m - 1
        if not (
            v >= 5e6
            and w >= 10e6
            and x >= 0.30
            and x - z >= 0.20
            and all(j > i for i, j in zip(a, b))
        ):
            continue
        pairs = [
            tuple(sum(d[W, t, p][c]) if c in d[W, t, p] else None for p in PARTNERS)
            for t in range(y - 3, y + 1)
        ]
        state = "중량 자료 부족"
        share = None
        if all(i is not None and j and j > 0 for i, j in pairs):
            share = [i / j for i, j in pairs]
            high = (
                pairs[-1][0] > max(i for i, j in pairs[:-1])
                and share[-1] - max(share[:-1]) >= 0.01
            )
            state = "2차 통과" if high else "1차만 통과"
        rows.append(
            {
                "hs": c,
                "status": state,
                "change_eur": w - v,
                "kr_eur": w,
                "kr_growth": round(100 * x, 2),
                "ext_growth": round(100 * z, 2),
                "shares_pct": [round(r * 100, 3) for r in share] if share else None,
            }
        )
    return {
        "compared": len(codes),
        "candidates": sorted(rows, key=lambda row: -row["change_eur"]),
    }
