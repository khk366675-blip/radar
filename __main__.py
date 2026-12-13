"""Radar single-file launcher. No downloads, installations or data migrations."""

import os
import subprocess
import sys
from pathlib import Path


def settings():
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / ".local" / "share") / "Radar"


def valid(folder):
    return (folder / "radar.db").is_file() and (folder / "radar.db").stat().st_size > 0


def choose():
    home = settings()
    default = home / "data"
    print(
        "기존 수집 기록을 계속 쓰려면 실행했던 Radar 폴더의 data 안에서 report.html을 선택하세요."
    )
    print("1  기존 보고서 선택     2  기본 저장 위치 사용     Enter  취소")
    answer = input("> ").strip()
    if answer == "1":
        try:
            from tkinter import Tk, filedialog

            root = Tk()
            root.withdraw()
            try:
                picked = filedialog.askopenfilename(
                    title="Radar의 data 폴더에서 report.html을 선택하세요",
                    filetypes=[("Radar", "report.html"), ("HTML", "*.html")],
                )
            finally:
                root.destroy()
        except (ImportError, RuntimeError, OSError):
            picked = (
                input("기존 report.html 전체 경로를 입력하세요 > ").strip().strip('"')
            )
        if not picked:
            return None
        p = Path(picked).resolve()
        if p.name.lower() != "report.html" or not p.is_file() or not valid(p.parent):
            print(
                "report.html과 radar.db가 함께 있는 폴더를 선택하세요. 위치를 변경하지 않았습니다."
            )
            return None
        data = p.parent
    elif answer == "2":
        data = default
        data.mkdir(parents=True, exist_ok=True)
    else:
        return None
    home.mkdir(exist_ok=True, parents=True)
    tmp = home / "data-location.tmp"
    tmp.write_text(str(data), encoding="utf-8")
    tmp.replace(home / "data-location.txt")
    return data


def location():
    config = settings() / "data-location.txt"
    if config.is_file():
        data = Path(config.read_text(encoding="utf-8").strip())
        if data.is_absolute() and (
            valid(data) or (data == settings() / "data" and data.is_dir())
        ):
            return data
        print("저장한 위치에서 기존 데이터를 찾지 못했습니다. 위치를 다시 선택하세요.")
    return choose()


def show(path, select=False):
    if not path.exists():
        print("보고서가 아직 없습니다. 1번을 실행하세요.")
    elif sys.platform == "win32":
        if select:
            subprocess.Popen(["explorer.exe", "/select,", str(path)])
        else:
            os.startfile(str(path))
    else:
        print(path)


def menu():
    data = location()
    if data is None:
        return
    while True:
        print("\nRADAR  0.9.0   |   수집 기록", data)
        print("1  일일 수집                 2  API 키 설정 및 확인")
        print("3  KIND PDF 포함 수집        4  최근 보고서 열기")
        print("5  저장된 키 삭제            6  탐색기에서 보고서 찾기")
        print("7  저장 위치 변경            8  EU 분기 통계 갱신")
        print("9  기존 자료로 보고서 재생성  10  저장한 공시의 공급계약 분석")
        print("11 전 종목 분기 실적 갱신     12  공급계약 기업 실적·현금흐름")
        print("13 관세청 수출만 재시도       14 사업 내용 60개사 이어서 수집")
        print("15 연간 60곳 + 분기 대조      16 분기 대조만 이어서 실행")
        print("17 전 종목 자동 수집·이어서 실행 (14~16)")
        print("18 시장 관심도 갱신 (25거래일)                        0 종료")
        choice = input("> ").strip()
        report = data / "report.html"
        if choice in {"0", ""}:
            return
        if choice in {"4", "6"}:
            show(report, choice == "6")
            continue
        if choice == "7":
            data = choose() or data
            continue
        if choice not in {
            "1",
            "2",
            "3",
            "5",
            "8",
            "9",
            "10",
            "11",
            "12",
            "13",
            "14",
            "15",
            "16",
            "17",
            "18",
        }:
            continue
        mode = {
            "1": "daily",
            "2": "keys",
            "3": "daily",
            "5": "forget",
            "8": "trade",
            "9": "report",
            "10": "contracts",
            "11": "market",
            "12": "focus",
            "13": "customs",
            "14": "business",
            "15": "changes",
            "16": "interim",
            "17": "auto",
            "18": "attention",
        }[choice]
        command = [
            sys.executable,
            "-X",
            "utf8",
            str(Path(sys.argv[0]).resolve()),
            mode,
            "--data",
            str(data),
        ]
        if choice == "8":
            import re

            q = input("조회할 분기 (예 2026Q3) > ").strip().upper()
            if not re.fullmatch(r"20[0-9]{2}Q[1-4]", q):
                print("연도와 분기를 확인하세요.")
                continue
            command.extend(["--quarter", q, "--refresh"])
        if choice == "3":
            command.append("--pdf")
        try:
            status = subprocess.run(command, check=False).returncode
        except KeyboardInterrupt:
            if mode != "auto":
                raise
            print("자동 실행 중단 요청 · 저장이 끝난 뒤 17번으로 이어서 실행하세요.")
            return
        if status == 2:
            print("일부 자료가 누락됐습니다. 보고서에서 수집 상태를 확인하세요.")
        elif status:
            print("실행을 마치지 못했습니다. 4번은 이전 보고서를 엽니다.")
        if mode in {
            "daily",
            "trade",
            "report",
            "contracts",
            "market",
            "focus",
            "customs",
            "business",
            "changes",
            "interim",
            "auto",
            "attention",
        } and status in {0, 2}:
            show(report)


if __name__ == "__main__":
    if sys.version_info < (3, 10):
        input("Python 3.10 이상이 필요합니다. Enter를 눌러 종료하세요.")
        raise SystemExit(1)
    if len(sys.argv) > 1:
        from radar.__main__ import main

        raise SystemExit(main())
    try:
        menu()
    except (KeyboardInterrupt, EOFError):
        pass
    except Exception as exc:
        print(
            "실행 오류",
            type(exc).__name__,
            "· 데이터 폴더와 Python 설치 상태를 확인하세요.",
        )
        input("Enter를 눌러 종료하세요.")
