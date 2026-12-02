import argparse
import io
import os
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd
import requests
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

load_dotenv(ROOT_DIR / ".env")

LAKE_DIR = ROOT_DIR / "data_lake"
RAW_DIR = LAKE_DIR / "financials_raw"
CORP_CACHE = LAKE_DIR / "dart_corp_codes.parquet"
CKPT_FILE = LAKE_DIR / ".done_financials.txt"

CORP_CODE_URL = "https://opendart.fss.or.kr/api/corpCode.xml"
MULTI_ACNT_URL = "https://opendart.fss.or.kr/api/fnlttMultiAcnt.json"

# 11013: 1분기, 11012: 반기(2분기), 11014: 3분기, 11011: 사업보고서(연간)
REPORT_CODES = [
    ("11013", "Q1"),
    ("11012", "Q2"),
    ("11014", "Q3"),
    ("11011", "FY"),
]


def _get_api_key() -> str:
    key = os.getenv("DART_API_KEY", "").strip()
    if not key:
        raise ValueError(".env 파일에 DART_API_KEY가 설정되어 있지 않습니다.")
    return key


def _to_num(val) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "")
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fetch_listed_corp_codes(session: requests.Session, api_key: str, refresh: bool = False) -> pd.DataFrame:
    """OpenDART 고유번호(corpCode.xml)에서 상장사(stock_code 보유) 목록 추출 및 캐싱"""
    if CORP_CACHE.exists() and not refresh:
        df = pd.read_parquet(CORP_CACHE)
        print(f"[고유번호 캐시] 상장사 {len(df):,}개 로드 ({CORP_CACHE.name})")
        return df

    print("[고유번호 다운로드] OpenDART corpCode.xml 내려받는 중...")
    resp = session.get(CORP_CODE_URL, params={"crtfc_key": api_key}, timeout=60)
    resp.raise_for_status()

    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        xml_bytes = zf.read(zf.namelist()[0])

    root = ET.fromstring(xml_bytes)
    rows = []
    for item in root.findall("list"):
        stock_code = (item.findtext("stock_code") or "").strip()
        if not stock_code:
            continue
        rows.append({
            "corp_code": (item.findtext("corp_code") or "").strip(),
            "corp_name": (item.findtext("corp_name") or "").strip(),
            "ticker": stock_code.zfill(6),
            "modify_date": (item.findtext("modify_date") or "").strip(),
        })

    df = pd.DataFrame(rows).drop_duplicates(subset=["corp_code"]).reset_index(drop=True)
    LAKE_DIR.mkdir(parents=True, exist_ok=True)
    df.to_parquet(CORP_CACHE, index=False, compression="zstd")
    print(f"[고유번호 저장] 상장사 {len(df):,}개 추출 완료")
    return df


def fetch_multi_accounts(
    session: requests.Session,
    api_key: str,
    corp_codes: list[str],
    bsns_year: int,
    reprt_code: str,
    max_retries: int = 4,
) -> tuple[str, list[dict]]:
    """최대 100개 기업 주요계정 일괄 조회 (백오프 재시도)"""
    params = {
        "crtfc_key": api_key,
        "corp_code": ",".join(corp_codes),
        "bsns_year": str(bsns_year),
        "reprt_code": reprt_code,
    }
    for attempt in range(1, max_retries + 1):
        try:
            resp = session.get(MULTI_ACNT_URL, params=params, timeout=30)
            resp.raise_for_status()
            data = resp.json()
            status = data.get("status", "")
            if status == "000":
                return "000", data.get("list", [])
            if status in ("013", "020"):
                return status, []
            if attempt < max_retries:
                time.sleep(2 * attempt)
            else:
                return status, []
        except Exception as e:
            if attempt < max_retries:
                time.sleep(2 * attempt)
            else:
                print(f"    [경고] {bsns_year}/{reprt_code} 배치 실패: {e}")
                return "ERR", []
    return "ERR", []


def parse_records(raw_rows: list[dict], corp_name_map: dict[str, str], report_label: str) -> pd.DataFrame:
    if not raw_rows:
        return pd.DataFrame()

    parsed = []
    for r in raw_rows:
        rcept_no = str(r.get("rcept_no") or "").strip()
        rcept_dt = (
            f"{rcept_no[:4]}-{rcept_no[4:6]}-{rcept_no[6:8]}"
            if len(rcept_no) >= 8 and rcept_no[:8].isdigit()
            else None
        )
        stock_code = str(r.get("stock_code") or "").strip().zfill(6)
        corp_code = str(r.get("corp_code") or "").strip()

        parsed.append({
            "bsns_year": int(r.get("bsns_year") or 0),
            "reprt_code": str(r.get("reprt_code") or "").strip(),
            "report_label": report_label,
            "rcept_no": rcept_no,
            "rcept_dt": rcept_dt,
            "corp_code": corp_code,
            "ticker": stock_code,
            "corp_name": corp_name_map.get(corp_code, ""),
            "fs_div": str(r.get("fs_div") or "").strip(),      # CFS(연결) / OFS(별도)
            "sj_div": str(r.get("sj_div") or "").strip(),      # BS(재무상태표) / IS(손익계산서)
            "account_nm": str(r.get("account_nm") or "").strip(),
            "thstrm_nm": str(r.get("thstrm_nm") or "").strip(),
            "thstrm_dt": str(r.get("thstrm_dt") or "").strip(),
            "thstrm_amount": _to_num(r.get("thstrm_amount")),
            "thstrm_add_amount": _to_num(r.get("thstrm_add_amount")),
            "frmtrm_amount": _to_num(r.get("frmtrm_amount")),
            "currency": str(r.get("currency") or "KRW").strip(),
            "ord": int(r.get("ord") or 0) if str(r.get("ord") or "").isdigit() else 0,
        })

    return pd.DataFrame(parsed)


