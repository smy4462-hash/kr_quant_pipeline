# KR Quant Data Lake & Event-Driven Pipeline (v2)

국내 전 종목(KOSPI · KOSDAQ, 2010년~현재)과 미국 S&P 500의 시장·공시·파생 심리지표를 **DuckDB + Hive Partitioned Parquet** 데이터 레이크에 자동 적재하고, **GitHub Actions + Hugging Face Datasets**로 완전 무인 운영하는 퀀트 데이터 엔지니어링 및 이벤트 드리븐 리서치 파이프라인입니다.

> **v1 → v2 핵심 진화:** 로컬 SQLite(코스피 200) 기반 연구용 스크립트에서 출발해, GitHub 100MB 용량 제약을 해소하는 **클라우드 동기화 데이터 레이크(v2)**로 확장하고, **전 종목 실증 검증 · 텔레그램 실시간 경보 · 더블클릭 CSV 추출기**까지 End-to-End로 통합했습니다.

---

## 1. 아키텍처 및 데이터 흐름

```text
[외부 데이터 소스]
  ├── FinanceDataReader / yfinance  ──▶ 수정주가 OHLCV (국내 전 종목 2010~ · US S&P 500)
  ├── KRX 공식 Open API             ──▶ 일별 시가총액·거래대금·상장주식수·등락률 · VKOSPI · 옵션 PCR
  ├── OpenDART 공식 API             ──▶ 국내 전 종목 주요 공시 · 자기주식 취득 정형 수치
  └── FRED                          ──▶ 미국 VIX · 원/달러 환율 (T-1 시차 편향 차단 적용)
                  │
                  ▼
[v2 데이터 레이크 (data_lake/ — DuckDB + ZSTD Parquet)]
  ├── ohlcv/market={KR_KOSPI,KR_KOSDAQ,US_SP500}/year={YYYY}/data.parquet
  ├── krx_daily/market={KR_KOSPI,KR_KOSDAQ}/year={YYYY}/data.parquet
  ├── disclosures/market=KR/data.parquet
  ├── buyback_details/market=KR/data.parquet
  ├── market_sentiment/global_sentiment.parquet
  └── universe/market={...}/data.parquet
                  │
        ┌─────────┴──────────┐
        ▼                    ▼
[무인 자동화 (GitHub Actions ↔ HF Datasets)]   [로컬 리서치 & 데이터 추출]
  ├── 평일 20:00: 전 종목 수집 + 텔레그램 경보     ├── 종목데이터_CSV추출.bat (더블클릭 CSV 추출)
  └── 월요일 08:30: 주간 분석 + 5단계 리포트 발송   └── analysis/v2_analysis.py (전 종목 이벤트·국면 검증)
```

### 스토리지 전환 벤치마크 (v1 SQLite vs v2 DuckDB + Parquet)

| 비교 항목 | v1 (SQLite `kr_quant.db`) | v2 (DuckDB + ZSTD Parquet) | 개선 효과 |
| :--- | :---: | :---: | :---: |
| 동일 데이터셋(코스피200 5년) 용량 | 20.56 MB | **3.18 MB** | **용량 84.5% 절감** |
| 종목·연도별 거래대금 집계 속도 | 0.1719초 | **0.0401초** | **4.3배 속도 향상** |
| 국내 전 종목(306만 행, 9.1만 공시) 전체 분석 | 메모리·속도 한계 | **10.2초 완료** | 대용량 전 종목 실시간 검증 가능 |
| 원격 저장소 확장성 | GitHub 100MB 제한 | **Hugging Face Datasets (Private)** | 2010년~현재 장기 이력 무제한 확장 |

---

## 2. 데이터 커버리지 및 테이블 스키마

| 테이블 (`data_lake/`) | 수집 범위 | 주요 컬럼 | 특징 |
| :--- | :--- | :--- | :--- |
| **`ohlcv`** | 국내 전 종목(2010~), US S&P 500 | `date, ticker, open, high, low, close, volume` | 액면분할·무상증자 반영 수정주가 |
| **`krx_daily`** | 국내 전 종목(2010~, KRX Open API) | `market_cap, trading_value, listed_shares, fluc_rt, price_change, sect_tp, name` + 원주가 | 날짜별 일괄 호출, **과거 상장폐지 종목 이력 포함** |
| **`disclosures`** | 국내 전 종목(KOSPI · KOSDAQ) | `rcept_no, rcept_dt, ticker, corp_name, report_nm, keyword, dart_url` | 10대 핵심 이벤트 키워드 분류 및 체크포인트 이어받기 |
| **`buyback_details`** | 국내 전 종목 자사주 취득 결정 | `aqpln_stk_ostk, aqpln_prc_ostk, aqexpd_bgd, aqexpd_edd, aq_pp, aq_mth` | 거래대금 대비 취득 규모 배수(고강도 자사주) 산출용 |
| **`market_sentiment`** | 글로벌 · 국내 파생 심리지표 | `vix, usd_krw, kr_hv20, vkospi, pcr_vol, pcr_val, pcr_oi` | Expanding Q75(Look-ahead Bias 차단) 국면 필터 |
| **`universe`** | `KR_KOSPI`, `KR_KOSDAQ`, `US_SP500` | `ticker, name, market, sector` | 종목명/코드 통합 검색 카탈로그 |

