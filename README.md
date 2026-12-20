# Refill Spot Crawler

Refill Spot 서비스에서 사용하는 서울 지역 무한리필 음식점 데이터 수집·검증 및 오프라인 스테이징 JSON 생성 도구입니다.

운영 데이터베이스에 직접 연결하거나 자동으로 게시하지 않으며, 검토 가능한 로컬 JSON 산출물만 생성합니다.

## 동작 원칙

- **로컬 스테이징 전용**: 모든 지원 스크립트는 로컬 JSON 파일만 생성하며 운영 DB에 쓰지 않습니다.
- **오프라인 검증 우선**: dry-run과 로컬 HTML 픽스처로 네트워크 접근 없이 파싱·계약을 검증할 수 있습니다.
- **명시적 권한 확인 및 중단 정책**: 라이브 조회에는 `--confirm-source-permission` 플래그가 필요하며, 설치된 `ego-browser` CLI의 격리된 태스크 공간으로 순차 조회합니다. 접근 차단이나 CAPTCHA가 감지되면 우회하지 않고 즉시 중단합니다.
- **최소 정보 보존**: 리뷰·이미지·계정 정보는 저장하지 않습니다. 일반 메뉴와 명시적 리필 근거를 분리해 기록하며, 확인 상태(`confirmed`)는 출처 표기 근거를 뜻할 뿐 현재 영업이나 제공 여부를 보증하지 않습니다.

## 프로젝트 구조

```text
refill-spot-crawler/
├── scripts/
│   ├── collect_staging.py        # 매니페스트 기반 스테이징 JSON 수집
│   ├── discover_seoul.py         # 서울 자치구 신규 보류 후보 탐색
│   ├── verify_live_stores.py     # 렌더링 페이지 기준 현재 정보 대조
│   └── probe_rendered_store.py   # stdin 렌더링 HTML 단건 파싱
├── src/
│   ├── core/
│   │   ├── collection.py         # 매니페스트 검증, 체크포인트, 수집 제어
│   │   ├── refill.py             # 메뉴 및 리필 근거 추출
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
│   └── DATA_MIGRATION_GUIDE.md   # 스테이징 계약 및 상위 앱 인계 기준
├── requirements.txt
└── .env.sample
```

## 설치

```bash
git clone https://github.com/webstrdy00/refill-spot-crawler.git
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

- 오프라인 검증과 스테이징 변환만 사용할 때는 별도 브라우저가 필요하지 않습니다.
- 라이브 조회 스크립트를 실행할 때는 `ego-browser` CLI가 설치되어 있어야 합니다.

## 주요 사용법

### 스테이징 수집 (`scripts/collect_staging.py`)

매니페스트 JSON을 기준으로 로컬 스테이징 파일과 실행 보고서를 생성합니다. 체크포인트를 유지하므로 중단 후 같은 경로로 재개할 수 있습니다.

```powershell
# 입력 및 정책 검증 (네트워크 요청·파일 쓰기 없음)
python scripts/collect_staging.py --manifest manifest.json --checkpoint checkpoint.json --output staging.json --report report.json --dry-run

# 오프라인 HTML 픽스처 기반 스테이징 생성
python scripts/collect_staging.py --manifest manifest.json --checkpoint checkpoint.json --output staging.json --report report.json --offline-html-dir fixtures

# 출처 권한 확인 후 라이브 조회
python scripts/collect_staging.py --manifest manifest.json --checkpoint checkpoint.json --output staging.json --report report.json --confirm-source-permission
```

### 서울 신규 후보 탐색 (`scripts/discover_seoul.py`)

기존 매니페스트에 없는 서울 자치구 검색 결과를 보류 후보(pending candidate) JSON으로 수집합니다. 검색 노출만으로 소재지나 리필 적격 여부가 확정되지 않으며 별도 검토가 필요합니다.

```powershell
python scripts/discover_seoul.py --existing-manifest manifest.json --checkpoint discovery-checkpoint.json --output pending-candidates.json --confirm-source-permission
```

### 렌더링 페이지 검증 및 단건 파싱

```powershell
# 매니페스트 대상의 현재 렌더링 결과 대조 (로컬 JSON 출력)
python scripts/verify_live_stores.py --manifest manifest.json --output verification.json --confirm-source-permission

# 저장된 렌더링 HTML을 stdin으로 전달해 메뉴·영업시간·리필 근거 추출
Get-Content rendered.html -Raw -Encoding utf8 | python scripts/probe_rendered_store.py --source-id <id> --source-url <url>
```

### 오프라인 스테이징 변환 (`src/utils/data_migration.py`)

로컬 크롤러 JSON 배열을 `logs/refill-contract.json` 스키마에 맞는 스테이징 JSON으로 변환하고 검증합니다. 기존 출력 파일은 덮어쓰지 않습니다.

```powershell
python -m src.utils.data_migration --input crawler-rows.json --output staging.json
```

자세한 스테이징 필드 의미와 상위 프로젝트 인계 기준은 `docs/DATA_MIGRATION_GUIDE.md`를 참고하세요.

## 테스트

아래 테스트는 모두 오프라인으로 실행되며 네트워크나 외부 브라우저에 접근하지 않습니다.

```powershell
# Windows 가상환경 기준
venv/Scripts/python.exe -m pytest src/tests/test_collection.py src/tests/test_refill_contract.py src/tests/test_discover_seoul.py src/tests/test_live_verification.py -q
```

## 레거시 구성

`run_crawler.py`, `src/automation/`, `src/core/crawler.py`, `config/` 등은 초기 크롤링·자동화·DB 마이그레이션 작업물로 남아 있으며, 현재 지원되는 수집 및 운영 반영 경로가 아닙니다.
