# 04 · 전략 검증과 알파풀 저장

**P0 · 로드맵 E·F** | [설계 8~10장](../../DESIGN.md) · [성과 입력](03-backtest.md) · [공개 화면](06-ui.md)

전략별로 당일 종목을 다시 고른 결과를 검증한다. 후보 풀에는 선정 규칙과 운용 조건을 보관한다. 종목 명단은 실행 이력에 속한다. SQLite와 Python 표준 `sqlite3`를 사용한다.

## 1. 구현 경계

| 신규 파일 | 함수 | 책임 |
|---|---|---|
| `registry/gates.py` | `evaluate_is(metrics, peers, rules)`, `evaluate_test(metrics, rules)` | DB와 무관한 판정 함수. 각 조건의 상태와 사유 반환 |
| `registry/statistics.py` | `nw_t(excess, lags)`, `peer_correlations(series, peers)` | 비용 전 t값과 일간 초과수익 상관 계산 |
| `registry/schema.sql`, `registry/store.py` | `create_attempt(...)`, `reserve_test(...)`, `save_result(...)` | 시도 이력, 제출 제한, 결과와 후보 저장 |
| `registry/service.py` | `approve(attempt_id, revision)`, `run_is(attempt_id)`, `submit_test(attempt_id)` | 승인 확인, 구간별 실행, 판정과 기록 연결 |
| `registry/queries.py` | `history(filters)`, `candidates(filters)` | 화면에 허용한 필드만 반환 |

판정은 `PASS / FAIL / INCOMPLETE`로 구분하는 안을 사용한다. **INCOMPLETE**는 필수 지표 누락이나 데이터 검증 미완료 상태다. 이를 통과로 처리하지 않는다. API 오류와 전략 탈락도 구분한다.

## 2. 구간과 통과 기준

| 구간 | 사용 범위 | 제약 |
|---|---|---|
| 준비 | 2014년부터 필요한 과거 창 | 신호 준비에만 사용. 손익과 제출 횟수에 포함하지 않음 |
| IS | 2015-01-01~2021-12-31 | 지표·탈락 사유 공개. 재무 전략은 실제 관측 가능 시작일 기록 |
| Test | 2022-01-01~2024-12-31 | 같은 승인본의 IS 통과 이후만 실행. 외부에는 통과·탈락만 공개 |
| OOS | 2025-01-01 이후 | 요청 자체를 거절. 로더와 캐시에서도 방어 |

Test 지표를 계산할 때 과거 이동 창을 채울 수 있지만 IS 손익을 포함하지 않는다. 승인된 수식·주기·유니버스·중립화를 변경하면 별도 시도로 기록한다.

### E1. 고정 지표로 판정부터 구현

| 입력 이름 제안 | IS | Test | 반드시 실패하는 경계 예제 |
|---|---|---|---|
| `net_excess` | > 0 | > 0 | 비용 후 시장 대비 0 |
| `random_percentile` | > 0.95 | 제외 | 정확히 0.95 |
| `nw_t_before_cost` | ≥ 1.65 | 제외 | 1.6499 |
| `positive_years` | 7년 중 ≥ 5, 짧으면 ceil(2N/3) | 제외 | 7년 중 4년, 5년 중 3년 |
| `stress_excess` | > 0 | > 0 | 편도 0.5%에서 0 |
| `mdd_gap` | ≤ 0.10 | ≤ 0.10 | 시장 −30%, 전략 −40.01% |
| `peer_corr` | 모든 기존 후보와 < 0.70 | 제외 | 한 전략과 정확히 0.70 |

- [ ] `tests/test_gates.py`에 위 경계의 직전·동일·직후 값을 넣는다. `python -m pytest -q tests/test_gates.py`로 실패를 확인하고 조건식을 구현한다.
- [ ] MDD 차이는 `abs(전략 MDD) - abs(시장 MDD)`로 통일한다. 10%p 경계에서 부동소수 오차로 탈락하지 않게 한다. 참조 전략이 없는 최초 후보와 비교 자료가 없는 오류를 구분한다.
- [ ] 합격 예제는 초과수익 0.04, 무작위 백분위 0.96, t값 1.65, 양수 5/7년, 스트레스 0.01, MDD 차이 0.10, 상관 0.69다. 한 항목씩 실패값으로 바꿔 IS와 Test의 판정 차이를 확인한다.
- [ ] IR·IC·ICIR·Rank IC·창 길이 민감도·9거래일 분포는 참고 결과로만 기록한다. 필수 관문에 추가하지 않는다.

### E2. 통계 입력 연결

- [ ] 03의 일별 수익률에서 같은 날짜의 선택 유니버스 동일비중 수익률을 뺀다. 비용 전 시계열의 평균을 Newey–West 표준오차로 나눈다. 시차는 명시적 인수로 받는다.
- [ ] [07](07-alpha-pool.md)의 최신 main 커밋을 실행에 고정하고 날짜별 단순평균 시계열을 공용 전략별로 정렬한다. 양쪽 모두 유효한 IS 거래일이 251일 이하면 보류하고 252일 이상이면 전체 교집합에서 상관을 계산한다. 가격 수준이나 누적 순자산, 종목 중복률을 사용하지 않는다. 설계의 부호 있는 상관계수를 임의로 절댓값으로 바꾸지 않는다.
- [ ] `tests/test_statistics.py`에서 순서를 섞은 같은 시계열의 상관 1, 반대 시계열 −1, 상수열의 계산 불가를 확인한다. `python -m pytest -q tests/test_statistics.py`를 실행한다.
- [ ] 기준과 분석 옵션을 버전별로 고정한다. Newey–West 시차, 연간 표본과 무작위 비교군의 집계 방식은 결정 전까지 테스트 인수로 전달한다.

