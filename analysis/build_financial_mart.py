import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

LAKE_DIR = ROOT_DIR / "data_lake"
RAW_DIR = LAKE_DIR / "financials_raw"
MART_DIR = LAKE_DIR / "financials_mart"

# K-IFRS 주요계정 표준 매핑 (공백 제거 기준)
ACCOUNT_MAP = {
    "유동자산": "curr_assets",
    "비유동자산": "noncurr_assets",
    "자산총계": "assets",
    "유동부채": "curr_liabilities",
    "비유동부채": "noncurr_liabilities",
    "부채총계": "liabilities",
    "자본금": "capital",
    "이익잉여금": "retained_earnings",
    "자본총계": "equity",
    "매출액": "revenue",
    "영업수익": "revenue",
    "수익(매출액)": "revenue",
    "영업이익": "op_income",
    "영업이익(손실)": "op_income",
    "법인세차감전순이익": "ebt",
    "법인세비용차감전순이익": "ebt",
    "법인세차감전순이익(손실)": "ebt",
    "당기순이익": "net_income",
    "분기순이익": "net_income",
    "반기순이익": "net_income",
    "당기순이익(손실)": "net_income",
}

BS_COLS = [
    "assets", "curr_assets", "noncurr_assets",
    "liabilities", "curr_liabilities", "noncurr_liabilities",
    "equity", "capital", "retained_earnings",
]
IS_COLS = ["revenue", "op_income", "ebt", "net_income"]
REPORT_ORDER = {"Q1": 1, "Q2": 2, "Q3": 3, "FY": 4}


def _expected_deadline(row) -> str:
    """결산기 기준 법정 공시 여유 기한 (정정 지연 플래그 판별용)"""
    yr = int(row["bsns_year"])
    lbl = row["report_label"]
    if lbl == "Q1":
        return f"{yr}-06-15"
    if lbl == "Q2":
        return f"{yr}-09-15"
    if lbl == "Q3":
        return f"{yr}-12-15"
    return f"{yr + 1}-04-30"


