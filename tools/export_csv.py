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

# 커스텀 선택용 컬럼 카탈로그: (내부 컬럼명, 한글 컬럼명, 카테고리)
CUSTOM_COLUMN_CATALOG = [
    # 수정주가 (OHLCV)
    ("adj_open", "수정시가", "수정주가"),
    ("adj_high", "수정고가", "수정주가"),
    ("adj_low", "수정저가", "수정주가"),
    ("adj_close", "수정종가", "수정주가"),
    ("adj_volume", "거래량", "수정주가"),
    # KRX 일별지표
    ("sect_tp", "소속부", "KRX일별"),
    ("raw_close", "원종가", "KRX일별"),
    ("price_change", "전일대비", "KRX일별"),
    ("fluc_rt", "등락률(%)", "KRX일별"),
    ("trading_value", "거래대금", "KRX일별"),
    ("market_cap", "시가총액", "KRX일별"),
    ("listed_shares", "상장주식수", "KRX일별"),
    # 재무제표 (최신 공시 기준)
    ("bsns_year", "사업연도", "재무제표"),
    ("report_label", "보고서", "재무제표"),
    ("fs_div", "재무구분", "재무제표"),
    ("rcept_dt", "재무공시일", "재무제표"),
    ("assets", "자산총계", "재무제표"),
    ("liabilities", "부채총계", "재무제표"),
    ("equity", "자본총계", "재무제표"),
    ("revenue", "매출액(분기)", "재무제표"),
    ("op_income", "영업이익(분기)", "재무제표"),
    ("net_income", "당기순이익(분기)", "재무제표"),
    ("revenue_ttm", "매출액(TTM)", "재무제표"),
    ("op_income_ttm", "영업이익(TTM)", "재무제표"),
    ("net_income_ttm", "당기순이익(TTM)", "재무제표"),
    # 밸류에이션 & 퀄리티 지표
    ("per", "PER", "밸류/퀄리티"),
    ("pbr", "PBR", "밸류/퀄리티"),
    ("psr", "PSR", "밸류/퀄리티"),
    ("roe_ttm", "ROE(%)", "밸류/퀄리티"),
    ("roa_ttm", "ROA(%)", "밸류/퀄리티"),
    ("op_margin_ttm", "영업이익률(%)", "밸류/퀄리티"),
    ("debt_ratio", "부채비율(%)", "밸류/퀄리티"),
]

RENAME_ALL = {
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
    "bsns_year": "사업연도",
    "reprt_code": "보고서코드",
    "report_label": "보고서",
    "fs_div": "재무구분",
    "rcept_dt": "재무공시일",
    "is_delayed_restatement": "정정지연여부",
    "assets": "자산총계",
    "curr_assets": "유동자산",
    "noncurr_assets": "비유동자산",
    "liabilities": "부채총계",
    "curr_liabilities": "유동부채",
    "noncurr_liabilities": "비유동부채",
    "equity": "자본총계",
    "capital": "자본금",
    "retained_earnings": "이익잉여금",
    "revenue": "매출액(분기)",
    "op_income": "영업이익(분기)",
    "ebt": "법인세차감전순이익(분기)",
    "net_income": "당기순이익(분기)",
    "revenue_ytd": "매출액(누적)",
    "op_income_ytd": "영업이익(누적)",
    "net_income_ytd": "당기순이익(누적)",
    "revenue_ttm": "매출액(TTM)",
    "op_income_ttm": "영업이익(TTM)",
    "net_income_ttm": "당기순이익(TTM)",
    "per": "PER",
    "pbr": "PBR",
    "psr": "PSR",
    "roe_ttm": "ROE(%)",
    "roa_ttm": "ROA(%)",
    "op_margin_ttm": "영업이익률(%)",
    "debt_ratio": "부채비율(%)",
}