## 3. 저장과 제출 흐름

### F1. 논리 스키마 제안

| 테이블 | 키·관계 | 저장 내용 |
|---|---|---|
| ideas | idea_id PK | 최초 의도와 작성자, 생성 시각 |
| attempts | attempt_id PK, idea_id FK, parent_attempt_id FK | 시도자, 전략 JSON, 승인 버전·시각, 입력 출처·MCP 규격 버전, 상태, 실패 사유 |
| runs | run_id PK, attempt_id FK | IS/Test 구분, 데이터·설정·기준 버전, 비교한 풀 커밋, 최대 상관·대상 ID, 평가 시작과 종료, 결과 상태 |
| test_submissions | UNIQUE(idea_id, slot), UNIQUE(request_id) | slot 1~3, attempt_id, 예약과 종료 상태 |
| metrics | run_id FK, metric_name | 수치와 관문별 내부 판정. 공개 조회와 분리 |
| strategies | strategy_id PK, 통과한 attempt_id 참조 | 전략안 스냅샷, 통과 시각, 기준 버전, 후보 유효 상태 |

- [ ] `tests/test_store.py`에서 임시 SQLite 파일을 열고 외래키 검사를 활성화한다. 실패·파일럿·수정 이력을 넣고 재시작 후 부모 관계와 누적 시도 수를 조회한다.
- [ ] 외부 DB 연결 없이 `python -m pytest -q tests/test_store.py`를 통과시킨다. 원본 시세는 Parquet에 두고 결과에는 버전만 연결한다.

로컬 후보의 내보내기 상태와 공용 풀의 병합 상태를 분리한다. PR 거절·재검증은 Test를 재실행하지 않는다.

### F2. 승인과 Test 제출

1. 직접 입력과 MCP 초안 모두 최초 시도를 남긴다. 승인한 버전과 현재 버전이 다르면 실행을 거부한다.
2. IS가 통과한 동일 전략안만 Test를 요청할 수 있다. 개인 SQLite에서 원안과 파생안은 동일 idea_id를 상속한다. 개인별 아이디어당 3회이며 로컬 작성자 식별자는 서버 설정에서 읽는다. 다른 사람의 DB와 합산하지 않는다. Test 요청 전 풀 변경 시 IS 상관을 재검사하고 보류·탈락이면 슬롯을 쓰지 않는다.
3. **동시 실행 제안** — SQLite 쓰기 트랜잭션에서 동일 request_id를 조회하고 남은 슬롯을 예약한다. 중복 요청은 기존 실행을 반환한다. 예약 직후 트랜잭션을 닫고 긴 백테스트는 밖에서 실행한다.
4. 결과 저장과 로컬 후보 등록은 하나의 트랜잭션으로 묶는다. 두 구간 모두 통과했을 때만 등록한다. 테스트용 가상 실행은 별도 임시 DB를 쓴다.
5. 기준 버전 변경 시 기존 후보를 재판정 대상으로 표시한다. 과거 실행 결과를 덮어쓰지 않는다.

- [ ] `tests/test_registry_service.py`에서 미승인 실행, IS 탈락 후 제출, 같은 개인의 파생안 네 번째 제출 차단과 별도 개인 DB의 첫 제출 허용, 남은 한 슬롯에 동시 요청 두 개, 재전송을 검사한다.
- [ ] `python -m pytest -q tests/test_store.py tests/test_registry_service.py` 실행. 남은 한 슬롯에는 신규 실행 1건만 허용한다. Test 수치나 세부 실패 관문이 공개 오류 응답에 포함되지 않는지 검사한다.

**미정** — 실행 장애 시 슬롯 회수, 원안 연결이 없는 유사 수식, 지표 접근 통제와 백업은 [미정 사항 3절](../../미정사항.md)에 따른다. 독립된 로컬 DB만으로 팀 전체 제출 제한을 보장한다고 표시하지 않는다.

## 4. P0 인수 테스트

`tests/test_manual_pipeline.py`에서 사람이 `rank(div(delta(close, 5), delay(close, 5)))`와 조건을 입력하고 승인한다. 60거래일 이상의 준비 자료와 두 평가 구간의 가상 시세를 넣는다. 유니버스가 충분히 크도록 여러 종목을 만들고 Test의 상위 종목은 IS와 다르게 한다.

- [ ] 실제 수식과 엔진 경로에서 IS와 Test가 같은 설정을 사용하고 종목은 새로 선정되는지 확인한다.
- [ ] 고정 성과를 주입한 별도 시나리오에서 IS 탈락, Test 탈락, 양쪽 통과를 각각 재현한다. 후보는 마지막 경우에만 한 건 생긴다.
- [ ] `python -m pytest -q tests/test_manual_pipeline.py`를 키와 UI 없이 통과한다. 실제 전략의 실사용 여부는 설계 12장의 별도 점검을 따른다.
