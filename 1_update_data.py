#!/usr/bin/env python3
"""1단계 — 데이터 받기. 이 파일을 Run 하세요. (PyCharm: Ctrl+Shift+F10)

series.yaml 에 적힌 모든 계열을 받아 data/<이름>.csv 로 저장합니다.

- 파일이 아직 없는 계열은 2001년부터 전체 이력을 자동으로 받습니다.
- 이미 있는 계열은 최근 24개월만 다시 받아 병합합니다. 새 달은 추가되고,
  수정된 값은 덮어쓰면서 data/_changes/ 에 기록됩니다. 지워지는 값은 없으니
  여러 번 실행해도 안전합니다.
- 날짜에 구멍이 있는 파일은 경고만 띄웁니다. 병합은 날짜를 지우지 못하므로,
  그 파일을 직접 지우고 다시 Run 해야 고쳐집니다.

- .env 에 키가 없는 출처(FRED 등)는 건너뜁니다. series.yaml 에서 지울 필요
  없이, 키를 넣으면 다음 Run 부터 알아서 받습니다.

날짜는 건드릴 필요 없습니다. URL 안의 startPrdDe/endPrdDe 는 무시되고
항상 '이번 달까지'로 자동 요청됩니다.
"""
from __future__ import annotations

import csv
import datetime as dt
import sys
from pathlib import Path

import backfill
import pull
from macro_data import config

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

ROOT = Path(__file__).resolve().parent


# 출처 -> .env 에 있어야 하는 키 이름
SOURCE_KEY = {"kosis": "KOSIS_API_KEY", "fred": "FRED_API_KEY"}


def needed_key(spec: dict) -> tuple[str, str] | None:
    """(출처, 키 이름). 알 수 없는 출처면 None."""
    for src, env in SOURCE_KEY.items():
        if src in spec:
            return src, env
    return None


def date_health(path: Path) -> tuple[int, int]:
    """(빠진 달 수, 1일이 아닌 날짜 수). 날짜 파싱이 틀어지면 여기서 드러난다."""
    if not path.exists():
        return 0, 0
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = [r for r in csv.reader(fh)][1:]

    months, odd = [], 0
    for r in rows:
        if not r or not r[0].strip():
            continue
        d = r[0].strip()
        if len(d) >= 10 and d[8:10] != "01":
            odd += 1
        try:
            months.append(int(d[:4]) * 12 + int(d[5:7]) - 1)
        except ValueError:
            pass

    gaps = (max(months) - min(months) + 1 - len(set(months))) if len(months) > 1 else 0
    return gaps, odd


def main() -> None:
    print("=" * 60)
    print("1단계 — 데이터 받기")
    print("=" * 60)

    series = pull.load_series()
    print(f"series.yaml: {len(series)}개 계열")

    # 키가 없는 출처는 아예 건드리지 않는다. FRED 키가 없다고 해서
    # 멀쩡한 KOSIS 계열까지 멈출 이유가 없다.
    usable, skipped = {}, {}
    for name, spec in series.items():
        nk = needed_key(spec)
        if nk is None:
            skipped[name] = "출처 미지정 (kosis/fred 블록 없음)"
        elif not config.has_key(nk[1]):
            skipped[name] = f"{nk[1]} 없음"
        else:
            usable[name] = spec

    if skipped:
        print(f"\n[건너뜀] {len(skipped)}개 계열")
        for name, why in skipped.items():
            print(f"   {name}: {why}")
        missing_keys = sorted({w.replace(" 없음", "") for w in skipped.values()
                               if w.endswith("없음")})
        if missing_keys:
            print(f"   -> .env 에 {', '.join(missing_keys)} 를 넣으면 다음 Run 부터 받습니다.")

    if not usable:
        print("\n받을 수 있는 계열이 없습니다. .env 의 키를 확인하세요.")
        return

    print(f"\n[대상] {len(usable)}개 계열\n")

    failed = []
    fresh = [n for n in usable if not (config.DATA_DIR / f"{n}.csv").exists()]
    if fresh:
        print(f"[전체 이력] 처음 받는 계열 {len(fresh)}개: {', '.join(fresh)}")
        for name in fresh:
            try:
                backfill.refresh_one(name, usable[name], "200101",
                                     dt.date.today().strftime("%Y%m"), 24, 0.5)
            except Exception as exc:
                # 한 계열이 실패해도 나머지는 계속 받는다
                failed.append(name)
                print(f"   [실패] {name}: {type(exc).__name__}: {exc}")
        print()

    rest = [n for n in usable if n not in fresh]
    if rest:
        print(f"[최근 24개월] {len(rest)}개 계열 갱신")
        sys.argv = [sys.argv[0]] + rest
        pull.main()

    if failed:
        print(f"\n[실패] {', '.join(failed)} — 위 메시지를 확인하세요.")

    print()
    bad = []
    for name in series:
        if not (config.DATA_DIR / f"{name}.csv").exists():
            continue
        gaps, odd = date_health(config.DATA_DIR / f"{name}.csv")
        if gaps or odd:
            bad.append((name, gaps, odd))

    if bad:
        print("-" * 60)
        print("[확인 필요] 날짜가 깨진 파일이 있습니다.")
        for name, gaps, odd in bad:
            print(f"   {name}: 빠진 달 {gaps}개, 이상한 날짜 {odd}개")
        print("   병합으로는 고칠 수 없습니다. data/ 에서 해당 .csv 를 지우고")
        print("   이 파일을 다시 Run 하면 전체 이력을 새로 받습니다.")
        print("-" * 60)
    else:
        print("[확인] 받은 계열의 날짜가 모두 정상입니다.")

    print("\n다음: 2_make_report.py 를 Run 하세요.")


if __name__ == "__main__":
    main()
