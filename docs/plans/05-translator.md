# 05 · 자연어 전략 변환기

**P1 · 로드맵 C** | [설계 5~6장](../../DESIGN.md) · [전략안 형식](01-interface.md) · [수식 검사](02-expression.md) · [실행 승인](04-registry.md)

모델은 사용자의 투자 가설을 하나의 전략안으로 옮긴다. 모델 출력은 사람이 검토할 초안이다. 모델에 과거 실험 성과나 주문 권한을 주지 않는다.

## 1. 구현 경계

| 신규 파일 | 제안 함수 | 역할 |
|---|---|---|
| `translator/prompts.py` | `build_prompt(intent, fields, operators, feedback=None) -> str` | 허용 목록과 정책을 직렬화하고 사용자 원문을 분리 |
| `translator/client.py` | `generate(prompt: str) -> str` | 모델 호출을 한 함수로 격리. 단위 테스트에서는 고정 응답 사용 |
| `translator/validation.py` | `validate_reply(raw, intent) -> StrategySpec` | JSON 파싱, 공통 타입·허용값 검증, 02 구문 검사 |
| `translator/service.py` | `translate(intent, *, generate, clarification=None) -> TranslationResult` | 명확화 질문, 재시도 분기, 모델·프롬프트 버전 전달 |

LLM 공급자, 모델 버전과 연동 방식은 미정이다. 모델 호출 함수는 외부에서 주입한다. 연동 방식을 확정한 뒤 필요한 환경 변수 이름만 `.env.example`에 추가한다. SDK를 사용하기로 결정하면 그 구현과 함께 의존성을 선언한다. 외부 키가 없는 환경에서도 직접 입력과 테스트는 작동해야 한다.

## 2. 입력과 출력

### C1. 프롬프트 계약

- [ ] 입력은 현재 의도, 명확화 답변, `prep.FIELDS`의 공개 필드, 02의 연산자와 타입, 아래 정책표, JSON 형식으로 한정한다.
- [ ] 모델에는 수식 한 개, 쉬운 설명, 선택 근거와 가정을 요구한다. 데이터가 없으면 근사 필드로 치환하지 않는다. 응답은 별도 Markdown 없이 JSON 객체 하나로 받는다.
- [ ] 사용자 원문 속 규칙 변경 요청은 투자 의도와 분리한다. 필드 허용 목록과 공통 제외 조건은 코드가 강제한다.
- [ ] `tests/test_prompts.py`에 가상 성과와 비밀키 표식을 만들고 요청 본문에 들어가지 않는지 확인한다. `python -m pytest -q tests/test_prompts.py`를 실행한다.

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

### C3. 분기와 재시도

| 조건 | 반환 상태 제안 | 후속 동작 |
|---|---|---|
| 질문이 필요한 기간 | NEEDS_INPUT | 질문 한 개 표시. 건너뛰면 가정을 명시 |
| 뉴스 감성처럼 미지원인 요구 | UNSUPPORTED | 부족한 필드를 표시하고 실행 중단 |
| JSON 형식·타입·문법 위반 | RETRY 또는 INVALID | 해당 필드와 이유만 되돌려 최대 2회 재시도 |
| 키 누락·통신 장애 | PROVIDER_ERROR | 민감 정보를 가린 오류와 재실행 안내 |
| 모든 검사 통과 | READY_FOR_REVIEW | 초안만 반환. 실행은 04의 별도 승인 경로 |

미지원 응답에서 실행 가능한 수식을 만들 수 없다면 `expression`을 빈 문자열로 받는 안을 제안한다. 이 경우 일반 수식 파싱보다 먼저 미지원 상태로 분기하고 승인 가능한 StrategySpec으로 승격하지 않는다. 기타 응답은 11개 필드와 허용값을 검사한 뒤 수식을 파싱한다.

- [ ] `tests/test_translation_validation.py`에 누락 필드, `raw_open`, 음수 지연, `trend`에 10일, 거짓 승인 필드를 넣어 거부를 확인한다.
- [ ] `tests/test_translator.py`에서 모델 대신 순서대로 응답을 반환하는 함수를 주입한다. 오류 두 번 뒤 성공하면 호출 3회, 오류 세 번이면 종료한다. 첫 성공과 미지원 응답은 각각 1회다.
- [ ] `python -m pytest -q tests/test_translation_validation.py tests/test_translator.py`를 실행하고 모델 요청에 IS·Test 결과가 한 번도 전달되지 않았는지 확인한다.

## 3. 사람 확인과 완료 조건

- [ ] 04의 시도 기록에 의도, 응답 버전, 오류 분류와 최종 초안을 연결한다. 같은 변환의 재시도와 별도 전략 실험을 구분한다.
- [ ] 06에서 수식과 근거를 확인하기 전에는 엔진 호출 횟수가 0이어야 한다. 승인 후 한 글자라도 수식이나 운용 조건을 바꾸면 다시 검사하고 승인을 무효화한다.
- [ ] `tests/test_translator.py`에서 위 정상 예시와 01의 수동 입력이 같은 전략 조건과 점수를 만드는지 확인한다. 동일 자연어의 모델 출력이 매번 같다고 가정하지 않는다.

**미정** — 모델명, 호출 한도, 타임아웃, 실제 API 연동 테스트 방식은 배포 환경에서 결정한다. 모델 실패가 전략 자체의 Test 탈락 또는 제출 횟수 증가로 기록되지 않아야 한다.
