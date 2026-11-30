import os
import re
import sys
from datetime import datetime
from pathlib import Path
import duckdb
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

LAKE_DIR = ROOT_DIR / "data_lake"
EXPORT_DIR = ROOT_DIR / "exports"


def _has_parquet(sub_dir: str) -> bool:
    target = LAKE_DIR / sub_dir
    return target.exists() and any(target.rglob("*.parquet"))


def _normalize_date(raw: str) -> str | None:
    """'20100101', '2010-01-01', '2010.01.01' 등을 'YYYY-MM-DD'로 통일"""
    s = raw.strip()
    if not s:
        return None
    digits = re.sub(r"[^0-9]", "", s)
    if len(digits) != 8:
        raise ValueError("날짜 형식이 올바르지 않습니다. (예: 2010-01-01 또는 20100101)")
    dt = datetime.strptime(digits, "%Y%m%d")
    return dt.strftime("%Y-%m-%d")


def _safe_filename(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", text).strip()


def get_latest_dates(con: duckdb.DuckDBPyConnection) -> str:
    """현재 로컬 data_lake의 주가 및 KRX 일별매매정보 최신 날짜 조회"""
    parts = []
    if _has_parquet("ohlcv"):
        ohlcv_glob = (LAKE_DIR / "ohlcv" / "market=*" / "year=*" / "data.parquet").as_posix()
        row = con.execute(
            f"SELECT MAX(date) FROM read_parquet('{ohlcv_glob}', hive_partitioning=true, union_by_name=true)"
        ).fetchone()
        if row and row[0]:
            parts.append(f"주가 {row[0]}")

    if _has_parquet("krx_daily"):
        krx_glob = (LAKE_DIR / "krx_daily" / "market=*" / "year=*" / "data.parquet").as_posix()
        row = con.execute(
            f"SELECT MAX(date) FROM read_parquet('{krx_glob}', hive_partitioning=true, union_by_name=true)"
        ).fetchone()
        if row and row[0]:
            parts.append(f"KRX일별 {row[0]}")

    return " | ".join(parts) if parts else "데이터 없음"


def load_master_catalog(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """universe 및 krx_daily에서 검색 가능한 전체 종목(상장폐지 포함) 카탈로그 생성"""
    frames = []

    if _has_parquet("universe"):
        uni_glob = (LAKE_DIR / "universe" / "market=*" / "data.parquet").as_posix()
        u = con.execute(
            f"""
            SELECT ticker, name, market
            FROM read_parquet('{uni_glob}', hive_partitioning=true, union_by_name=true)
            WHERE market IN ('KR_KOSPI', 'KR_KOSDAQ', 'US_SP500')
            """
        ).df()
        frames.append(u)

    if _has_parquet("krx_daily"):
        krx_glob = (LAKE_DIR / "krx_daily" / "market=*" / "year=*" / "data.parquet").as_posix()
        k = con.execute(
            f"""
            SELECT ticker,
                   arg_max(name, date) AS name,
                   arg_max(market, date) AS market
            FROM read_parquet('{krx_glob}', hive_partitioning=true, union_by_name=true)
            WHERE name IS NOT NULL AND name <> ''
            GROUP BY ticker
            """
        ).df()
        frames.append(k)

    if not frames:
        return pd.DataFrame(columns=["ticker", "name", "market"])

    cat = pd.concat(frames, ignore_index=True)
    cat["ticker"] = cat["ticker"].astype(str).str.strip()
    cat["name"] = cat["name"].astype(str).str.strip()
    cat = cat.drop_duplicates(subset=["ticker"], keep="first").reset_index(drop=True)
    return cat


def sync_from_huggingface(con: duckdb.DuckDBPyConnection) -> tuple[duckdb.DuckDBPyConnection, pd.DataFrame]:
    """Hugging Face Datasets에서 최신 data_lake 내려받기 후 DuckDB 및 종목 목록 새로고침"""
    print("\n[원격 동기화] Hugging Face에서 최신 데이터를 내려받는 중...")
    con.close()
    try:
        from db.hf_sync import pull_lake
        pull_lake()
    except Exception as e:
        print(f"[동기화 실패] {e}")
        print("  -> .env 파일의 HF_TOKEN / HF_REPO_ID 설정과 인터넷 연결을 확인해 주세요.")

    new_con = duckdb.connect()
    new_catalog = load_master_catalog(new_con)
    print(f"[갱신 완료] 검색 가능 종목: {len(new_catalog):,}개 | 최신 기준일: {get_latest_dates(new_con)}\n")
    return new_con, new_catalog


def resolve_tickers(raw_input: str, catalog: pd.DataFrame) -> list[dict]:
    """사용자 입력(종목명/코드 쉼표 구분)을 정확한 (ticker, name, market) 리스트로 매칭"""
    tokens = [t.strip() for t in re.split(r"[,;\n]+", raw_input) if t.strip()]
    resolved = []
    seen = set()

    for tok in tokens:
        tok_upper = tok.upper()
        exact = catalog[
            (catalog["ticker"].str.upper() == tok_upper)
            | (catalog["name"].str.upper() == tok_upper)
        ]

        if len(exact) == 1:
            row = exact.iloc[0].to_dict()
            if row["ticker"] not in seen:
                seen.add(row["ticker"])
                resolved.append(row)
            continue

        candidates = exact if len(exact) > 1 else catalog[
            catalog["name"].str.contains(re.escape(tok), case=False, na=False)
            | catalog["ticker"].str.contains(re.escape(tok), case=False, na=False)
        ]

        if candidates.empty:
            print(f"  [미발견] '{tok}'에 해당하는 종목을 찾지 못해 건너뜁니다.")
            continue

        if len(candidates) == 1:
            row = candidates.iloc[0].to_dict()
            print(f"  [자동매칭] '{tok}' -> {row['name']} ({row['ticker']}, {row['market']})")
            if row["ticker"] not in seen:
                seen.add(row["ticker"])
                resolved.append(row)
            continue

        candidates = candidates.head(15).reset_index(drop=True)
        print(f"\n  '{tok}' 검색 결과가 여러 개입니다. 번호를 선택하세요 (0: 건너뜀, 쉼표로 복수 선택 가능):")
        for idx, r in candidates.iterrows():
            print(f"    {idx + 1}. {r['name']} ({r['ticker']}) [{r['market']}]")

        pick_str = input("  ▶ 번호 선택: ").strip()
        if not pick_str or pick_str == "0":
            continue
        for p in re.split(r"[, ]+", pick_str):
            if p.isdigit():
                n = int(p)
                if 1 <= n <= len(candidates):
                    row = candidates.iloc[n - 1].to_dict()
                    if row["ticker"] not in seen:
                        seen.add(row["ticker"])
                        resolved.append(row)

    return resolved


def query_export_data(
    con: duckdb.DuckDBPyConnection,
    selected: list[dict],
    start_date: str | None,
    end_date: str | None,
) -> pd.DataFrame:
    """선택된 종목·기간의 수정주가(ohlcv) + KRX 추가지표(krx_daily) 통합 조회"""
    tickers_sql = ", ".join("'" + item["ticker"].replace("'", "''") + "'" for item in selected)

    date_clauses = []
    if start_date:
        date_clauses.append(f"date >= '{start_date}'")
    if end_date:
        date_clauses.append(f"date <= '{end_date}'")
    date_where = (" AND " + " AND ".join(date_clauses)) if date_clauses else ""

    has_ohlcv = _has_parquet("ohlcv")
    has_krx = _has_parquet("krx_daily")

    if has_ohlcv and has_krx:
        ohlcv_glob = (LAKE_DIR / "ohlcv" / "market=*" / "year=*" / "data.parquet").as_posix()
        krx_glob = (LAKE_DIR / "krx_daily" / "market=*" / "year=*" / "data.parquet").as_posix()
        sql = f"""
        WITH o AS (
            SELECT date, ticker, market, open, high, low, close, volume
            FROM read_parquet('{ohlcv_glob}', hive_partitioning=true, union_by_name=true)
            WHERE market IN ('KR_KOSPI', 'KR_KOSDAQ', 'US_SP500')
              AND ticker IN ({tickers_sql}) {date_where}
            QUALIFY ROW_NUMBER() OVER (PARTITION BY ticker, date ORDER BY market DESC) = 1
        ),
        k AS (
            SELECT date, ticker, market, name, sect_tp,
                   raw_open, raw_high, raw_low, raw_close,
                   price_change, fluc_rt, raw_volume,
                   trading_value, market_cap, listed_shares
            FROM read_parquet('{krx_glob}', hive_partitioning=true, union_by_name=true)
            WHERE ticker IN ({tickers_sql}) {date_where}
            QUALIFY ROW_NUMBER() OVER (PARTITION BY ticker, date ORDER BY market DESC) = 1
        )
        SELECT
            COALESCE(o.date, k.date) AS date,
            COALESCE(o.market, k.market) AS market,
            COALESCE(o.ticker, k.ticker) AS ticker,
            k.name AS krx_name,
            k.sect_tp,
            o.open AS adj_open,
            o.high AS adj_high,
            o.low AS adj_low,
            o.close AS adj_close,
            o.volume AS adj_volume,
            k.raw_open,
            k.raw_high,
            k.raw_low,
            k.raw_close,
            k.price_change,
            k.fluc_rt,
            k.raw_volume,
            k.trading_value,
            k.market_cap,
            k.listed_shares
        FROM o
        FULL OUTER JOIN k
          ON o.date = k.date AND o.ticker = k.ticker
        ORDER BY ticker, date
        """
    elif has_ohlcv:
        ohlcv_glob = (LAKE_DIR / "ohlcv" / "market=*" / "year=*" / "data.parquet").as_posix()
        sql = f"""
        SELECT date, market, ticker,
               open AS adj_open, high AS adj_high, low AS adj_low, close AS adj_close, volume AS adj_volume
        FROM read_parquet('{ohlcv_glob}', hive_partitioning=true, union_by_name=true)
        WHERE market IN ('KR_KOSPI', 'KR_KOSDAQ', 'US_SP500')
          AND ticker IN ({tickers_sql}) {date_where}
        QUALIFY ROW_NUMBER() OVER (PARTITION BY ticker, date ORDER BY market DESC) = 1
        ORDER BY ticker, date
        """
    else:
        raise FileNotFoundError("data_lake/ohlcv/ 폴더에 주가 데이터가 없습니다. '0'을 입력해 원격 동기화를 먼저 진행하세요.")

    df = con.execute(sql).df()
    if df.empty:
        return df

    name_map = {item["ticker"]: item["name"] for item in selected}
    if "krx_name" in df.columns:
        df["name"] = df["krx_name"].fillna(df["ticker"].map(name_map))
        df = df.drop(columns=["krx_name"])
    else:
        df["name"] = df["ticker"].map(name_map)

    rename_map = {
        "date": "날짜",
        "market": "시장",
        "ticker": "종목코드",
        "name": "종목명",
        "sect_tp": "소속부",
        "adj_open": "수정시가",
        "adj_high": "수정고가",
        "adj_low": "수정저가",
        "adj_close": "수정종가",
        "adj_volume": "거래량",
        "raw_open": "원시가",
        "raw_high": "원고가",
        "raw_low": "원저가",
        "raw_close": "원종가",
        "price_change": "전일대비",
        "fluc_rt": "등락률(%)",
        "raw_volume": "KRX거래량",
        "trading_value": "거래대금",
        "market_cap": "시가총액",
        "listed_shares": "상장주식수",
    }
    ordered_cols = [c for c in rename_map if c in df.columns]
    return df[ordered_cols].rename(columns=rename_map)


def run_interactive():
    print("=" * 68)
    print("  [KR Quant Data Lake] 종목별 기간 데이터 CSV 추출기")
    print("=" * 68)

    con = duckdb.connect()
    print("데이터 레이크 불러오는 중...", end=" ", flush=True)
    catalog = load_master_catalog(con)
    latest_info = get_latest_dates(con)
    print(f"완료 (총 {len(catalog):,}종목 검색 가능)")
    print(f"현재 로컬 최신일: {latest_info}\n")

    if catalog.empty:
        ans = input("[안내] 로컬 data_lake가 비어 있습니다. Hugging Face에서 지금 내려받을까요? (y/n) ▶ ").strip().lower()
        if ans == "y":
            con, catalog = sync_from_huggingface(con)

    EXPORT_DIR.mkdir(exist_ok=True)

    while True:
        print("-" * 68)
        raw_stocks = input(
            "1. 추출할 종목명 또는 코드 입력 (쉼표 구분 | 0: 최신 데이터 동기화 | q: 종료)\n"
            "   예: 삼성전자, SK하이닉스, AAPL\n▶ "
        ).strip()

        if raw_stocks.lower() in ("q", "quit", "exit"):
            print("추출기를 종료합니다.")
            break
        if not raw_stocks:
            continue
        if raw_stocks.lower() in ("0", "sync"):
            con, catalog = sync_from_huggingface(con)
            continue

        if catalog.empty:
            print("[안내] 검색할 데이터가 없습니다. '0'을 입력해 원격 동기화를 먼저 진행해 주세요.\n")
            continue

        selected = resolve_tickers(raw_stocks, catalog)
        if not selected:
            print("[안내] 선택된 종목이 없습니다. 다시 입력해 주세요.\n")
            continue

        sel_preview = ", ".join(f"{s['name']}({s['ticker']})" for s in selected)
        print(f"  => 선택 확정: {sel_preview}\n")

        try:
            start_raw = input("2. 시작 날짜 입력 (예: 2010-01-01 또는 20100101 / 엔터 시 전체 시작일)\n▶ ")
            start_date = _normalize_date(start_raw)
            end_raw = input("3. 종료 날짜 입력 (예: 2026-11-30 또는 20261130 / 엔터 시 최신일)\n▶ ")
            end_date = _normalize_date(end_raw)
        except ValueError as e:
            print(f"[오류] {e}\n")
            continue

        if start_date and end_date and start_date > end_date:
            print("[오류] 시작 날짜가 종료 날짜보다 늦습니다. 다시 입력해 주세요.\n")
            continue

        split_mode = "1"
        if len(selected) > 1:
            split_mode = input("4. 저장 방식 (1: 통합 CSV 1개 [기본] / 2: 종목별 개별 CSV)\n▶ ").strip() or "1"

        print("\nDuckDB 조회 및 CSV 생성 중...")
        try:
            df = query_export_data(con, selected, start_date, end_date)
        except Exception as e:
            print(f"[오류] 데이터 조회 실패: {e}\n")
            continue

        if df.empty:
            print("[안내] 해당 조건에 일치하는 데이터가 없습니다.\n")
            continue

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        s_tag = (start_date or df["날짜"].min()).replace("-", "")
        e_tag = (end_date or df["날짜"].max()).replace("-", "")

        saved_files = []
        if split_mode == "2" and len(selected) > 1:
            for ticker, grp in df.groupby("종목코드", sort=False):
                nm = _safe_filename(str(grp["종목명"].iloc[0]))
                fpath = EXPORT_DIR / f"{nm}_{ticker}_{s_tag}_{e_tag}.csv"
                grp.to_csv(fpath, index=False, encoding="utf-8-sig")
                saved_files.append(fpath)
        else:
            if len(selected) == 1:
                nm = _safe_filename(selected[0]["name"])
                fname = f"{nm}_{selected[0]['ticker']}_{s_tag}_{e_tag}.csv"
            else:
                first_nm = _safe_filename(selected[0]["name"])
                fname = f"{first_nm}_외{len(selected)-1}종목_{s_tag}_{e_tag}_{ts}.csv"
            fpath = EXPORT_DIR / fname
            df.to_csv(fpath, index=False, encoding="utf-8-sig")
            saved_files.append(fpath)

        print(f"\n[추출 완료] 총 {len(df):,}행 ({df['날짜'].min()} ~ {df['날짜'].max()})")
        for f in saved_files:
            print(f"  - 저장 경로: {f}")

        if sys.platform == "win32":
            os.startfile(EXPORT_DIR)

        again = input("\n다른 종목도 계속 추출할까요? (엔터: 계속 / q: 종료) ▶ ").strip().lower()
        if again in ("q", "quit", "exit", "n"):
            print("추출기를 종료합니다.")
            break

    con.close()


if __name__ == "__main__":
    run_interactive()