PRESETS = {
    "1": ("수정종가만", "close_only", ["date", "market", "ticker", "name", "adj_close"]),
    "2": (
        "수정주가 전체 (OHLCV)",
        "ohlcv",
        ["date", "market", "ticker", "name", "adj_open", "adj_high", "adj_low", "adj_close", "adj_volume"],
    ),
    "3": (
        "수정주가 + KRX 일별지표 [기본]",
        "price_krx",
        [
            "date", "market", "ticker", "name", "sect_tp",
            "adj_open", "adj_high", "adj_low", "adj_close", "adj_volume",
            "raw_open", "raw_high", "raw_low", "raw_close",
            "price_change", "fluc_rt", "raw_volume", "trading_value", "market_cap", "listed_shares",
        ],
    ),
    "4": ("재무제표만 (분기·연간)", "fin_only", []),
    "5": (
        "수정종가 + 재무 + 밸류에이션 (일별 통합)",
        "close_fin",
        [
            "date", "market", "ticker", "name", "adj_close", "market_cap",
            "bsns_year", "report_label", "fs_div", "rcept_dt",
            "revenue_ttm", "op_income_ttm", "net_income_ttm", "equity",
            "per", "pbr", "psr", "roe_ttm", "op_margin_ttm", "debt_ratio",
        ],
    ),
    "6": (
        "전체 추출 (주가 + KRX + 재무 + 밸류에이션 전부)",
        "all",
        [
            "date", "market", "ticker", "name", "sect_tp",
            "adj_open", "adj_high", "adj_low", "adj_close", "adj_volume",
            "raw_close", "price_change", "fluc_rt", "trading_value", "market_cap", "listed_shares",
            "bsns_year", "report_label", "fs_div", "rcept_dt",
            "assets", "liabilities", "equity",
            "revenue", "op_income", "net_income",
            "revenue_ttm", "op_income_ttm", "net_income_ttm",
            "per", "pbr", "psr", "roe_ttm", "roa_ttm", "op_margin_ttm", "debt_ratio",
        ],
    ),
    "7": ("커스텀 선택 (원하는 컬럼 번호 직접 조합)", "custom", []),
}


def _has_parquet(sub_dir: str) -> bool:
    target = LAKE_DIR / sub_dir
    return target.exists() and any(target.rglob("*.parquet"))


def _normalize_date(raw: str) -> str | None:
    s = raw.strip()
    if not s:
        return None
    digits = re.sub(r"[^0-9]", "", s)
    if len(digits) != 8:
        raise ValueError("날짜 형식이 올바르지 않습니다. (예: 2010-01-01 또는 20100101)")
    return datetime.strptime(digits, "%Y%m%d").strftime("%Y-%m-%d")


