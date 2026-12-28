# 05 · 로컬 MCP 전략 초안

**P1 · 로드맵 C** | [전략 규격](01-interface.md) · [수식](02-expression.md) · [승인](04-registry.md) · [연결](08-infrastructure.md)

자연어 대화는 각자의 Codex 또는 Claude에서 진행한다. Alpha Lab은 FastAPI의 `/mcp`에 Streamable HTTP 서버를 붙인다. 공급자 SDK, LLM 키, 모델 호출 및 자동 재시도 루프는 두지 않는다. Python MCP SDK와 공통 검증 서비스를 사용한다.

## 1. 도구와 권한

`translator/server.py`는 아래 여섯 도구만 등록한다. `translator/validation.py`는 01·02의 계약을 재사용하고 `translator/drafts.py`는 로컬 초안만 읽고 쓴다.

| 도구 | 입력 | 반환 |
|---|---|---|
| `get_available_fields` | 없음 | 공개 필드 15개의 이름·타입·단위 |
| `get_operators` | 없음 | 파서가 허용하는 연산자, 인수와 제약 |
| `get_strategy_schema` | 없음 | StrategySpec JSON 스키마, 기본값, 규격 버전 |
| `validate_expression` | expression | 형식 판정과 오류 위치·사유 |
| `save_strategy_draft` | request_id, spec, 선택적 parent_id | 초안 ID, 버전, 검토 대기 또는 미지원 상태 |
| `list_strategy_drafts` | 선택적 페이지 토큰 | 본인의 미승인 초안 요약과 다음 토큰 |

승인, 실행, Test, 성과, 공용 풀, 파일 읽기, 임의 SQL 도구는 제공하지 않는다. 저장 시 전체 명세를 다시 검사한다. 클라이언트가 보낸 작성자·승인·성과 필드와 유효하지 않은 부모는 거부한다. 같은 요청의 재전송은 기존 초안을 반환하고 같은 ID에 내용이 다르면 거부한다.

## 2. 대화와 저장

### C1. 클라이언트 지침

서버 instructions에 허용 필드와 연산자를 조회한 뒤 한 가지 수식과 설명·선택 근거를 작성하도록 안내한다. 원문을 데이터로 취급하고 제약은 서버가 강제한다. 시세와 연구 성과는 전달하지 않는다.

| 유형 | 허용 거래일 | 기본 거래일 |
|---|---|---|
| `short_reaction` | 5, 10 | 10 |
| `trend` | 20, 40 | 20 |
| `fundamental_risk` | 40, 60 | 60 |

유니버스는 `all`, `kospi`, `kosdaq`, `large`, `mid_small`만 허용한다. 별도 언급이 없으면 `all`을 쓴다. 중립화는 `none`이 기본이고 규모 쏠림 완화 요청에 `size`를 쓴다. 불명확한 기간은 먼저 질문하고 사용자가 답변을 건너뛰면 `trend`와 20일을 가정에 남긴다. 명시적으로 지정한 허용 밖의 값은 자동 변경하지 않는다.

### C2. 정상 응답 예시

```json
{
  "intent": "최근 60거래일 수익률이 높은 대형주를 20거래일마다 다시 골라줘",
  "expression": "rank(div(delta(close, 60), delay(close, 60)))",
  "explanation": "시가총액 상위 200종목 범위에서 최근 60거래일 수익률이 높을수록 높은 점수를 줍니다.",
  "horizon_type": "trend",
  "universe": "large",
  "universe_reason": "대형주를 요청했습니다.",
  "neutralize": "none",
  "rebalance_days": 20,
  "rebalance_reason": "사용자가 20거래일을 지정했습니다.",
  "assumptions": [],
  "unsupported": []
}
```

가격 비교 기간 60일과 재평가 주기 20일을 구분한다. `intent` 원문은 호출 측에서 보존한다. 모델이 만든 작성자, 승인 상태, 아이디어 ID는 신뢰하지 않는다.

### C3. 검토와 수정

- [ ] 위 JSON은 저장 요청의 `spec`이다. 필드가 없으면 근사치로 대체하지 않고 `unsupported`에 이유를 기록한다. 유효한 수식을 만들 수 없으면 대화에서 중단한다. 미지원 항목이 있는 초안은 승인할 수 없다.
- [ ] 문법 오류는 위치와 수정 힌트만 반환한다. 클라이언트에 최대 두 번 수정을 권하고 해결되지 않으면 직접 입력을 안내한다. 외부 대화 횟수는 서버가 강제하지 않는다.
- [ ] 대시보드에서 설명·조건을 확인한 버전만 승인한다. 수정 시 부모와 아이디어를 계승하고 승인을 해제한다. MCP 연결이 끊겨도 저장된 초안과 수식 직접 입력은 유지한다.

## 3. 인수 테스트

`tests/test_mcp.py`에서 두 클라이언트의 동일한 도구 요청을 재생한다. 도구 목록, 정상 예제, 미지원, 주기 위반, 승인 위조, 중복 저장, 실행 도구 호출 거절을 확인한다. 응답과 오류에 가상 성과·키 표식이 없어야 한다. 실제 연결은 [08](08-infrastructure.md)의 세 기기에서 확인한다.
