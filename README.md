# 🍽️ 리필스팟 크롤러 (Refill Spot Crawler)

서울시 무료 리필 가능 음식점 정보를 자동으로 수집하고 관리하는 고도화된 크롤링 시스템입니다.

## Seoul-only pending candidate discovery

`scripts/discover_seoul.py` queries only the 25 official Seoul districts using
`서울 <구> 무한리필` on DiningCode search. Required inputs:
`--existing-manifest <current-436-ID-manifest.json>` (the manifest format below,
exactly 436 unique alphanumeric IDs), `--checkpoint <discovery-checkpoint.json>`,
`--output <pending-candidates.json>`, and `--confirm-source-permission`.
The permission flag confirms the operator's prior source collection permission.
`--limit-districts` defaults to 3, maximum 25, in the script's fixed district order.
The invoking parent must declare browser activity
`{"kind":"browser","provider":"aside","mode":"repl"}` on the invocation.

Transport uses only installed Aside via subprocess, sequentially, with a 3-second
gap and 120-second call timeout. Each district is checkpointed; attempted districts
are not retried on resume. Increasing the limit extends the same checkpoint.
Any transport error or CAPTCHA/access block stops discovery without bypass.
Only heading names, profile IDs/URLs and explicitly semantic result addresses
are retained; missing addresses stay null. Reviews and images are not collected.
Known IDs and cross-district duplicates are excluded. Output is a **pending-only,
non-publication envelope**, not an import/export payload: search presence confirms
neither Seoul location nor refill eligibility. Every candidate remains
`regionStatus='needs_address_verification'`; missing/invalid fields and district
error statuses are reported separately. A killed CLI can prevent owned-tab cleanup.

Offline verification (mocked Aside and local Node DOM-contract tests; no source access):
`venv/Scripts/python.exe -m pytest src/tests/test_discover_seoul.py -q`

## Manual local staging collector

`scripts/collect_staging.py` is a separate, bounded staging path; the legacy
automation described below does **not** authorize scheduled or bulk source access.
Source reuse rights have not been established. No fetching occurs without explicit
`--confirm-source-permission`; this flag is an operator assertion, not permission
granted by this project. Do not schedule this command. It never connects to a
database or publishes results.

Manifest JSON is an array:

```json
[{"sourceId":"fixture-main","sourceUrl":"https://www.diningcode.com/profile.php?rid=fixture-main","name":"Synthetic fixture","address":"Synthetic address"}]
```

Only HTTPS `www.diningcode.com/profile.php` URLs with exactly the matching `rid`
are accepted. `name` and `address` may contain known existing business identity
only; do not invent them. They are optional manifest fields, but the export
contract requires a name: without a supplied known name, collection records
`parse_failure` rather than guessing one. Missing address remains null.

Windows virtual-environment examples (synthetic fixtures, no network):

```powershell
venv/Scripts/python.exe scripts/collect_staging.py --manifest manifest.json --checkpoint staging-checkpoint.json --output staging.json --report staging-report.json --dry-run
venv/Scripts/python.exe scripts/collect_staging.py --manifest manifest.json --checkpoint staging-checkpoint.json --output staging.json --report staging-report.json --offline-html-dir fixtures --limit 5
venv/Scripts/python.exe -m pytest src/tests/test_collection.py src/tests/test_refill_contract.py -q
```

Offline fixtures are UTF-8 `<sourceId>.html` files, explicitly marked
`synthetic/offline` in checkpoint/report. Offline mode cannot be combined with
the permission flag. Dry-run validates input without fetching or writing.
For separately authorized source access, omit offline mode and supply
`--confirm-source-permission`; transport uses installed `aside repl`, rendered
DOM only, and a new owned tab per request. Existing user tabs are never attached
or closed. CAPTCHA/access denial stops the run without bypass.

Defaults: at most 5 attempted records per invocation (`--limit` 1–30), minimum
2-second request-start gap (`--gap`), 120-second CLI timeout. Successes resume
only with matching source/identity, parser-version/configuration, and offline
fixture-content fingerprints. Errors receive at most one attempt per invocation;
three consecutive `timeout`/`parse_failure` outcomes stop the run, and a blocked
page stops immediately. Successes and data-review outcomes reset that streak.
`missing_menu` and `source_unavailable` remain counted in `errors` and
`reviewRequired`, with per-record review flags and evidence codes, not page-body
logs. An explicit unavailable/deleted-page message is `source_unavailable`,
not a parser failure or evidence that the business has closed.

