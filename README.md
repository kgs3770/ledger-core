# Ledger Core — 이중원장 기반 송금 코어

계좌 잔액을 숫자로 저장해 두고 더하고 빼는 방식이 아니라, 모든 돈의 이동을
복식부기 분개로 기록하고 잔액은 분개 합계에서 도출하는 송금 코어입니다.
입금, 출금, 계좌 간 송금(수수료 포함), 역분개를 통한 거래 취소를 지원합니다.

## 핵심 설계 결정

### 왜 이중원장인가

잔액 컬럼을 직접 갱신하면 "왜 이 잔액이 됐는지"를 나중에 추적할 수 없고,
버그 한 번으로 돈이 생기거나 사라져도 발견할 방법이 없습니다.
이 프로젝트는 모든 거래를 차변 합계 = 대변 합계인 분개 행들의 집합으로만
기록합니다. 고객 계좌는 부채(liability), 시스템 현금은 자산(asset),
수수료는 수익(revenue) 계정으로 두어, 입금 한 건도
"시스템 현금 차변 / 고객 계좌 대변"처럼 상대 계정이 항상 존재합니다.
덕분에 전체 원장의 차변 합계와 대변 합계가 다르면 즉시 이상을 알 수 있고,
잔액은 언제든 분개를 다시 합산해 재계산할 수 있습니다.

### 멱등성

돈이 움직이는 모든 요청은 `Idempotency-Key` 헤더가 필수입니다.
네트워크 오류로 같은 요청을 재전송해도 같은 키이면 기존 거래 결과를
그대로 반환하고 중복 처리하지 않습니다. 같은 키에 다른 요청 본문이 오면
409로 거절합니다. 키는 거래 테이블에 유니크 제약으로 저장되며,
동시 삽입 경합이 발생하면 먼저 커밋된 거래를 반환합니다.

### 동시성 제어

잔액 확인과 분개 기록 사이에 다른 거래가 끼어들면 잔액이 음수가 될 수
있습니다. PostgreSQL에서는 관련 계좌 행을 계좌 id 순으로
`SELECT ... FOR UPDATE` 잠가 이 구간을 직렬화합니다. id 순으로 잠그기
때문에 양방향 동시 송금에서도 교착이 발생하지 않습니다.
행 잠금을 지원하지 않는 SQLite에서는 프로세스 내 쓰기 잠금으로 같은
구간을 직렬화합니다. 동시 출금 10건 중 잔액 범위 안에서만 성공하는지,
양방향 동시 송금에서 총액이 보존되는지를 테스트로 검증합니다.

### 거래 취소는 역분개로

기록된 분개는 삭제하거나 수정하지 않습니다. 취소는 반대 방향 분개를
새 거래로 쌓는 역분개(reversal)로 처리하고, 원거래는 `reversed` 상태로
표시합니다. 이미 취소된 거래와 역분개 자체는 다시 취소할 수 없습니다.

### 감사 로그와 무결성 검증

계좌 생성과 모든 거래는 행위자(`X-Actor` 헤더), 시각, 분개 내역과 함께
감사 로그에 남습니다. `GET /ledger/verify`는 전체 차변/대변 합계 대조,
계좌별 잔액 재계산, 고객 계좌 음수 잔액 여부를 한 번에 검증합니다.

## 아키텍처

```
app/
  main.py      FastAPI 라우터 (API 계층 + `/` 대시보드 + `/ui/journal`)
  services.py  이중원장 코어 로직 (분개, 멱등성, 동시성, 역분개, 검증)
  models.py    Account / Transaction(전표) / Entry(분개 행) / AuditLog
  schemas.py   요청/응답 스키마
  db.py        엔진/세션 (SQLite WAL, PostgreSQL 행 잠금)
  config.py    환경변수 설정
  templates/
    dashboard.html  `/` 웹 대시보드 (단일 파일, 외부 CDN 없음)
tests/
  test_ledger.py       정상 흐름, 멱등성, 잔액 부족, 역분개, 무결성
  test_concurrency.py  동시 출금, 양방향 동시 송금
  test_ui.py           대시보드 HTML, `/ui/journal` 분개장
```

금액은 원 단위 정수이며 분개 행 금액은 항상 양수, 방향은
`direction`(debit/credit)으로 구분합니다.

## 실행 방법

### 로컬 (SQLite)

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

