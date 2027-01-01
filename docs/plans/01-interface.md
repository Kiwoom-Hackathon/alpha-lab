# 01 · 공통 인터페이스와 데이터 연결

**P0 · 첫 작업** | [설계 4·6·8장](../../DESIGN.md) · [로드맵 A](../../IMPLEMENTATION.md) · [미정 사항](../../미정사항.md)

첫 산출물은 가상 시세 한 표를 읽고 전략 한 건을 검증해 나머지 모듈이 공유할 수 있는 예제다. Python 표준 라이브러리의 dataclass와 pandas를 사용한다. 기존 `data.prep.load`와 원본 수집기는 유지한다.

## 여덟 문서의 사용법

| 순서 | 시작 조건 | 독립적으로 확인할 결과 |
|---|---|---|
| 01 공통 명세 | [전처리 코드](../../data/prep.py) | 날짜·종목 키, 전략안, 테스트 자료 |
| [02 수식](02-expression.md) | 01 필드와 입력 예제 | 수식 하나를 일별 점수로 변환 |
| [03 백테스트](03-backtest.md) | 01 입력과 가상 점수 | 주문·체결·잔고·성과 대조 |
| [04 검증과 저장](04-registry.md) | 01 전략안과 고정 성과 | 통과 후보 조회 및 제출 횟수 제한 |
| [05 MCP 초안](05-translator.md) | 01 명세와 02 파서 | 사용자 확인이 필요한 전략안 |
| [06 화면](06-ui.md) | 01·04·05의 고정 응답 | 입력부터 후보 조회까지 재현 |
| [07 공용 알파풀](07-alpha-pool.md) | 03·04의 IS 결과와 후보 | 내보내기와 병합 전 상관 검사 |
| [08 실행 환경](08-infrastructure.md) | 05~07의 서비스와 검사 | 개인별 실행, MCP 연결과 CI |

02~04는 공통 예제로 병렬 개발한다. P0 통합 때는 사람이 수식과 조건을 직접 입력해 확인한다. P1의 모델이나 웹 서버가 없어도 같은 검증 경로를 사용한다.

**문서 기준** — 원격 main `e8f2c24`. DESIGN.md의 수치와 제약이 기준이다. 아래 여덟 문서에 새로 제시하는 파일명, Python 서명, 내부 상태명과 테스트 데이터는 구현 제안이다. **미정** 항목의 예시값을 운영 기본값으로 쓰지 않는다. 모든 명령은 저장소 루트에서 실행한다. 각 작업에서 실패 테스트를 먼저 실행하고 구현 후 같은 명령으로 성공을 확인한다.

## 1. 모듈 사이에 전달할 값

| 값 | 생산 → 소비 | 최소 계약 |
|---|---|---|
| market | data → expr, backtest | 날짜와 내부 종목코드를 열로 갖는 긴 표 |
| eligible | backtest.universe → expr, backtest.engine | market과 인덱스가 같은 bool Series. 해당 날짜의 유니버스 포함 여부 |
| scores | expr → backtest | `date, code, alpha_score`. market과 같은 키, 점수는 float 또는 NaN |
| StrategySpec | 직접 입력 또는 MCP 초안 → 승인·실행 | 아래 11개 항목과 서버가 관리하는 별도 버전 |
| BacktestResult | backtest → registry | 구간·버전·일별 성과·체결·시작일별 요약. [03](03-backtest.md) 참조 |
| 공개 결과 | registry → ui | IS 지표, IS 사유, Test 통과 여부, 후보 ID. [04](04-registry.md) 참조 |

### 파일과 함수

- `contracts.py` 신규 — 공통 전략 형식, 허용값, 필드 오류. 데이터 모듈과 모델 SDK를 import하지 않는다.
- `data/market.py` 신규 — `load_market(start, end, *, columns=None) -> pd.DataFrame`, `validate_market(frame) -> None`. 기존 `prep.load` 호출을 감싼다.
- `data/prep.py` 수정 대상 — 원본 캐시와 종목 분류 시점 검증만 보완한다.
- `tests/conftest.py` 신규 — 작은 시세표, 정상 전략안, 고정 평가 결과를 fixture로 공유한다. 파일 입출력은 `tmp_path`에 한정한다.

```python
@dataclass(frozen=True)
class StrategySpec:
    intent: str
    expression: str
    explanation: str
    horizon_type: str
    universe: str
    universe_reason: str
    neutralize: str
    rebalance_days: int
    rebalance_reason: str
    assumptions: tuple[str, ...]
    unsupported: tuple[str, ...]

def parse_spec(payload: dict) -> StrategySpec: ...
def validate_market(frame: pd.DataFrame) -> None: ...
```

