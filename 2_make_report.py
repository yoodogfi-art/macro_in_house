#!/usr/bin/env python3
"""2단계 — 리포트 만들기. 이 파일을 Run 하세요.

research/ 아래의 모든 리서치를 찾아 각각 엑셀 파일 하나씩 만듭니다.
결과: research/<이름>/output/*.xlsx

같은 달 파일이 이미 있으면 덮어쓰지 않고 _2, _3 을 붙입니다. 엑셀에 직접
적어둔 요약과 코멘트가 날아가지 않습니다.

새 리서치를 추가하려면 research/ 아래에 폴더를 만들고 config.py 와
build_table.py 를 넣으면 됩니다. 여기서 자동으로 찾습니다.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

ROOT = Path(__file__).resolve().parent


def main() -> None:
    mods = sorted(p for p in (ROOT / "research").glob("*/build_table.py"))

    if not mods:
        print("research/ 아래에 build_table.py 가 있는 폴더가 없습니다.")
        return

    print("=" * 60)
    print(f"2단계 — 리포트 만들기 ({len(mods)}개 리서치)")
    print("=" * 60)

    failed = []
    for script in mods:
        name = script.parent.name
        print(f"\n--- {name} ---")
        # 리서치마다 자기 config.py 를 import 하므로 이름이 겹친다.
        # 별도 프로세스로 돌려서 서로 섞이지 않게 한다.
        if subprocess.run([sys.executable, str(script)], cwd=ROOT).returncode:
            failed.append(name)

    print()
    if failed:
        print(f"[실패] {', '.join(failed)} — 위 메시지를 확인하세요.")
        print("데이터가 없다면 1_update_data.py 를 먼저 Run 하세요.")
    else:
        print("[완료] 모든 리포트가 만들어졌습니다.")


if __name__ == "__main__":
    main()