def save_year_partition(con: duckdb.DuckDBPyConnection, bsns_year: int, new_df: pd.DataFrame):
    """연도별 Parquet 파티션 Upsert 저장 (최신 정정본 우선, ZSTD 압축)"""
    if new_df.empty:
        return

    part_dir = RAW_DIR / f"year={bsns_year}"
    part_dir.mkdir(parents=True, exist_ok=True)
    out_file = part_dir / "data.parquet"

    dedup_cols = ["bsns_year", "reprt_code", "ticker", "fs_div", "sj_div", "account_nm"]
    if out_file.exists():
        existing = con.execute(f"SELECT * FROM read_parquet('{out_file.as_posix()}')").df()
        save_df = pd.concat([existing, new_df], ignore_index=True)
        save_df = save_df.drop_duplicates(subset=dedup_cols, keep="last")
    else:
        save_df = new_df.drop_duplicates(subset=dedup_cols, keep="last")

    save_df = save_df.sort_values(["ticker", "reprt_code", "fs_div", "sj_div", "ord"]).reset_index(drop=True)
    con.register("tmp_fin_raw", save_df)
    con.execute(f"COPY tmp_fin_raw TO '{out_file.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    con.unregister("tmp_fin_raw")


def collect_financials(
    start_year: int,
    end_year: int,
    reports: list[str] | None = None,
    resume: bool = False,
    refresh_corps: bool = False,
    batch_size: int = 100,
):
    api_key = _get_api_key()
    session = requests.Session()
    con = duckdb.connect()

    corps = fetch_listed_corp_codes(session, api_key, refresh=refresh_corps)
    corp_codes = corps["corp_code"].tolist()
    corp_name_map = dict(zip(corps["corp_code"], corps["corp_name"]))

    done_keys: set[str] = set()
    if resume and CKPT_FILE.exists():
        done_keys = set(CKPT_FILE.read_text(encoding="utf-8").splitlines())
        print(f"[이어받기] 기존 완료 구간 {len(done_keys)}개 스킵")
    elif not resume and CKPT_FILE.exists():
        CKPT_FILE.unlink()

    target_reports = [
        (code, lbl) for code, lbl in REPORT_CODES if not reports or code in reports or lbl in reports
    ]

    total_rows = 0
    t0 = time.perf_counter()

    for yr in range(start_year, end_year + 1):
        for reprt_code, lbl in target_reports:
            task_key = f"{yr}_{reprt_code}"
            if task_key in done_keys:
                continue

            print(f"\n[{yr}년 {lbl}({reprt_code})] 상장사 {len(corp_codes):,}개 배치 수집 시작...")
            q_rows = []
            hit_limit = False

            for i in range(0, len(corp_codes), batch_size):
                batch = corp_codes[i : i + batch_size]
                status, items = fetch_multi_accounts(session, api_key, batch, yr, reprt_code)
                if status == "020":
                    print("  [중단] OpenDART 일일 호출 한도(020) 초과! 내일 --resume 옵션으로 이어받으세요.")
                    hit_limit = True
                    break
                if items:
                    q_rows.extend(items)
                time.sleep(0.08)

            if hit_limit:
                con.close()
                return

            if q_rows:
                df_q = parse_records(q_rows, corp_name_map, lbl)
                save_year_partition(con, yr, df_q)
                total_rows += len(df_q)
                print(f"  -> 저장 완료: {df_q['ticker'].nunique():,}종목 / {len(df_q):,}행 (누적 {total_rows:,}행)")
            else:
                print("  -> 공시된 데이터 없음 (미제출 기간)")

            with open(CKPT_FILE, "a", encoding="utf-8") as f:
                f.write(task_key + "\n")

    elapsed = time.perf_counter() - t0
    print(f"\n[Raw 수집 완료] 총 {total_rows:,}행 저장 (소요 {elapsed:.1f}초)")

    if RAW_DIR.exists() and any(RAW_DIR.rglob("*.parquet")):
        glob_path = (RAW_DIR / "year=*" / "data.parquet").as_posix()
        summary = con.execute(
            f"""
            SELECT bsns_year AS 사업연도,
                   COUNT(DISTINCT ticker) AS 종목수,
                   COUNT(DISTINCT reprt_code) AS 보고서종류,
                   COUNT(*) AS 총행수,
                   MAX(rcept_dt) AS 최신공시일
            FROM read_parquet('{glob_path}', hive_partitioning=true, union_by_name=true)
            GROUP BY bsns_year
            ORDER BY bsns_year
            """
        ).df()
        print("\n================ [financials_raw 적재 현황] ================")
        print(summary.to_string(index=False))

    con.close()


def main():
    parser = argparse.ArgumentParser(description="국내 전 종목 OpenDART 재무제표(1계층 Raw) 수집기")
    parser.add_argument("--start-year", type=int, default=2015, help="시작 사업연도 (최소 2015)")
    parser.add_argument("--end-year", type=int, default=datetime.now().year, help="종료 사업연도")
    parser.add_argument("--reports", nargs="+", default=None, help="특정 보고서만 수집 (예: Q1 Q2 Q3 FY)")
    parser.add_argument("--resume", action="store_true", help="중단된 연도/분기부터 이어받기")
    parser.add_argument("--refresh-corps", action="store_true", help="OpenDART 고유번호 캐시 강제 갱신")
    args = parser.parse_args()

    collect_financials(
        start_year=max(2015, args.start_year),
        end_year=args.end_year,
        reports=args.reports,
        resume=args.resume,
        refresh_corps=args.refresh_corps,
    )


if __name__ == "__main__":
    main()