Checkpoints are atomically replaced after every attempted record. Exports and
reports are individually atomic, not a multi-file transaction; rerun after an
interruption to reconstruct them from the checkpoint. Use one process per
checkpoint. Keep the checkpoint with its export; an existing export without its
checkpoint is refused. A failed refresh retains the prior successful business
record and original observation time, flagged in `retainedPriorSuccess`.
Accumulated successes (including entries no longer in the manifest) stay in the
export; use separate paths for a different collection. Source and synthetic
checkpoints cannot be mixed.

Only supported menu/hours/category sections reach the existing extractors and
`build_export` validation. HTML, screenshots, images, reviews, page-wide
mentions, and account information are not persisted. The report includes source
and observation times, partial counts, errors, and stop reasons. Offline
observation time means fixture processing time, not a live source observation.
`confirmed` describes listing evidence only: currentness remains `unverified`,
and human review is required before any publication.

Limitations: live transport is not validated by offline tests; unexpected Aside
output fails closed. Normal execution closes only its owned tab in `finally`;
a killed CLI/browser crash can prevent cleanup. Source HTML changes still need
parser review. Resume skips successful live records without checking freshness;
use a new checkpoint/output for an explicitly authorized fresh observation.

## 📋 목차

- [프로젝트 개요](#-프로젝트-개요)
- [주요 기능](#-주요-기능)
- [프로젝트 구조](#-프로젝트-구조)
- [설치 및 설정](#-설치-및-설정)
- [사용법](#-사용법)
- [데이터 마이그레이션 및 검증 시스템](#-데이터-마이그레이션-및-검증-시스템)
- [6단계 자동화 시스템](#-6단계-자동화-시스템)
- [성능 지표](#-성능-지표)
- [기여하기](#-기여하기)

## 🎯 프로젝트 개요

리필스팟 크롤러는 다이닝코드(DiningCode)에서 서울시 25개 구의 무료 리필 가능 음식점 정보를 자동으로 수집하고, 데이터 품질을 관리하며, 무인 운영이 가능한 완전 자동화 시스템입니다.

### 🌟 주요 특징

- **완전 자동화**: 무인 운영 가능한 스케줄링 및 모니터링
- **고성능**: 병렬 처리 및 캐싱을 통한 최적화
- **품질 관리**: ML 기반 중복 감지 및 자동 품질 검증
- **예외 처리**: 웹사이트 구조 변경 감지 및 자동 복구
- **실시간 알림**: Slack/Discord/Email 통합 알림 시스템

## 🚀 주요 기능

### 1단계: 기본 크롤링

- 다이닝코드 웹사이트 크롤링
- 가게 기본 정보 수집 (이름, 주소, 전화번호 등)
- PostgreSQL 데이터베이스 저장

### 2단계: 데이터 강화

- 지오코딩을 통한 좌표 정보 추가
- 가격 정보 정규화
- 영업시간 파싱 및 표준화

### 3단계: 고도화

- 상세 페이지 정보 수집
- 메뉴 및 가격 정보 추가
- 리뷰 데이터 수집

### 4단계: 서울 완전 커버리지

- 서울시 25개 구 전체 크롤링
- 지역별 스케줄링
- 자동화된 일일 업데이트

### 5단계: 성능 최적화

- 병렬 처리 시스템
- Redis 캐싱
- 메모리 및 CPU 최적화

### 6단계: 운영 자동화 ⭐

- **자동 품질 검증**: ML 기반 중복 감지, 좌표 검증
- **예외 상황 처리**: IP 차단 대응, 구조 변경 감지
- **상태 관리**: 휴업/폐업 가게 자동 감지
- **알림 시스템**: 실시간 모니터링 및 보고

### 7단계: 데이터 마이그레이션 및 검증 ✅ **완료**

- **데이터 검증**: 크롤링 데이터 품질 자동 검증
- **스키마 변환**: 크롤러 DB → 프로젝트 DB 자동 변환
- **카테고리 매핑**: 상세 카테고리를 표준 카테고리로 매핑
- **데이터 정제**: 중복 제거, URL 검증, 가격 정규화
- **PostGIS 연동**: 지리 정보 자동 생성 및 공간 인덱싱

## 📁 프로젝트 구조

```
refill-spot-crawler/
├── 📁 src/                          # 소스 코드
│   ├── 📁 core/                     # 핵심 모듈
│   │   ├── database.py              # 데이터베이스 관리
│   │   ├── crawler.py               # 크롤링 엔진
│   │   ├── geocoding.py             # 지오코딩
│   │   ├── data_enhancement.py      # 데이터 강화
│   │   ├── price_normalizer.py      # 가격 정규화
│   │   ├── caching_system.py        # 캐싱 시스템
│   │   └── optimized_database.py    # 최적화된 DB
│   │
│   ├── 📁 automation/               # 6단계 자동화 시스템
│   │   ├── quality_assurance.py     # 품질 검증
│   │   ├── exception_handler.py     # 예외 처리
│   │   ├── store_status_manager.py  # 상태 관리
│   │   ├── notification_system.py   # 알림 시스템
│   │   └── automated_operations.py  # 통합 자동화
│   │
│   ├── 📁 utils/                    # 유틸리티
│   │   ├── seoul_districts.py       # 서울 구 정보
│   │   ├── seoul_scheduler.py       # 스케줄러
│   │   ├── parallel_crawler.py      # 병렬 크롤러
│   │   ├── main.py                  # 메인 크롤러
│   │   ├── stage5_main.py          # 5단계 메인
│   │   ├── data_migration.py        # 데이터 마이그레이션
│   │   └── data_validator.py        # 데이터 검증
│   │
│   └── 📁 tests/                    # 테스트
│       ├── stage6_test.py           # 6단계 테스트
│       ├── stage5_test.py           # 5단계 테스트
│       └── test_*.py               # 기타 테스트
│
├── 📁 config/                       # 설정 파일
│   ├── config.py                    # 메인 설정
│   ├── docker-compose.yml           # Docker 설정
│   └── init.sql                     # DB 초기화
│
├── 📁 docs/                         # 문서
│   ├── README.md                    # 이 파일
│   ├── STAGE6_AUTOMATION_GUIDE.md   # 6단계 가이드
│   ├── STAGE5_GUIDE.md             # 5단계 가이드
│   └── DATA_MIGRATION_GUIDE.md     # 데이터 마이그레이션 가이드
│
├── 📁 logs/                         # 로그 파일
├── 📁 data/                         # 데이터 파일
├── 📁 reports/                      # 생성된 보고서
│
├── run_crawler.py                   # 메인 실행 파일
├── requirements.txt                 # 의존성
├── setup.sh                        # 리눅스 설정
├── setup_venv.bat                  # 윈도우 설정
└── .gitignore                      # Git 무시 파일
```

## 🛠️ 설치 및 설정

### 1. 저장소 클론

```bash
git clone https://github.com/your-username/refill-spot-crawler.git
cd refill-spot-crawler
```

### 2. 가상환경 설정

**Windows:**

```bash
setup_venv.bat
```

**Linux/Mac:**

```bash
chmod +x setup.sh
./setup.sh
```

### 3. 의존성 설치

```bash
# 가상환경 활성화
source venv/bin/activate  # Linux/Mac
# 또는
venv\Scripts\activate     # Windows

# 의존성 설치
pip install -r requirements.txt
```

### 4. 데이터베이스 설정

```bash
# PostgreSQL 설정 (Docker 사용)
docker-compose up -d

# 또는 수동 설정
psql -U postgres -f config/init.sql
```

### 5. 환경변수 설정

```bash
# .env 파일 생성
cp .env.example .env

# .env 파일에 다음 내용 추가:
```

```env
# 크롤링 DB (기존 설정 유지)
DATABASE_URL=postgresql://postgres:12345@localhost:5432/refill_spot_crawler

# 메인 프로젝트 DB (Supabase 또는 PostgreSQL)
PROJECT_DATABASE_URL=postgresql://postgres:your_password@localhost:5432/refill_spot
# 또는 Supabase의 경우:
# PROJECT_DATABASE_URL=postgresql://postgres:your_supabase_password@db.your-project.supabase.co:5432/postgres

# 기타 설정
LOG_LEVEL=INFO
MIGRATION_BATCH_SIZE=100
```

## 🎮 사용법

### 기본 크롤링 실행

```bash
# 기본 크롤링 모드
python run_crawler.py --mode crawler

# 자동화 모드 (6단계)
python run_crawler.py --mode automation

# 테스트 모드
python run_crawler.py --test
```

### 개별 모듈 실행

```bash
# 품질 검증만 실행
python -m src.automation.quality_assurance

# 상태 관리만 실행
python -m src.automation.store_status_manager

# 알림 시스템 테스트
python -m src.automation.notification_system

# 데이터 검증 실행
python src/utils/data_validator.py

# Offline staging export only; no DB connection or production import
python -m src.utils.data_migration --input crawler-rows.json --output staging.json
```

### 테스트 실행

```bash
# 6단계 전체 테스트
python src/tests/stage6_test.py

# 5단계 테스트
python src/tests/stage5_test.py
```

## 🔄 데이터 마이그레이션 및 검증 시스템

### 주요 구성요소

#### 1. 데이터 검증 시스템 (`data_validator.py`)

- **기본 통계 확인**: 총 가게 수, 상태별/카테고리별 통계
- **데이터 품질 검증**: 필수 필드 누락, 이미지 정보 확인
- **무한리필 데이터 검증**: 리필 확인 상태, 타입별 통계
- **위치 정보 검증**: 서울 지역 범위, 잘못된 좌표 탐지
- **중복 데이터 검증**: 이름+주소 중복, 동일 위치 다중 가게

#### 2. 데이터 마이그레이션 시스템 (`data_migration.py`)

- Local JSON input to validated staging JSON only; no database writes.
- Exact contract and examples: `logs/refill-contract.json`.
- Eligibility: `confirmed/needs_review/ended/unknown`; scope:
  `main_meal/buffet/side_refill/unknown`. Confirmation is source evidence, not current availability.
- General menus, prices and hours remain separate from explicit refill offerings.
- Crawler persistence requires the new `refill_evidence JSONB` column declared in
  `config/init.sql`; existing DBs need a separately authorized schema update.
- See `docs/DATA_MIGRATION_GUIDE.md` for parent importer requirements and legacy-data handling.

### Offline export verification

```bash
python -m unittest src.tests.test_refill_contract -v
python -m src.utils.data_migration --input crawler-rows.json --output staging.json
```

The historical migration statistics below do not validate eligibility or authorize
production ingestion. Legacy DB migration commands are not the supported export path.

### 🎉 마이그레이션 성과

| 항목                        | 결과                                    |
| --------------------------- | --------------------------------------- |
| **총 마이그레이션 가게 수** | 362개                                   |
| **성공률**                  | 100% (362/362)                          |
| **실패 건수**               | 0개                                     |
| **좌표 완성률**             | 100% (좌표 없는 가게 제외)              |
| **카테고리 매핑**           | 100% (모든 가게에 적절한 카테고리 할당) |
| **PostGIS 연동**            | 100% (geom 필드 자동 생성)              |

### 🔧 해결된 기술적 이슈

1. **스키마 호환성**: camelCase ↔ snake_case 필드명 변환
2. **좌표 처리**: NULL 값 및 position_x/y 누락 자동 처리
3. **카테고리 매핑**: NULL 값 처리 및 기본 카테고리 할당
4. **PostGIS 연동**: ST_SetSRID, ST_MakePoint 함수 활용
5. **데이터 품질**: 이미지 URL 검증, 무한리필 아이템 정제

## 🤖 6단계 자동화 시스템

### 주요 구성요소

#### 1. 품질 검증 시스템 (`quality_assurance.py`)

- **좌표 유효성 검증**: 한국 영역 확인, 주소-좌표 일치성
- **ML 기반 중복 감지**: TF-IDF + 코사인 유사도 + DBSCAN 클러스터링
- **영업시간 검증**: 논리적 오류 검출, 24시간 영업 확인
- **자동 수정**: 수정 가능한 이슈 자동 처리

#### 2. 예외 처리 시스템 (`exception_handler.py`)

- **웹사이트 구조 변경 감지**: 실패율 분석, 새 셀렉터 자동 감지
- **IP 차단 대응**: 프록시 로테이션, User-Agent 변경
- **요청 간격 조정**: 성공/실패에 따른 동적 지연
- **백업 전략**: 대체 엔드포인트, Selenium 헤드리스

#### 3. 상태 관리 시스템 (`store_status_manager.py`)

- **전화번호 검증**: 연결 가능성 확인
- **웹사이트 접근성**: 폐업/휴업 키워드 감지
- **리뷰 활동 모니터링**: 90일 비활성 감지
- **자동 상태 업데이트**: 휴업/폐업 자동 처리

#### 4. 알림 시스템 (`notification_system.py`)

- **Slack/Discord 알림**: 일일 보고, 에러 알림
- **이메일 보고서**: 주간 HTML 보고서
- **자동 보고서 생성**: 트렌드 분석, 시각화

#### 5. 통합 자동화 (`automated_operations.py`)

- **스케줄링**: 일일/주간 작업 자동 실행
- **상태 모니터링**: 30분마다 시스템 상태 확인
- **자동 복구**: 연속 실패 시 자동 복구 시도
- **데이터 정리**: 오래된 로그/보고서 자동 삭제

### 자동화 스케줄

| 시간       | 작업                   | 설명                             |
| ---------- | ---------------------- | -------------------------------- |
| 02:00      | 일일 크롤링            | 전체 데이터 업데이트             |
| 03:00      | 품질 검증              | 데이터 품질 자동 검사            |
| 04:00      | 상태 확인              | 가게 상태 업데이트               |
| 05:00      | 데이터 검증            | 크롤링 데이터 품질 검증          |
| 06:00 (일) | 데이터 마이그레이션 ✅ | 프로젝트 DB로 데이터 이전 (완료) |
| 09:00 (월) | 주간 보고서            | HTML 보고서 생성 및 발송         |
| 매 30분    | 상태 모니터링          | 시스템 헬스체크                  |

## 📊 모니터링 및 알림

### 알림 유형

1. **일일 크롤링 완료 보고**

   - 처리된 가게 수, 신규 가게, 성공률
   - 품질 점수, 발견된 이슈 수

2. **에러 발생 시 즉시 알림**

   - IP 차단, 웹사이트 구조 변경
   - 시스템 오류, 데이터베이스 연결 실패

3. **주간 데이터 품질 리포트**
   - 지역별 성장 추이
   - 신규 개업 가게 리스트
   - 트렌드 분석 및 시각화

### 품질 지표

- **데이터 품질 점수**: 0-100점 (이슈 심각도 기반)
- **크롤링 성공률**: 성공한 요청 / 전체 요청
- **중복 감지율**: ML 모델 정확도
- **자동 수정률**: 자동으로 해결된 이슈 비율

## 🔧 설정 옵션

### 품질 검증 설정 (`QualityConfig`)

```python
QualityConfig(
    coordinate_validation_enabled=True,
    duplicate_detection_enabled=True,
    similarity_threshold=0.85,
    auto_fix_enabled=True
)
```

### 예외 처리 설정 (`ExceptionConfig`)

```python
ExceptionConfig(
    failure_rate_threshold=0.15,
    ip_block_detection_enabled=True,
    proxy_rotation_enabled=True,
    max_retries=3
)
```

### 알림 설정 (`NotificationConfig`)

```python
NotificationConfig(
    slack_webhook_url="https://hooks.slack.com/...",
    discord_webhook_url="https://discord.com/api/webhooks/...",
    email_recipients=["admin@example.com"]
)
```

## 📈 성능 지표

### 크롤링 성능

- **처리 속도**: 시간당 ~10,000개 가게 처리
- **메모리 사용량**: 평균 500MB 이하
- **데이터 정확도**: 95% 이상
- **시스템 가용성**: 99.5% 이상

### 마이그레이션 성능 ✅

- **총 처리 가게**: 362개
- **마이그레이션 성공률**: 100%
- **데이터 품질 점수**: 98/100
- **스키마 호환성**: 100%
- **좌표 정확도**: 100% (유효 좌표만 선별)
- **카테고리 매핑 정확도**: 100%

## 🐛 문제 해결

### 자주 발생하는 문제

1. **IP 차단**

   - 자동 프록시 로테이션 활성화
   - 요청 간격 증가

2. **메모리 부족**

   - 배치 크기 조정
   - 캐시 크기 제한

3. **데이터베이스 연결 실패**
   - 연결 풀 설정 확인
   - 자동 재연결 활성화

### 로그 확인

```bash
# 실시간 로그 모니터링
tail -f logs/crawler.log
tail -f logs/automated_operations.log

# 에러 로그만 확인
grep "ERROR" logs/*.log
```

## 🤝 기여하기

1. Fork the Project
2. Create your Feature Branch (`git checkout -b feature/AmazingFeature`)
3. Commit your Changes (`git commit -m 'Add some AmazingFeature'`)
4. Push to the Branch (`git push origin feature/AmazingFeature`)
5. Open a Pull Request

## 📄 라이선스

이 프로젝트는 MIT 라이선스 하에 배포됩니다. 자세한 내용은 `LICENSE` 파일을 참조하세요.

## 📞 연락처

프로젝트 관리자 - [your-email@example.com](mailto:your-email@example.com)

프로젝트 링크: [https://github.com/your-username/refill-spot-crawler](https://github.com/your-username/refill-spot-crawler)

---

⭐ 이 프로젝트가 도움이 되었다면 스타를 눌러주세요!
