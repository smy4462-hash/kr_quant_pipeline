import argparse
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
import FinanceDataReader as fdr
import pandas as pd
import requests
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from db.lake_manager import DataLakeManager

load_dotenv(ROOT_DIR / ".env")

KRX_ENDPOINTS = {
    "KR_KOSPI": "https://data-dbg.krx.co.kr/svc/apis/sto/stk_bydd_trd",
    "KR_KOSDAQ": "https://data-dbg.krx.co.kr/svc/apis/sto/ksq_bydd_trd",
}

OUT_COLS = [
    "date", "ticker", "name", "sect_tp",
    "raw_open", "raw_high", "raw_low", "raw_close",
    "price_change", "fluc_rt", "raw_volume",
    "trading_value", "market_cap", "listed_shares",
]


def _to_int(val) -> int:
    if val is None:
        return 0
    s = str(val).replace(",", "").strip()
    if s in ("", "-"):
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0


def _to_float(val) -> float | None:
    if val is None:
        return None
    s = str(val).replace(",", "").strip()
    if s in ("", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def get_kr_trading_dates(start_str: str, end_str: str) -> list[str]:
    """코스피 지수(KS11, 실패 시 삼성전자) 기준으로 실제 국내 거래일 목록만 추출"""
    for sym in ("KS11", "005930"):
        try:
            df = fdr.DataReader(sym, start_str, end_str)
            if df is not None and not df.empty:
                dates = pd.to_datetime(df.index).strftime("%Y-%m-%d").unique().tolist()
                return sorted(dates)
        except Exception:
            continue
    # 최후 폴백: 평일 전체
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range(start_str, end_str)]


def _call_krx_with_retry(
    session: requests.Session,
    url: str,
    bas_dd: str,
    api_key: str,
    max_retries: int = 4,
) -> list[dict]:
    headers = {"AUTH_KEY": api_key}
    params = {"basDd": bas_dd}

    for attempt in range(1, max_retries + 1):
        try:
            resp = session.get(url, headers=headers, params=params, timeout=20)
            if resp.status_code in (401, 403):
                raise PermissionError(
                    f"KRX API 권한 오류 ({resp.status_code}). "
                    "KRX Open API 마이페이지에서 '유가증권/코스닥 일별매매정보' 승인 상태를 확인하세요."
                )
            resp.raise_for_status()
            data = resp.json()
            return data.get("OutBlock_1", [])
        except PermissionError:
            raise
        except (requests.exceptions.RequestException, ValueError) as e:
            if attempt == max_retries:
                raise
            wait_sec = min(2 * attempt, 10)
            print(f"    [재시도 {attempt}/{max_retries}] {bas_dd} ({type(e).__name__}) -> {wait_sec}초 대기", flush=True)
            time.sleep(wait_sec)
    return []


def parse_krx_daily_rows(rows: list[dict], date_str: str) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=OUT_COLS)

    parsed = []
    for r in rows:
        code = str(r.get("ISU_SRT_CD") or r.get("ISU_CD") or "").strip()
        if not code:
            continue
        if code.isdigit() and len(code) < 6:
            code = code.zfill(6)

        parsed.append({
            "date": date_str,
            "ticker": code,
            "name": str(r.get("ISU_NM", "")).strip(),
            "sect_tp": str(r.get("SECT_TP_NM", "")).strip(),
            "raw_open": _to_int(r.get("TDD_OPNPRC")),
            "raw_high": _to_int(r.get("TDD_HGPRC")),
            "raw_low": _to_int(r.get("TDD_LWPRC")),
            "raw_close": _to_int(r.get("TDD_CLSPRC")),
            "price_change": _to_int(r.get("CMPPREVDD_PRC")),
            "fluc_rt": _to_float(r.get("FLUC_RT")),
            "raw_volume": _to_int(r.get("ACC_TRDVOL")),
            "trading_value": _to_int(r.get("ACC_TRDVAL")),
            "market_cap": _to_int(r.get("MKTCAP")),
            "listed_shares": _to_int(r.get("LIST_SHRS")),
        })

    return pd.DataFrame(parsed, columns=OUT_COLS)