---

## 3. 실증 연구 핵심 결과 (v1 코스피200 vs v2 국내 전 종목)

5년 치 국내 전 종목 **주가 3,062,852행(2,772종목) · 공시 91,258건 · 자사주 상세 1,023건**을 대상으로 시장중립 5영업일 수익률(왕복 거래비용 0.25% 차감, 시가 갭 vs 장중 드리프트 분해)을 검증했습니다.

| 시그널 구분 | v1 (코스피200) | v2 (국내 전 종목 · 2,772종목) | 실전 적용 및 해석 |
| :--- | :---: | :---: | :--- |
| **미국 VIX 공포 + 고강도 자사주(≥3배)** | +2.82% (n=12, p=0.009) | **+2.25%** (n=19, **p=0.021**, 승률 **63.2%**) | **전 종목 생존 알파.** 평온장엔 익일 시가(+2.05%) 선반영 후 정체(+0.72%), 공포장엔 시가 과소반응(+0.69%) 후 5일 드리프트 발생 |
| **실적 · 배당 · 손익구조 · 단일판매** | -0.66% ~ -0.87% | **-0.48% ~ -0.86%** (전부 p=0.0000, 승률 38~41%) | **구조적 재료 소멸 재확인.** 공시 발생 후 5영업일간 신규 매수 보류(리스크 회피 필터) |
| **자사주 소각** | -0.05% (p=0.88) | **-0.81%** (p=0.0023, 승률 **37.4%**) | **중소형주 시가 추격매수 함정.** 익일 갭상승(+0.92%, 공포장 +1.48%) 후 5일간 급락(공포장 -1.88%) |
| **자사주 처분 및 해지** | 공포 국면만 급락 (-1.70%) | **전 기간 하락 -0.71%** (p=0.0000) | 코스닥·중소형주 포함 시 시장 국면과 무관하게 상시 악재로 작용 |
| **유상증자 (VIX 공포 국면)** | 유의미한 알파 없음 | 평균 +1.76% / **승률 44.6%** | 소수 제3자배정 급등주에 의한 **우측 꼬리 이상치 왜곡** → 해석 엔진에서 승률 50% 미만 자동 배제 |
| **국내 VKOSPI · 옵션 PCR** | 통계적 비유의 | 전 공시 유형 p > 0.05 | 3대 파생 심리지표 교차 검증 결과 **미국 VIX 단독 필터 우위** 확정 |

---

## 4. 무인 자동화 체계 (GitHub Actions)

| 스케줄 (KST) | 워크플로우 파일 | 자동 수행 내역 |
| :--- | :--- | :--- |
| **평일 20:00** | `.github/workflows/daily_ingest.yml` | HF `data_lake/` 다운로드 → 국내·미국 주가, 국내 전 종목 공시, KRX 일별매매정보, 심리지표 증분 수집 → HF 재업로드 → **v2 일간 텔레그램 경보 발송 (상위 5건 본문 요약 + 전체 CSV 첨부)** |
| **월요일 08:30** | `.github/workflows/weekly_analysis.yml` | 최근 10일 누락 보정 수집 및 HF 동기화 → `v2_analysis.py` 전 종목 통계 분석 → **5단계 자동 해석 리포트 및 주간 브리핑 텔레그램 발송** → `outputs/v2/` 자동 커밋 |

---

## 5. 원클릭 종목 데이터 CSV 추출기 (`종목데이터_CSV추출.bat`)

코드를 열지 않고도 데이터 레이크에 쌓인 2010년~현재 데이터를 원하는 종목·기간별로 즉시 추출할 수 있습니다.