서버가 뜨면 시스템 계정(현금, 수수료)이 자동 생성됩니다.
API 문서는 `http://localhost:8000/docs`, 웹 대시보드는 `http://localhost:8000/`에서 확인할 수 있습니다.

### Docker (PostgreSQL)

```bash
docker compose up --build
```

`DATABASE_URL` 환경변수로 접속 정보를 바꿀 수 있습니다. 예시는
`.env.example`을 참고하세요.

## 웹 대시보드 (`/`)

`GET /`은 이중원장을 실시간으로 보여 주는 웹 대시보드를 반환합니다.
외부 CDN 없이 순수 HTML/CSS/JS로 작성되어 오프라인에서도 100% 렌더링되며, 기존 API 경로·스키마는 변경하지 않습니다.

- **상단 KPI** — 총 차변(Total Debit), 총 대변(Total Credit), 원장 정합성 배지(`BALANCED`/`UNBALANCED`),
  활성 계좌 수, 총 거래 건수
- **계좌별 실시간 잔액** — 시스템 계정(현금·수수료 수익)과 고객 계좌 구분, 계좌별 차변·대변 합계와 잔액
- **거래 실행 패널** — 입금·송금(수수료 포함)·출금·역분개를 UI에서 바로 실행하고
  사용된 `Idempotency-Key`와 분개 결과를 확인 (같은 키 재전송 시 기존 거래 반환)
- **복식부기 분개장(Journal Entries)** — 차변(DEBIT)/대변(CREDIT) 쌍으로 기록되는 이중원장 내역과 대차 합계
- **거래 이력(Transactions)** — 전표 단위 요약, 정상 전표는 버튼 한 번으로 역분개
- 다크/라이트 테마 전환, 10초 자동 갱신, 반응형 레이아웃

![ledger-core 이중원장 웹 대시보드](docs/ledger_core_dashboard.png)

*이중원장 웹 대시보드 — 총 차변·총 대변·정합성 배지, 계좌별 실시간 잔액, 거래 실행 패널, 복식부기 분개장, 거래 이력*

## 사용 예시

```bash
# 계좌 생성
curl -X POST localhost:8000/accounts -H 'Content-Type: application/json' \
  -d '{"owner_name": "김광성"}'

# 입금 (Idempotency-Key 필수)
curl -X POST localhost:8000/transactions/deposit \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: dep-001' \
  -d '{"account_id": "<계좌ID>", "amount": 100000}'

# 송금 (수수료 500원 포함)
curl -X POST localhost:8000/transactions/transfer \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: tr-001' \
  -d '{"from_account_id": "<보내는계좌>", "to_account_id": "<받는계좌>", "amount": 30000, "fee_amount": 500}'

# 원장 무결성 검증
curl localhost:8000/ledger/verify
```

## API 목록

| 메서드 | 경로 | 설명 |
| --- | --- | --- |
| GET | `/` | 이중원장 웹 대시보드 (HTML, API 문서에서 제외) |
| GET | `/health` | 헬스체크 |
| POST | `/accounts` | 계좌 생성 |
| GET | `/accounts` | 계좌 목록 (시스템 계정 포함) |
| GET | `/accounts/{id}` | 계좌 조회 (잔액은 분개 합계에서 도출) |
| POST | `/transactions/deposit` | 입금 |
| POST | `/transactions/withdrawal` | 출금 |
| POST | `/transactions/transfer` | 송금 (수수료 선택) |
| POST | `/transactions/{id}/reverse` | 역분개로 거래 취소 |
| GET | `/transactions/{id}` | 거래 조회 |
| GET | `/accounts/{id}/transactions` | 계좌 거래 내역 (페이지네이션) |
| GET | `/audit-logs` | 감사 로그 조회 (페이지네이션) |
| GET | `/ledger/verify` | 원장 무결성 검증 |
| GET | `/ui/journal` | 대시보드용 분개장 (최신 전표 + 계정 정보, `?limit=`) |

돈이 움직이는 요청은 `Idempotency-Key` 헤더가 필수이고,
`X-Actor` 헤더로 행위자를 지정하면 감사 로그에 기록됩니다.
잔액 부족, 자기 자신 송금은 422, 멱등키 본문 불일치와 중복 취소는
409로 응답합니다.

## 테스트

```bash
pip install -r requirements-dev.txt
pytest
```

정상 흐름, 멱등 재요청, 잔액 부족, 동시 출금, 역분개, 원장 무결성
검증, 웹 대시보드·분개장 엔드포인트를 포함합니다.