def _safe_filename(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", text).strip()


def get_latest_dates(con: duckdb.DuckDBPyConnection) -> str:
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

    if _has_parquet("financials_mart"):
        fin_path = (LAKE_DIR / "financials_mart" / "data.parquet").as_posix()
        row = con.execute(f"SELECT MAX(rcept_dt) FROM read_parquet('{fin_path}')").fetchone()
        if row and row[0]:
            parts.append(f"재무Mart {row[0]}")

    return " | ".join(parts) if parts else "데이터 없음"


def load_master_catalog(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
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

    if _has_parquet("financials_mart"):
        fin_path = (LAKE_DIR / "financials_mart" / "data.parquet").as_posix()
        f = con.execute(
            f"""
            SELECT ticker,
                   arg_max(corp_name, rcept_dt) AS name,
                   'KR_DART' AS market
            FROM read_parquet('{fin_path}')
            WHERE corp_name IS NOT NULL AND corp_name <> ''
            GROUP BY ticker
            """
        ).df()
        frames.append(f)

    if not frames:
        return pd.DataFrame(columns=["ticker", "name", "market"])

    cat = pd.concat(frames, ignore_index=True)
    cat["ticker"] = cat["ticker"].astype(str).str.strip()
    cat["name"] = cat["name"].astype(str).str.strip()
    return cat.drop_duplicates(subset=["ticker"], keep="first").reset_index(drop=True)


def sync_from_huggingface(con: duckdb.DuckDBPyConnection) -> tuple[duckdb.DuckDBPyConnection, pd.DataFrame]:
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


def prompt_custom_columns() -> list[str]:
    """커스텀 추출 시 원하는 컬럼 번호를 카테고리별로 안내하고 선택 받기"""
    print("\n  [커스텀 컬럼 선택] 기본 컬럼(날짜, 시장, 종목코드, 종목명)은 자동 포함됩니다.")
    current_cat = None
    for idx, (_, kr_name, cat) in enumerate(CUSTOM_COLUMN_CATALOG, start=1):
        if cat != current_cat:
            current_cat = cat
            print(f"\n  ── {cat} ──")
        end_ch = "\n" if idx % 4 == 0 else "  "
        print(f"    {idx:2d}. {kr_name:<14}", end=end_ch)
    print("\n")

    raw = input("  ▶ 포함할 번호 입력 (쉼표 또는 범위 예: 4, 11, 23-28)\n  ▶ ").strip()
    picked_indices = []
    for tok in re.split(r"[, ]+", raw):
        if not tok:
            continue
        if "-" in tok:
            parts = tok.split("-", 1)
            if parts[0].isdigit() and parts[1].isdigit():
                a, b = int(parts[0]), int(parts[1])
                picked_indices.extend(range(min(a, b), max(a, b) + 1))
        elif tok.isdigit():
            picked_indices.append(int(tok))

    cols = ["date", "market", "ticker", "name"]
    for i in picked_indices:
        if 1 <= i <= len(CUSTOM_COLUMN_CATALOG):
            col_key = CUSTOM_COLUMN_CATALOG[i - 1][0]
            if col_key not in cols:
                cols.append(col_key)

    if len(cols) == 4:
        print("  [안내] 유효한 번호가 없어 기본 수정종가(adj_close)를 추가합니다.")
        cols.append("adj_close")
    return cols


def query_financials_only(
    con: duckdb.DuckDBPyConnection,
    selected: list[dict],
    start_date: str | None,
    end_date: str | None,
) -> pd.DataFrame:
    """재무제표 Mart 단독 추출 (분기·연간 원본 시계열)"""
    if not _has_parquet("financials_mart"):
        raise FileNotFoundError("data_lake/financials_mart/가 없습니다. 먼저 build_financial_mart.py를 실행하세요.")

    tickers_sql = ", ".join("'" + item["ticker"].replace("'", "''") + "'" for item in selected)
    fin_path = (LAKE_DIR / "financials_mart" / "data.parquet").as_posix()

    date_clauses = []
    if start_date:
        date_clauses.append(f"rcept_dt >= '{start_date}'")
    if end_date:
        date_clauses.append(f"rcept_dt <= '{end_date}'")
    date_where = (" AND " + " AND ".join(date_clauses)) if date_clauses else ""

    sql = f"""
    SELECT ticker, corp_name AS name, bsns_year, report_label, fs_div, rcept_dt, is_delayed_restatement,
           assets, curr_assets, noncurr_assets,
           liabilities, curr_liabilities, noncurr_liabilities,
           equity, capital, retained_earnings,
           revenue, op_income, ebt, net_income,
           revenue_ytd, op_income_ytd, net_income_ytd,
           revenue_ttm, op_income_ttm, net_income_ttm,
           ROUND(roe_ttm, 2) AS roe_ttm,
           ROUND(roa_ttm, 2) AS roa_ttm,
           ROUND(op_margin_ttm, 2) AS op_margin_ttm,
           ROUND(debt_ratio, 2) AS debt_ratio
    FROM read_parquet('{fin_path}')
    WHERE ticker IN ({tickers_sql}) {date_where}
    ORDER BY ticker, bsns_year,
             CASE report_label WHEN 'Q1' THEN 1 WHEN 'Q2' THEN 2 WHEN 'Q3' THEN 3 ELSE 4 END
    """
    df = con.execute(sql).df()
    if df.empty:
        return df

    ordered = [c for c in df.columns if c in RENAME_ALL]
    return df[ordered].rename(columns=RENAME_ALL)


def query_daily_integrated(
    con: duckdb.DuckDBPyConnection,
    selected: list[dict],
    start_date: str | None,
    end_date: str | None,
    target_cols: list[str],
    need_krx: bool,
    need_fin: bool,
) -> pd.DataFrame:
    """일별 주가(ohlcv) + KRX 일별(krx_daily) + 재무 Mart(ASOF JOIN + PER/PBR/PSR)"""
    tickers_sql = ", ".join("'" + item["ticker"].replace("'", "''") + "'" for item in selected)

    date_clauses = []
    if start_date:
        date_clauses.append(f"date >= '{start_date}'")
    if end_date:
        date_clauses.append(f"date <= '{end_date}'")
    date_where = (" AND " + " AND ".join(date_clauses)) if date_clauses else ""

    has_ohlcv = _has_parquet("ohlcv")
    has_krx = need_krx and _has_parquet("krx_daily")
    has_fin = need_fin and _has_parquet("financials_mart")

    if not has_ohlcv and not has_krx:
        raise FileNotFoundError("data_lake/ohlcv/가 비어 있습니다. '0'을 입력해 원격 동기화를 먼저 진행하세요.")

    if has_ohlcv and has_krx:
        ohlcv_glob = (LAKE_DIR / "ohlcv" / "market=*" / "year=*" / "data.parquet").as_posix()
        krx_glob = (LAKE_DIR / "krx_daily" / "market=*" / "year=*" / "data.parquet").as_posix()
        base_cte = f"""
        o AS (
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
        ),
        p AS (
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
                k.raw_open, k.raw_high, k.raw_low, k.raw_close,
                k.price_change, k.fluc_rt, k.raw_volume,
                k.trading_value, k.market_cap, k.listed_shares
            FROM o
            FULL OUTER JOIN k
              ON o.date = k.date AND o.ticker = k.ticker
        )
        """
    else:
        ohlcv_glob = (LAKE_DIR / "ohlcv" / "market=*" / "year=*" / "data.parquet").as_posix()
        base_cte = f"""
        p AS (
            SELECT date, market, ticker,
                   NULL::VARCHAR AS krx_name, NULL::VARCHAR AS sect_tp,
                   open AS adj_open, high AS adj_high, low AS adj_low, close AS adj_close, volume AS adj_volume,
                   NULL::DOUBLE AS raw_open, NULL::DOUBLE AS raw_high, NULL::DOUBLE AS raw_low, NULL::DOUBLE AS raw_close,
                   NULL::DOUBLE AS price_change, NULL::DOUBLE AS fluc_rt, NULL::BIGINT AS raw_volume,
                   NULL::DOUBLE AS trading_value, NULL::DOUBLE AS market_cap, NULL::BIGINT AS listed_shares
            FROM read_parquet('{ohlcv_glob}', hive_partitioning=true, union_by_name=true)
            WHERE market IN ('KR_KOSPI', 'KR_KOSDAQ', 'US_SP500')
              AND ticker IN ({tickers_sql}) {date_where}
            QUALIFY ROW_NUMBER() OVER (PARTITION BY ticker, date ORDER BY market DESC) = 1
        )
        """

    if has_fin:
        fin_path = (LAKE_DIR / "financials_mart" / "data.parquet").as_posix()
        sql = f"""
        WITH {base_cte},
        f_base AS (
            SELECT *,
                   CASE
                       WHEN is_delayed_restatement THEN CAST(
                           CASE report_label
                               WHEN 'Q1' THEN CAST(bsns_year AS VARCHAR) || '-05-15'
                               WHEN 'Q2' THEN CAST(bsns_year AS VARCHAR) || '-08-15'
                               WHEN 'Q3' THEN CAST(bsns_year AS VARCHAR) || '-11-15'
                               ELSE CAST(bsns_year + 1 AS VARCHAR) || '-03-31'
                           END AS DATE)
                       ELSE CAST(rcept_dt AS DATE)
                   END AS effective_dt,
                   CASE report_label WHEN 'FY' THEN 4 WHEN 'Q3' THEN 3 WHEN 'Q2' THEN 2 WHEN 'Q1' THEN 1 ELSE 0 END AS q_ord
            FROM read_parquet('{fin_path}')
            WHERE ticker IN ({tickers_sql}) AND rcept_dt IS NOT NULL
        ),
        f AS (
            SELECT *
            FROM f_base
            QUALIFY ROW_NUMBER() OVER (PARTITION BY ticker, effective_dt ORDER BY bsns_year DESC, q_ord DESC) = 1
        )
        SELECT
            p.*,
            f.bsns_year, f.report_label, f.fs_div, f.rcept_dt,
            f.assets, f.liabilities, f.equity,
            f.revenue, f.op_income, f.net_income,
            f.revenue_ttm, f.op_income_ttm, f.net_income_ttm,
            CASE WHEN f.net_income_ttm > 0 AND p.market_cap > 0 THEN ROUND(p.market_cap / f.net_income_ttm, 2) ELSE NULL END AS per,
            CASE WHEN f.equity > 0 AND p.market_cap > 0 THEN ROUND(p.market_cap / f.equity, 2) ELSE NULL END AS pbr,
            CASE WHEN f.revenue_ttm > 0 AND p.market_cap > 0 THEN ROUND(p.market_cap / f.revenue_ttm, 2) ELSE NULL END AS psr,
            ROUND(f.roe_ttm, 2) AS roe_ttm,
            ROUND(f.roa_ttm, 2) AS roa_ttm,
            ROUND(f.op_margin_ttm, 2) AS op_margin_ttm,
            ROUND(f.debt_ratio, 2) AS debt_ratio
        FROM p
        ASOF LEFT JOIN f
          ON p.ticker = f.ticker
         AND CAST(p.date AS DATE) >= f.effective_dt
        ORDER BY p.ticker, p.date
        """
    else:
        sql = f"WITH {base_cte} SELECT * FROM p ORDER BY ticker, date"

    df = con.execute(sql).df()
    if df.empty:
        return df

    name_map = {item["ticker"]: item["name"] for item in selected}
    if "krx_name" in df.columns:
        df["name"] = df["krx_name"].fillna(df["ticker"].map(name_map))
        df = df.drop(columns=["krx_name"])
    else:
        df["name"] = df["ticker"].map(name_map)

    available_cols = [c for c in target_cols if c in df.columns]
    return df[available_cols].rename(columns=RENAME_ALL)


def run_interactive():
    print("=" * 72)
    print("  [KR Quant Data Lake] 모듈형 종목·재무·밸류에이션 CSV 추출기 (v2.2)")
    print("=" * 72)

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
        print("-" * 72)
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
            start_raw = input("2. 시작 날짜 입력 (예: 2015-01-01 또는 20150101 / 엔터 시 전체 시작일)\n▶ ")
            start_date = _normalize_date(start_raw)
            end_raw = input("3. 종료 날짜 입력 (예: 2026-12-02 또는 20261202 / 엔터 시 최신일)\n▶ ")
            end_date = _normalize_date(end_raw)
        except ValueError as e:
            print(f"[오류] {e}\n")
            continue

        if start_date and end_date and start_date > end_date:
            print("[오류] 시작 날짜가 종료 날짜보다 늦습니다. 다시 입력해 주세요.\n")
            continue

        print("\n4. 추출할 데이터 구성을 선택하세요:")
        for k, (desc, _, _) in PRESETS.items():
            print(f"   {k}. {desc}")
        preset_key = input("▶ 번호 선택 (엔터 시 3번 기본값): ").strip() or "3"
        if preset_key not in PRESETS:
            print("[안내] 잘못된 번호입니다. 3번(기본)으로 진행합니다.")
            preset_key = "3"

        _, mode_tag, preset_cols = PRESETS[preset_key]
        if preset_key == "7":
            target_cols = prompt_custom_columns()
        else:
            target_cols = preset_cols

        split_mode = "1"
        if len(selected) > 1:
            split_mode = input("\n5. 저장 방식 (1: 통합 CSV 1개 [기본] / 2: 종목별 개별 CSV)\n▶ ").strip() or "1"

        print("\nDuckDB 조회 및 CSV 생성 중...")
        try:
            if preset_key == "4":
                df = query_financials_only(con, selected, start_date, end_date)
                date_col_kr = "재무공시일"
            else:
                krx_set = {"sect_tp", "raw_open", "raw_high", "raw_low", "raw_close", "price_change", "fluc_rt", "raw_volume", "trading_value", "market_cap", "listed_shares", "per", "pbr", "psr"}
                fin_set = {"bsns_year", "report_label", "fs_div", "rcept_dt", "assets", "liabilities", "equity", "revenue", "op_income", "net_income", "revenue_ttm", "op_income_ttm", "net_income_ttm", "per", "pbr", "psr", "roe_ttm", "roa_ttm", "op_margin_ttm", "debt_ratio"}
                need_krx = bool(krx_set.intersection(target_cols))
                need_fin = bool(fin_set.intersection(target_cols))
                df = query_daily_integrated(con, selected, start_date, end_date, target_cols, need_krx, need_fin)
                date_col_kr = "날짜"
        except Exception as e:
            print(f"[오류] 데이터 조회 실패: {e}\n")
            continue

        if df.empty:
            print("[안내] 해당 조건에 일치하는 데이터가 없습니다.\n")
            continue

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        min_dt = str(df[date_col_kr].dropna().min()) if date_col_kr in df.columns else "ALL"
        max_dt = str(df[date_col_kr].dropna().max()) if date_col_kr in df.columns else "ALL"
        s_tag = (start_date or min_dt).replace("-", "")
        e_tag = (end_date or max_dt).replace("-", "")

        saved_files = []
        if split_mode == "2" and len(selected) > 1:
            for _, grp in df.groupby("종목코드", sort=False):
                ticker = str(grp["종목코드"].iloc[0])
                nm = _safe_filename(str(grp["종목명"].iloc[0]))
                fpath = EXPORT_DIR / f"{nm}_{ticker}_{mode_tag}_{s_tag}_{e_tag}.csv"
                grp.to_csv(fpath, index=False, encoding="utf-8-sig")
                saved_files.append(fpath)
        else:
            if len(selected) == 1:
                nm = _safe_filename(selected[0]["name"])
                fname = f"{nm}_{selected[0]['ticker']}_{mode_tag}_{s_tag}_{e_tag}.csv"
            else:
                first_nm = _safe_filename(selected[0]["name"])
                fname = f"{first_nm}_외{len(selected)-1}종목_{mode_tag}_{s_tag}_{e_tag}_{ts}.csv"
            fpath = EXPORT_DIR / fname
            df.to_csv(fpath, index=False, encoding="utf-8-sig")
            saved_files.append(fpath)

        print(f"\n[추출 완료] 총 {len(df):,}행 · {len(df.columns)}컬럼 ({min_dt} ~ {max_dt})")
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