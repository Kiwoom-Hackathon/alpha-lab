# 08 · 개인 실행 환경과 GitHub Actions

[도구 계약](05-translator.md) · [대시보드](06-ui.md) · [공용 풀](07-alpha-pool.md)

## 1. Docker Compose 구성

세 명이 각자 저장소를 복제한다. 공용 서버, Tailscale, 공유 DB 없이 사용한다. AI 클라이언트는 호스트에서 실행한다. 아래 명령은 구현 후 사용할 절차다.

| 구성 | 호스트 주소 | 책임 |
|---|---|---|
| frontend | http://127.0.0.1:5173 | React 화면과 내부 backend:8000의 /api 프록시 |
| backend | http://127.0.0.1:8000 | FastAPI의 /health, /api 및 Streamable HTTP /mcp |
| 개인 저장소 | ./storage/ | research.db와 저널, runs/, exports/, 검증된 풀 캐시 |

- [ ] 루트의 `compose.yaml`에서 두 포트 모두 127.0.0.1에만 게시한다. backend 상태 확인 후 frontend를 시작한다. MCP 요청의 Host와 Origin을 검증하고 다른 웹사이트의 요청을 차단한다. 승인·실행 API는 UI 세션과 요청 검증을 요구한다.
- [ ] storage 디렉터리를 읽기·쓰기 바인드 마운트하고 data/raw, data/processed는 읽기 전용으로 연결한다. 시장 데이터는 호스트에서 준비한다. 팀원끼리 데이터 버전, 거래일과 파일 내용 체크섬을 비교한다.
- [ ] `.gitignore`에 /storage/를 추가한다. 기존 *.parquet 제외 규칙 뒤에 `!/alpha_pool/*/excess_returns.parquet`만 예외로 둔다. `.dockerignore`에서 개인 데이터, 풀 수익률, .git과 .env를 제외하고 data 모듈의 소스는 유지한다.
- [ ] 로컬 설정에 GitHub 사용자명을 지정한다. 수집 키는 필요한 수집기에만 전달한다. AI 계정과 GitHub 자격 증명을 컨테이너에 복사하지 않는다. 호스트에서 Git으로 main을 가져와 검증할 풀 스냅샷과 커밋을 준비한다. UI 동기화는 준비된 자료를 다시 읽고 최신 원격 커밋 확인이 필요하면 호스트 동기화를 안내한다.

## 2. 개인별 MCP 등록

먼저 루트에서 다음을 실행한다. 초기 설정과 데이터 준비는 README에 명시한다.

```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8000/health
```

### Codex 사용자 1명

[Codex MCP 설정](https://developers.openai.com/codex/mcp/)에 따라 등록한다.

```sh
codex mcp add alpha-lab --url http://127.0.0.1:8000/mcp
codex mcp list
```

### Claude 사용자 2명

[Claude Code](https://code.claude.com/docs/en/mcp)를 사용하면 각자의 프로젝트에서 다음을 실행한다.

```sh
claude mcp add --transport http alpha-lab http://127.0.0.1:8000/mcp
claude mcp list
```

[Claude Desktop의 로컬 연결](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop)을 쓰는 경우 로컬 확장으로 stdio 어댑터를 제공한다. 어댑터는 고정된 루프백 /mcp로만 요청을 전달하며 별도 DB나 모델 호출을 두지 않는다. 원격 웹 커넥터에 localhost를 등록하지 않는다. 실제 사용 앱에서 연결을 검증한다.

### 격리와 인수 확인

- [ ] 전략 작성용 세션은 연구 저장소 밖에서 시작하고 셸·파일·기타 커넥터의 접근을 제한한다. 접근을 분리할 수 없으면 별도 OS 사용자 등 격리 환경을 쓴다. MCP 도구 제한만으로 로컬 파일 열람을 방지할 수 없다.
- [ ] 세 기기에서 도구 6개 조회 → [05 예제](05-translator.md) 검증·저장 → 본인 화면에서만 검토 대기 확인 → 수동 승인 순으로 확인한다. 모델에 실험 결과를 붙여 넣지 않는다.
- [ ] 한 기기를 종료해도 나머지 두 기기의 연구가 계속되는지 확인한다. `docker compose down` 후 재기동해 기존 이력과 Test 슬롯을 확인한다. 재시작 전 DB를 백업하고 동일 개인의 DB를 초기화해 제출 한도를 갱신하지 않는다.

## 3. 공용 풀 등록 자동 검사

1. 호스트에서 최신 main 기준으로 등록 브랜치를 만들고 [07](07-alpha-pool.md)의 두 파일만 추가한다. `git diff --cached --stat`으로 범위를 확인한다.
2. `.github/workflows/alpha-pool.yml`은 PR에서 읽기 전용 권한으로 실행한다. 기준 브랜치의 검사 코드를 사용하고 제출 파일은 데이터로만 읽는다. 전략 등록과 검사 코드 변경은 별도 PR로 분리한다.
3. 기존 파일 삭제·수정, 예기치 않은 경로, 작성자 불일치, 형식·버전 오류, 중복, 비공개 정보와 상관 한도 위반을 차단한다. 신규 후보끼리도 비교한다. 실패와 보류는 모두 병합을 막는다.
4. main에 최신 상태 필수 검사와 동료 1인 승인을 설정한다. 다른 전략이 먼저 병합되면 브랜치를 갱신하고 재검사한다. 저장소 설정에서 강제할 수 없으면 담당자 한 명이 순차적으로 최신 커밋을 확인하고 검사 후 병합한다.

**완료 조건** — 가상 PR로 정상 등록, 동시 제출, 손상 파일, 공통 IS 거래일 251일·252일 경계와 오래된 비교 기준을 재현한다. 이 검사는 시세 원본, 개인 SQLite, AI 계정이나 API 키 없이 실행한다.
