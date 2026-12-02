import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
PYTHON = sys.executable


def _run(cmd: list[str], title: str) -> bool:
    print(f"\n{'=' * 68}")
    print(f"  [실행] {title}")
    print(f"  명령어: {' '.join(cmd)}")
    print(f"{'=' * 68}")
    res = subprocess.run(cmd, cwd=str(ROOT_DIR))
    if res.returncode != 0:
        print(f"  [경고] '{title}' 실행 중 오류 발생 (종료코드: {res.returncode})")
        return False
    return True


def _ask_days(default_days: int = 7) -> int:
    raw = input(f"▶ 몇 일 치를 수집할까요? (엔터 시 최근 {default_days}일): ").strip()
    if not raw:
        return default_days
    try:
        return max(1, int(raw))
    except ValueError:
        print(f"  [안내] 숫자가 아니므로 기본값 {default_days}일로 진행합니다.")
        return default_days


def run_menu():
    print("=" * 68)
    print("  [KR Quant Data Lake] 수동 데이터 최신화 업데이터")
    print("=" * 68)

    while True:
        print("\n업데이트할 항목을 선택하세요:")
        print("  1. 전체 빠른 최신화 (주가 + KRX일별 + 공시 + 심리지표) [추천]")
        print("  2. 수정주가(OHLCV)만 최신화 (국내 전종목 + US S&P500)")
        print("  3. KRX 일별매매정보만 최신화 (시총·거래대금·등락률)")
        print("  4. OpenDART 공시·자사주만 최신화")
        print("  5. 심리지표만 최신화 (VIX·환율·VKOSPI·옵션PCR)")
        print("  6. 당해 연도 재무제표 + Mart 최신화")
        print("  7. Hugging Face 원격 내려받기만 (HF Pull)")
        print("  8. Hugging Face 원격 백업만 (HF Push)")
        print("  q. 종료")

        choice = input("\n▶ 번호 선택: ").strip().lower()
        if choice in ("q", "quit", "exit"):
            print("업데이터를 종료합니다.")
            break

        if choice == "7":
            _run([PYTHON, "db/hf_sync.py", "--pull"], "Hugging Face 최신 데이터 내려받기")
            continue

        if choice == "8":
            _run(
                [PYTHON, "db/hf_sync.py", "--sync-sentiment", "--push", "--message", "chore(manual): sync local lake"],
                "Hugging Face 원격 백업",
            )
            continue

        if choice not in ("1", "2", "3", "4", "5", "6"):
            print("[안내] 1~8 또는 q를 입력해 주세요.")
            continue

        sync_hf = input("▶ 수집 전/후 Hugging Face와 자동 동기화할까요? (엔터: 예 / n: 로컬만): ").strip().lower() != "n"

        if sync_hf:
            _run([PYTHON, "db/hf_sync.py", "--pull"], "사전 안전 동기화 (HF Pull)")

        today = datetime.now()

        if choice in ("1", "2", "3", "4"):
            days = _ask_days(default_days=7)
            start_str = (today - timedelta(days=days)).strftime("%Y-%m-%d")

        if choice in ("1", "2"):
            _run(
                [PYTHON, "collectors/v2_market_collector.py", "--market", "ALL", "--days", str(days)],
                f"수정주가(OHLCV) 최근 {days}일 수집",
            )

        if choice in ("1", "3"):
            _run(
                [PYTHON, "collectors/v2_krx_daily_collector.py", "--market", "ALL", "--start-date", start_str],
                f"KRX 일별매매정보 ({start_str} ~) 수집",
            )

        if choice in ("1", "4"):
            _run(
                [PYTHON, "collectors/v2_dart_collector.py", "--days", str(days)],
                f"OpenDART 전종목 공시 최근 {days}일 수집",
            )

        if choice in ("1", "5"):
            _run([PYTHON, "collectors/sentiment_collector.py"], "글로벌 심리지표(VIX·환율·HV20) 수집")
            _run([PYTHON, "collectors/krx_deriv_collector.py"], "KRX 파생 심리지표(VKOSPI·PCR) 수집")

        if choice == "6":
            cur_year = str(today.year)
            _run(
                [PYTHON, "collectors/v2_financial_collector.py", "--start-year", cur_year, "--end-year", cur_year],
                f"{cur_year}년 재무제표 Raw 수집",
            )
            _run([PYTHON, "analysis/build_financial_mart.py"], "재무제표 Mart 재구축")

        if sync_hf:
            _run(
                [
                    PYTHON, "db/hf_sync.py", "--sync-sentiment", "--push",
                    "--message", f"chore(manual): update menu {choice} ({today.strftime('%Y-%m-%d')})",
                ],
                "수집 완료 후 원격 백업 (HF Push)",
            )

        print("\n[완료] 선택한 데이터 최신화 작업이 끝났습니다!")


if __name__ == "__main__":
    run_menu()