def collect_krx_daily(
    markets: list[str],
    start_str: str,
    end_str: str,
    lake: DataLakeManager,
    chunk_days: int = 30,
    resume: bool = False,
    limit: int | None = None,
    sleep_sec: float = 0.08,
):
    api_key = os.getenv("KRX_API_KEY", "").strip()
    if not api_key:
        raise ValueError(".env 파일에 KRX_API_KEY가 설정되어 있지 않습니다.")

    all_dates = get_kr_trading_dates(start_str, end_str)
    if limit:
        all_dates = all_dates[-limit:]

    session = requests.Session()
    t0 = time.perf_counter()

    for market in markets:
        url = KRX_ENDPOINTS[market]
        ckpt_file = lake.lake_dir / f".done_krx_daily_{market}.txt"
        done_dates: set[str] = set()

        if resume and ckpt_file.exists():
            done_dates = set(ckpt_file.read_text(encoding="utf-8").splitlines())
            target_dates = [d for d in all_dates if d not in done_dates]
            print(f"[{market}] 이어받기 활성화: 완료 {len(done_dates)}일 스킵, 잔여 {len(target_dates)}거래일", flush=True)
        else:
            if not resume and ckpt_file.exists() and limit is None:
                ckpt_file.unlink()
            target_dates = list(all_dates)

        if not target_dates:
            print(f"[{market}] 추가 수집할 잔여 거래일이 없습니다.\n", flush=True)
            continue

        print(f"[{market}] KRX 일별매매정보(시총·거래대금·상장주식수) 수집 시작: {len(target_dates)}거래일 ({target_dates[0]} ~ {target_dates[-1]})", flush=True)
        total_saved = 0
        processed = 0

        for i in range(0, len(target_dates), chunk_days):
            chunk = target_dates[i : i + chunk_days]
            frames = []
            chunk_done = []

            for d in chunk:
                bas_dd = d.replace("-", "")
                rows = _call_krx_with_retry(session, url, bas_dd, api_key)
                df_day = parse_krx_daily_rows(rows, d)
                if not df_day.empty:
                    frames.append(df_day)
                chunk_done.append(d)
                processed += 1
                time.sleep(sleep_sec)

            if frames:
                chunk_df = pd.concat(frames, ignore_index=True)
                lake.write_partitioned_table(chunk_df, "krx_daily", market=market)
                total_saved += len(chunk_df)

            if limit is None:
                with open(ckpt_file, "a", encoding="utf-8") as f:
                    f.write("\n".join(chunk_done) + "\n")

            elapsed = time.perf_counter() - t0
            print(
                f"  - [{market}] 진행 {processed}/{len(target_dates)}거래일 "
                f"(마지막 {chunk[-1]} | 누적 {total_saved:,}행 | 경과 {elapsed:.0f}초)",
                flush=True,
            )

        print(f"[{market}] 완료: 총 {total_saved:,}행 저장\n", flush=True)


def print_krx_daily_summary(lake: DataLakeManager):
    glob_path = (lake.lake_dir / "krx_daily" / "market=*" / "year=*" / "data.parquet").as_posix()
    files = list((lake.lake_dir / "krx_daily").rglob("*.parquet"))
    if not files:
        print("[안내] 저장된 krx_daily 파일이 없습니다.")
        return

    summary = lake.con.execute(
        f"""
        SELECT market,
               COUNT(DISTINCT ticker) AS 종목수,
               COUNT(DISTINCT date) AS 거래일수,
               COUNT(*) AS 총행수,
               MIN(date) AS 시작일,
               MAX(date) AS 종료일
        FROM read_parquet('{glob_path}', hive_partitioning=true, union_by_name=true)
        GROUP BY market
        ORDER BY market
        """
    ).df()
    print("================ [v2 KRX 일별매매정보 적재 현황] ================")
    print(summary.to_string(index=False))
    print(f"• 전체 data_lake/ 용량: {lake.get_lake_size_mb():.2f} MB")


def main():
    parser = argparse.ArgumentParser(description="v2 KRX Open API 국내 전 종목 일별매매정보(시총·거래대금·상장주식수) 수집기")
    parser.add_argument("--market", choices=["KR_KOSPI", "KR_KOSDAQ", "ALL"], default="ALL")
    parser.add_argument("--start-date", type=str, default=None, help="시작일 (예: 2010-01-01)")
    parser.add_argument("--end-date", type=str, default=None, help="종료일 (기본 오늘)")
    parser.add_argument("--days", type=int, default=7, help="--start-date 미지정 시 최근 N일 수집")
    parser.add_argument("--limit", type=int, default=None, help="테스트용 최근 N거래일만 수집 (예: 5)")
    parser.add_argument("--resume", action="store_true", help="체크포인트부터 이어받기")
    args = parser.parse_args()

    end_dt = datetime.strptime(args.end_date, "%Y-%m-%d") if args.end_date else datetime.now()
    if args.start_date:
        start_str = args.start_date
    else:
        start_str = (end_dt - timedelta(days=args.days)).strftime("%Y-%m-%d")
    end_str = end_dt.strftime("%Y-%m-%d")

    markets = ["KR_KOSPI", "KR_KOSDAQ"] if args.market == "ALL" else [args.market]
    lake = DataLakeManager()
    collect_krx_daily(markets, start_str, end_str, lake, resume=args.resume, limit=args.limit)
    print_krx_daily_summary(lake)


if __name__ == "__main__":
    main()