def build_mart():
    if not RAW_DIR.exists() or not any(RAW_DIR.rglob("*.parquet")):
        raise FileNotFoundError("data_lake/financials_raw/가 비어 있습니다. 먼저 v2_financial_collector.py를 실행하세요.")

    con = duckdb.connect()
    glob_path = (RAW_DIR / "year=*" / "data.parquet").as_posix()
    raw = con.execute(
        f"SELECT * FROM read_parquet('{glob_path}', hive_partitioning=true, union_by_name=true)"
    ).df()
    print(f"[1/4] Raw 로드 완료: {len(raw):,}행 / {raw['ticker'].nunique():,}종목")

    # 1) CFS 우선 -> OFS 폴백 선택 (종목·연도·분기 단위)
    raw["fs_priority"] = np.where(raw["fs_div"] == "CFS", 0, 1)
    best_fs = (
        raw.groupby(["ticker", "bsns_year", "reprt_code"], as_index=False)["fs_priority"]
        .min()
    )
    df = raw.merge(best_fs, on=["ticker", "bsns_year", "reprt_code", "fs_priority"], how="inner")

    # 2) K-IFRS 계정명 정규화
    clean_nm = df["account_nm"].astype(str).str.replace(r"\s+", "", regex=True)
    df["std_account"] = clean_nm.map(ACCOUNT_MAP)
    df = df.dropna(subset=["std_account"]).copy()

    # IS 항목의 YTD(당기 누적) 금액 통일: Q1/FY는 thstrm_amount, Q2/Q3는 thstrm_add_amount 우선
    df["ytd_amount"] = np.where(
        df["sj_div"] == "IS",
        df["thstrm_add_amount"].fillna(df["thstrm_amount"]),
        df["thstrm_amount"],
    )

    # 메타 정보 (종목·연도·분기당 1행)
    meta = (
        df.sort_values(["rcept_dt"])
        .groupby(["ticker", "bsns_year", "reprt_code", "report_label", "fs_div"], as_index=False)
        .agg(corp_name=("corp_name", "last"), rcept_dt=("rcept_dt", "max"), rcept_no=("rcept_no", "max"))
    )

    # 3) Wide 피벗 (BS: 기말잔액, IS: 분기단독 thstrm_amount + 누적 ytd_amount)
    key_cols = ["ticker", "bsns_year", "reprt_code", "report_label", "fs_div"]

    bs_piv = (
        df[df["std_account"].isin(BS_COLS)]
        .pivot_table(index=key_cols, columns="std_account", values="thstrm_amount", aggfunc="last")
        .reset_index()
    )
    is_q_piv = (
        df[df["std_account"].isin(IS_COLS)]
        .pivot_table(index=key_cols, columns="std_account", values="thstrm_amount", aggfunc="last")
        .reset_index()
    )
    is_ytd_piv = (
        df[df["std_account"].isin(IS_COLS)]
        .pivot_table(index=key_cols, columns="std_account", values="ytd_amount", aggfunc="last")
        .reset_index()
        .rename(columns={c: f"{c}_ytd" for c in IS_COLS})
    )

    mart = (
        meta.merge(bs_piv, on=key_cols, how="left")
        .merge(is_q_piv, on=key_cols, how="left")
        .merge(is_ytd_piv, on=key_cols, how="left")
    )

    for col in BS_COLS + IS_COLS + [f"{c}_ytd" for c in IS_COLS]:
        if col not in mart.columns:
            mart[col] = np.nan

    print(f"[2/4] CFS 우선 선택 및 Wide 피벗 완료: {len(mart):,}행")

    # 4) Q4 단독 역산 및 TTM(최근 4분기 합산) 계산
    mart["q_ord"] = mart["report_label"].map(REPORT_ORDER)
    mart = mart.sort_values(["ticker", "bsns_year", "q_ord"]).reset_index(drop=True)

    # 전년 FY 값 매핑용 테이블
    prev_fy = mart[mart["report_label"] == "FY"][["ticker", "bsns_year"] + [f"{c}_ytd" for c in IS_COLS]].copy()
    prev_fy["bsns_year"] = prev_fy["bsns_year"] + 1
    prev_fy = prev_fy.rename(columns={f"{c}_ytd": f"{c}_prev_fy" for c in IS_COLS})

    # 전년 동기 YTD 값 매핑용 테이블 (Q1/Q2/Q3용)
    prev_ytd = mart[mart["report_label"].isin(["Q1", "Q2", "Q3"])][
        ["ticker", "bsns_year", "report_label"] + [f"{c}_ytd" for c in IS_COLS]
    ].copy()
    prev_ytd["bsns_year"] = prev_ytd["bsns_year"] + 1
    prev_ytd = prev_ytd.rename(columns={f"{c}_ytd": f"{c}_prev_ytd" for c in IS_COLS})

    # 당년 Q3 누적 매핑용 테이블 (FY 시점 Q4 단독 역산용)
    cur_q3 = mart[mart["report_label"] == "Q3"][["ticker", "bsns_year"] + [f"{c}_ytd" for c in IS_COLS]].copy()
    cur_q3 = cur_q3.rename(columns={f"{c}_ytd": f"{c}_q3_ytd" for c in IS_COLS})

    mart = (
        mart.merge(prev_fy, on=["ticker", "bsns_year"], how="left")
        .merge(prev_ytd, on=["ticker", "bsns_year", "report_label"], how="left")
        .merge(cur_q3, on=["ticker", "bsns_year"], how="left")
    )

    for c in IS_COLS:
        # FY 행의 경우 기존 c 컬럼은 연간 합계이므로, 분기 단독(Q4) 컬럼을 역산해 교체하고 TTM은 연간 합계 유지
        is_fy = mart["report_label"] == "FY"
        mart[f"{c}_ttm"] = np.where(
            is_fy,
            mart[f"{c}_ytd"],
            mart[f"{c}_ytd"] + mart[f"{c}_prev_fy"] - mart[f"{c}_prev_ytd"],
        )
        mart[f"{c}_q"] = np.where(
            is_fy,
            mart[f"{c}_ytd"] - mart[f"{c}_q3_ytd"],
            mart[c],
        )

    # 임시 계산 컬럼 정리
    drop_cols = (
        IS_COLS
        + [f"{c}_prev_fy" for c in IS_COLS]
        + [f"{c}_prev_ytd" for c in IS_COLS]
        + [f"{c}_q3_ytd" for c in IS_COLS]
    )
    mart = mart.drop(columns=drop_cols)
    mart = mart.rename(columns={f"{c}_q": c for c in IS_COLS})

    # 5) 파생 퀄리티 지표 및 정정 지연 플래그
    mart["roe_ttm"] = np.where(mart["equity"] > 0, (mart["net_income_ttm"] / mart["equity"]) * 100.0, np.nan)
    mart["roa_ttm"] = np.where(mart["assets"] > 0, (mart["net_income_ttm"] / mart["assets"]) * 100.0, np.nan)
    mart["op_margin_ttm"] = np.where(mart["revenue_ttm"] > 0, (mart["op_income_ttm"] / mart["revenue_ttm"]) * 100.0, np.nan)
    mart["debt_ratio"] = np.where(mart["equity"] > 0, (mart["liabilities"] / mart["equity"]) * 100.0, np.nan)

    deadlines = mart.apply(_expected_deadline, axis=1)
    mart["is_delayed_restatement"] = mart["rcept_dt"].notna() & (mart["rcept_dt"] > deadlines)

    # 최종 컬럼 정렬
    final_cols = [
        "ticker", "corp_name", "bsns_year", "reprt_code", "report_label", "fs_div",
        "rcept_dt", "rcept_no", "is_delayed_restatement",
        *BS_COLS,
        *IS_COLS,
        *[f"{c}_ytd" for c in IS_COLS],
        *[f"{c}_ttm" for c in IS_COLS],
        "roe_ttm", "roa_ttm", "op_margin_ttm", "debt_ratio",
    ]
    mart = mart[final_cols].sort_values(["ticker", "bsns_year", "reprt_code"]).reset_index(drop=True)

    print(f"[3/4] Q4 역산 · TTM · 퀄리티 지표 산출 완료")

    MART_DIR.mkdir(parents=True, exist_ok=True)
    out_file = MART_DIR / "data.parquet"
    con.register("tmp_mart", mart)
    con.execute(f"COPY tmp_mart TO '{out_file.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    con.unregister("tmp_mart")

    size_mb = out_file.stat().st_size / (1024 * 1024)
    print(f"[4/4] 저장 완료: {out_file} ({size_mb:.2f} MB, 총 {len(mart):,}행 / {mart['ticker'].nunique():,}종목)")

    # 삼성전자(005930) 최근 5분기 샘플 검증 출력
    sample = mart[mart["ticker"] == "005930"].tail(5)[
        ["bsns_year", "report_label", "fs_div", "rcept_dt", "revenue_ttm", "op_income_ttm", "roe_ttm", "debt_ratio"]
    ]
    if not sample.empty:
        print("\n================ [검증 샘플: 삼성전자(005930) 최근 5분기] ================")
        print(sample.to_string(index=False))

    con.close()


if __name__ == "__main__":
    build_mart()