1. 프로젝트 폴더의 **`종목데이터_CSV추출.bat`** 더블클릭 *(바탕화면 바로가기 권장)*
2. 상단에 표시된 로컬 최신 기준일 확인 후, 최신화가 필요하면 **`0`** 입력 → Hugging Face에서 원격 최신 데이터 자동 동기화
3. 추출할 종목명 또는 종목코드 입력 (쉼표 구분, 부분 일치 검색 지원 / 예: `삼성전자, SK하이닉스, AAPL`)
4. 시작일·종료일 입력 (`20100101` 또는 `2010-01-01`, 엔터 시 전체 기간)
5. 저장 방식 선택 (`1`: 통합 CSV 1개 / `2`: 종목별 개별 CSV) → **`exports/` 폴더에 엑셀 한글 호환(`UTF-8-SIG`) CSV 자동 생성 및 폴더 열기**

* **포함 컬럼:** 날짜, 시장, 종목코드, 종목명, 소속부, 수정 시가·고가·저가·종가·거래량, 원주가, 전일대비, 등락률(%), 거래대금, 시가총액, 상장주식수

---

## 6. 디렉토리 구조

```text
kr_quant_pipeline/
├── .github/workflows/
│   ├── daily_ingest.yml           # 평일 20:00 전 종목 증분 수집 + HF 동기화 + 텔레그램 경보
│   └── weekly_analysis.yml        # 월요일 08:30 보정 수집 + 전 종목 분석 + 주간 리포트 발송
├── db/
│   ├── lake_manager.py            # DuckDB + ZSTD Parquet 파티션 데이터 레이크 매니저
│   ├── hf_sync.py                 # Hugging Face Datasets 원격 Pull/Push 및 심리지표 동기화
│   └── database.py                # v1 호환 SQLite 기준 DB 관리
├── collectors/
│   ├── v2_market_collector.py     # 국내 전 종목(병렬·체크포인트) + US S&P 500 수정주가 수집기
│   ├── v2_krx_daily_collector.py  # KRX Open API 일별매매정보(시총·거래대금·상장주식수) 수집기
│   ├── v2_dart_collector.py       # OpenDART 전 종목 공시·자사주 정형 상세 수집기 (재시도·이어받기)
│   ├── sentiment_collector.py     # FRED VIX · 원/달러 환율 · 국내 20일 실현변동성 수집기
│   └── krx_deriv_collector.py     # KRX Open API VKOSPI · 코스피200 옵션 3종 PCR 수집기
├── analysis/
│   ├── v2_analysis.py             # 전 종목 DuckDB 이벤트 스터디 · 3대 국면 검증 · 리포트 트리거
│   └── interpreter.py             # 5단계 자동 해석 규칙 엔진 (우측 꼬리 이상치 방어 포함)
├── notifiers/
│   └── v2_daily_alert.py          # v2 일간 텔레그램 경보 (상위 5건 요약 + 전체 CSV 첨부)
├── tools/
│   └── export_csv.py              # 대화형 DuckDB 종목·기간 CSV 추출 및 HF 동기화 스크립트
├── 종목데이터_CSV추출.bat          # 윈도우 더블클릭 CSV 추출 실행기
├── outputs/v2/                    # 주간 자동 분석 산출물 (요약 CSV · 상세 리포트 · 텔레그램 브리핑)
├── data_lake/                     # 로컬 Parquet 데이터 레이크 (.gitignore 제외, HF 원격 관리)
└── exports/                       # 사용자 추출 CSV 저장 폴더 (.gitignore 제외)
```

---

## 7. 설치 및 주요 실행 명령어

### 환경 설정 (`.env` 및 GitHub Secrets)
```env
DART_API_KEY="OpenDART 인증키"
KRX_API_KEY="KRX Open API 인증키"
HF_TOKEN="Hugging Face Write 토큰"
HF_REPO_ID="허깅페이스아이디/kr-quant-datalake"
TELEGRAM_BOT_TOKEN="텔레그램 봇 토큰"
TELEGRAM_CHAT_ID="텔레그램 채팅 ID"
```

### 패키지 설치 및 수동 실행
```powershell
pip install -r requirements.txt

# 1) 원격 데이터 레이크 내려받기 (신규 PC 세팅 시)
python db/hf_sync.py --pull

# 2) 장기 백필 (2010년~현재, 중단 시 --resume 옵션으로 이어받기)
python collectors/v2_market_collector.py --market ALL --start-date 2010-01-01
python collectors/v2_krx_daily_collector.py --market ALL --start-date 2010-01-01
python collectors/v2_dart_collector.py --days 1825

# 3) 전 종목 분석 및 텔레그램 주간 리포트 발송
python analysis/v2_analysis.py --send-telegram --attach-report

# 4) 로컬 변경분 Hugging Face 원격 백업
python db/hf_sync.py --sync-sentiment --push
```