JSON 배열은 검증 후 tuple로 변환한다. 잘못된 값은 `ValueError` 하위 오류에 `field, reason`을 담아 반환한다. `bool`을 정수 주기로 허용하지 않는다. 형식 검증과 실행 적격성은 분리한다. 미지원 목록이 있는 응답은 표시할 수 있으나 실행할 수 없다.

MCP의 저장 요청은 위 전략안과 별도로 요청 ID와 선택적 부모 초안 ID를 받는다. 작성자, 아이디어 연결, 승인 상태와 버전은 서비스가 관리한다. 공용 내보내기는 [07의 허용 필드](07-alpha-pool.md)만 새로 구성한다. 초안과 실행 로그를 통째로 직렬화하지 않는다.

### 실제 입력 계약

- `date`는 시간 없는 거래일, `code`는 앞자리 0과 분리 접미사를 보존하는 문자열이다. 두 열은 필수이며 결측·중복을 거절한다. 날짜, 코드 순으로 정렬하고 인덱스를 재설정한다.
- `prep.FIELDS`의 15개만 수식에 공개한다. 가격 `open/high/low/close/ret`, 거래 `volume/value/mcap/shares`, 재무 `assets/debt/equity/revenue/op_income/net_income`이다. 가격은 수정 가격, 금액은 원, 수익률은 소수다.
- `data.reports.REPORT_FIELDS`의 `text_change/revenue_growth/op_income_change`도 수식에 공개한다. 코스닥 대상 전략에서만 쓰며 `data/processed/reports.parquet`가 필요하다.
- `prep.ENGINE_FIELDS`는 주문과 품질 점검에만 쓴다. `raw_open`은 체결용, `isu_cd`는 원본 식별용이다. `code`가 바뀐 전후를 하나의 이동 창에 넣지 않는다.
- `prep.load`가 자동으로 붙이는 `date, code`는 요청 열에서 뺀다. 누락 열과 결측 셀을 구별한다. 누락 열은 오류이며 결측 셀은 0으로 채우지 않는다.
- `data/processed/meta.json`의 version을 실행 시점에 기록한다. 전처리 후 원본이 바뀌면 저장된 버전과 재계산한 버전을 구별한다. 기존 버전은 경로와 크기 등을 사용하므로 전체 내용의 동일성을 보장하지 않는다.

## 2. 구현 순서와 테스트

### A1. 입력 표와 전략안

- [ ] `tests/test_contracts.py`에 날짜 역순, 중복 키, 코드 `000150_2`, 잘못된 주기, 추가 JSON 필드 예제를 작성한다. `python -m pytest -q tests/test_contracts.py`로 실패를 확인한다.
- [ ] 위 계약을 구현하고 [05의 허용 조합](05-translator.md)을 한곳에서 검증한다. 수식 구문 검증은 02에 맡긴다.
- [ ] 같은 명령을 다시 실행한다. 역순 입력은 정렬되고 중복 키와 `trend + 10일`은 오류여야 한다.

### A2. 과거 시점 보존

- [ ] `tests/test_prep.py`에 2025년 사업연도 파일, 2024년 파일 속 2025년 접수 행, 같은 코드의 증권 유형 변경을 추가한다.
- [ ] `read_accounts()`에서 파일 연도를 읽기 전에 검사하고, 허용한 파일 안에서도 접수일 상한을 적용한다. `add_security_type()`의 최신 분류 일괄 적용이 안전한지 확인하고 변경 이력은 당일 또는 이전 자료만 연결한다.
- [ ] `python -m pytest -q tests/test_prep.py tests/test_dart.py tests/test_krx.py`로 검증한다. 2024-12-31은 허용하고 2025-01-01은 평가 입력에서 제외한다. 접수일 당일에는 재무 값을 볼 수 없고 결산일 +270일은 유효, +271일은 결측이다.

### A3. 연결 확인

| date | code | close | eligible | 기대하는 1일 변화율 |
|---|---|---:|---|---:|
| 2024-01-02 | 000001 | 100 | 참 | NaN |
| 2024-01-02 | 000002 | 200 | 참 | NaN |
| 2024-01-03 | 000001 | 110 | 참 | 0.10 |
| 2024-01-03 | 000002 | 190 | 참 | -0.05 |
| 2024-01-04 | 000001_2 | 55 | 참 | NaN |

- [ ] `tests/test_market.py`에서 이 표를 연도별 Parquet로 저장·재로딩한다. 실제 `prep.load`에 맞춰 임시 출력 폴더를 지정한다. `python -m pytest -q tests/test_market.py`를 실행한다.
- [ ] 02 연결 후 `div(delta(close, 1), delay(close, 1))`의 결과를 위 표와 대조한다. 부동소수 비교에는 허용 오차를 둔다.

**완료 조건** — API 키 없이 입력을 재현하고, 행을 섞어도 같은 날짜·코드에 같은 값이 연결된다. 02~04 담당자가 동일 fixture를 사용할 수 있다.
