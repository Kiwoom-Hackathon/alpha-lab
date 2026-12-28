# alpha-lab
알파풀 구축을 위한 플랫폼

## 로컬 MCP 시작

현재 지원 범위는 공통 입력 계약, 시세 로딩, 수식 문법 검증과 개인별 전략 초안 저장이다.
백테스트 실행과 승인 화면은 아직 제공하지 않는다. 저장소 루트에서 Python 3.13 기준으로 실행한다.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pytest -q
.venv/bin/python -m uvicorn translator.server:create_app --factory --host 127.0.0.1 --port 8000
```

Docker를 쓰는 경우 위 서버 실행 대신 `docker compose up -d --build backend`를 실행한다.
두 서버가 같은 포트를 공유할 수 없으므로 하나만 켠다. 종료는 터미널에서 Ctrl+C 또는
`docker compose down`으로 한다. 호스트와 컨테이너 모두 `storage/research.db`를 사용한다.
작성자는 환경 변수 `ALPHA_AUTHOR`로 지정하며 기본값은 `local`이다. 값을 바꾸면 이전 작성자의
초안은 목록에서 보이지 않는다. 한 기기에서 사용하는 서비스이므로 외부에 공개하지 않는다.

## 클라이언트 연결

다른 터미널에서 `curl -fsS http://127.0.0.1:8000/health`로 확인한다.
본인의 클라이언트에 해당하는 명령만 한 번 실행한다.

```sh
# Codex
codex mcp add alpha-lab --url http://127.0.0.1:8000/mcp
codex mcp get alpha-lab

# Claude Code
claude mcp add --transport http alpha-lab http://127.0.0.1:8000/mcp
claude mcp list
```

Claude Desktop에서 로컬 stdio 설정을 사용할 때는 서버를 먼저 켠 뒤 아래 항목을 기존
`mcpServers` 설정에 병합한다. 경로는 본인 컴퓨터의 절대 경로로 교체한다.
어댑터는 호스트의 Python 가상환경과 의존성이 필요하다.

```json
{
  "mcpServers": {
    "alpha-lab": {
      "command": "/absolute/path/alpha-lab/.venv/bin/python",
      "args": ["/absolute/path/alpha-lab/translator/desktop.py"]
    }
  }
}
```

새 대화에서 다음 요청으로 확인한다.

> alpha-lab 도구로 허용 필드와 연산자를 조회하고 rank(delta(close, 1) / delay(close, 1)) 문법을 검증해 줘.

초안 작성은 [도구 계약과 예제](docs/plans/05-translator.md)를 참고한다.
승인 및 성과 열람 도구는 없다. AI 클라이언트의 셸·파일 접근은 별도 권한이므로
전략 작성 세션에 개인 DB나 실험 결과를 제공하지 않는다.

## 공동 개발

- `contracts.py`의 `parse_spec`, `BacktestConfig`, `BacktestResult`, `PublicResult`를 공유한다.
- `data.market.load_market`은 정렬된 시세를 반환한다. 저장된 전처리 버전은
  `frame.attrs["data_version"]`에서 읽는다. 메타데이터가 없으면 값은 None이다.
- `validate_eligible`과 `validate_scores`로 시세 행과 대응하는지 검사한다.
- 이전 시점 분류를 적용하려면 기존 전처리 산출물을 다시 생성해야 한다.
  가상 데이터 테스트에는 외부 API 키가 필요 없다.
