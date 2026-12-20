# Refill Spot Crawler

음식점 메뉴·영업시간·리필 안내 데이터를 구조화하고 스키마에 맞게 검증하는 로컬 스테이징 도구입니다.

로컬 HTML과 JSON 파일을 입력으로 받아 검토 가능한 스테이징 JSON을 생성하며, 운영 데이터베이스에 직접 연결하거나 자동으로 게시하지 않습니다.

## 동작 원칙

- **오프라인 처리 기본**: 로컬 HTML 픽스처와 JSON 파일만으로 파싱, 스키마 변환, 단위 테스트를 모두 수행할 수 있습니다.
- **로컬 산출물 전용**: 모든 지원 스크립트는 로컬 JSON 파일만 생성하며 운영 DB에 쓰지 않습니다.
- **허용 범위 내 수동 확인**: 외부 페이지 확인 보조 스크립트가 필요한 경우에도 출처의 이용 조건과 사전 허용 범위 내에서 수동으로만 사용합니다.
- **근거 분리 보존**: 리뷰·이미지·계정 정보는 다루지 않습니다. 일반 메뉴와 명시적 리필 안내 근거를 분리해 기록하며, 최종 반영 전 별도 검토를 전제로 합니다.

## 프로젝트 구조

```text
refill-spot-crawler/
├── scripts/
│   ├── collect_staging.py        # 매니페스트·로컬 픽스처 기반 스테이징 JSON 생성
│   ├── probe_rendered_store.py   # stdin HTML 단건 파싱
│   ├── discover_seoul.py         # 보조용 후보 목록 정리 스크립트
│   └── verify_live_stores.py     # 보조용 대조 검증 스크립트
├── src/
│   ├── core/
│   │   ├── collection.py         # 매니페스트 검증, 체크포인트, 스테이징 제어
│   │   ├── refill.py             # 메뉴 및 리필 안내 근거 추출
│   │   └── rendered.py           # 영업시간 파싱
│   ├── utils/
│   │   └── data_migration.py     # 로컬 JSON -> 스테이징 JSON 변환·검증
│   └── tests/
│       ├── test_collection.py
│       ├── test_discover_seoul.py
│       ├── test_live_verification.py
│       └── test_refill_contract.py
├── logs/
│   └── refill-contract.json      # 스테이징 출력 JSON 스키마
├── docs/
│   └── DATA_MIGRATION_GUIDE.md   # 스테이징 계약 및 인계 기준
├── requirements.txt
└── .env.sample
```

## 설치

```bash
git clone https://github.com/Refill-Spot/refill-spot-crawler.git
cd refill-spot-crawler
```

가상환경을 만들고 의존성을 설치합니다.

```powershell
# Windows
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

```bash
# Linux / macOS
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## 주요 사용법

### 로컬 스테이징 생성 (`scripts/collect_staging.py`)

매니페스트 JSON과 로컬 HTML 픽스처를 기준으로 스테이징 파일과 실행 보고서를 생성합니다. 체크포인트를 유지하므로 중단 후 같은 경로로 이어서 처리할 수 있습니다.

```powershell
# 입력 및 매니페스트 검증 (파일 쓰기 없음)
python scripts/collect_staging.py --manifest manifest.json --checkpoint checkpoint.json --output staging.json --report report.json --dry-run

# 로컬 HTML 픽스처 기반 스테이징 생성
python scripts/collect_staging.py --manifest manifest.json --checkpoint checkpoint.json --output staging.json --report report.json --offline-html-dir fixtures
```

### 단건 HTML 파싱 (`scripts/probe_rendered_store.py`)

로컬에 저장된 HTML을 표준 입력(stdin)으로 전달해 메뉴, 영업시간, 리필 안내 근거를 JSON으로 추출합니다.

```powershell
Get-Content sample.html -Raw -Encoding utf8 | python scripts/probe_rendered_store.py --source-id <id> --source-url <url>
```

### 오프라인 스테이징 변환 (`src/utils/data_migration.py`)

로컬 JSON 배열을 `logs/refill-contract.json` 스키마에 맞는 스테이징 JSON으로 변환하고 검증합니다. 기존 출력 파일은 덮어쓰지 않습니다.

```powershell
python -m src.utils.data_migration --input rows.json --output staging.json
```

자세한 필드 의미와 스키마 기준은 `docs/DATA_MIGRATION_GUIDE.md`를 참고하세요.

## 테스트

아래 테스트는 모두 오프라인으로 실행됩니다.

```powershell
# Windows 가상환경 기준
venv/Scripts/python.exe -m pytest src/tests/test_collection.py src/tests/test_refill_contract.py src/tests/test_discover_seoul.py src/tests/test_live_verification.py -q
```

## 레거시 구성

`run_crawler.py`, `src/automation/`, `src/core/crawler.py`, `config/` 등은 초기 실험·DB 작업물로 남아 있으며, 현재 지원되는 처리 경로가 아닙니다.
