# Alpha Lab

각자 로컬에서 전략 초안을 만들고 승인한 뒤 IS·Test를 실행한다. 공용 알파풀에는 검증한 전략과 IS 일별 초과수익률만 Git으로 공유한다.

## 빠른 시작

저장소 루트에서 Docker Compose를 실행한다. 개인 연구를 시작하기 전에 `.env.example`을 참고해 `.env`의 `ALPHA_AUTHOR`에 본인 GitHub 사용자명을 지정한다.

```sh
docker compose up -d --build
docker compose ps
```

[대시보드](http://127.0.0.1:5173)에서 **데이터 준비 → 시뮬레이션 → 초안 선택 → 조건 확인 및 승인 → IS 실행** 순으로 진행한다. 실데이터가 준비되어야 실행할 수 있다. 초안은 MCP로 저장하거나 직접 입력한다. IS를 통과하면 Test를 제출할 수 있다.

`docker compose down`으로 종료한다. 초안·승인·실행 이력은 `storage/research.db`, 시작일별 주문·일별 자산·보유 수량은 `storage/runs/`에 남는다. 백업할 때 서버를 종료하고 storage 디렉터리를 복사한다. 작성자 설정은 로컬 데이터 구분용이며 접근 인증을 대신하지 않는다. API와 화면 모두 루프백에만 바인딩한다.

## 백테스트 메모리와 병렬 처리

대시보드 서버는 검증을 별도 Python 프로세스에서 한 전략씩 실행한다. 순차 IS 검증 중에는 대시보드 탭을 열어 둔다. 여러 전략이 같은 시세를 동시에 복제하지 않도록 병렬 실행은 전략 안의 시작일별 무작위 비교군 계산에 적용한다. 난수 시드와 집계 순서는 시작일 기준으로 고정한다.

- IS 작업 프로세스는 한 번에 시세 한 벌과 한 종목군의 계산 자료를 보관한다. 데이터 버전이나 전처리 파일이 변경되면 캐시를 다시 만든다. 4건 완료 또는 120초 유휴 시 프로세스를 종료한다. Test는 매번 새 프로세스에서 처리한다.
- `ALPHA_WORKERS`는 비교군 계산 스레드 수다. 기본은 2이며 1~4 범위다.
- `ALPHA_WORKER_RSS_MB`는 Linux에서 작업 프로세스를 중지할 상주 메모리 기준이다. 기본은 8192 MiB다. 주기적으로 측정하므로 순간적인 초과까지 막는 강제 한도는 아니다. Docker 전체 메모리에는 API, 파일 캐시, 다른 컨테이너의 여유 공간도 필요하다.
- 작업 프로세스가 종료되면 해당 검증은 오류로 기록하고 다음 요청에서 새 프로세스를 시작한다. 중단된 검증을 자동 재시도하지 않는다.

## 개발 환경

Python 3.13, Node 22 기준이다. 호스트에서 알파풀을 가져오거나 Claude Desktop 어댑터를 사용할 때도 가상환경을 준비한다.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pytest -q
npm --prefix ui ci
npm --prefix ui run build
node ui/smoke.mjs
```

브라우저 검사는 설치된 Chrome과 임시 DB를 사용한다. Compose 대신 직접 실행하려면 아래 두 명령을 별도 터미널에서 실행한다. 두 방식을 같은 DB에 동시에 연결하지 않는다.

```sh
.venv/bin/python -m uvicorn translator.server:create_app --factory --host 127.0.0.1 --port 8000
npm --prefix ui run dev
```

## 실데이터 준비

### 팀 데이터로 실행하기

이미 준비한 데이터가 있으면 KRX·DART 키 없이 실데이터를 사용할 수 있다. 두 키가 설정되어 있어도 유효한 로컬 파일을 먼저 사용하므로 만료 여부를 확인하기 위한 API 호출도 하지 않는다.

1. 실행 중인 백엔드를 중지한다. Docker에서는 `docker compose stop backend`를 실행한다.
2. 기존 `data/raw/krx`, `data/raw/dart`, `data/processed`는 따로 백업한다. 같은 배포본의 세 디렉터리를 프로젝트의 같은 위치에 넣는다. 원본과 전처리 파일을 서로 다른 버전에서 섞거나 프로젝트의 Python 파일을 덮어쓰지 않는다.
3. 자동 수집을 완전히 끄려면 프로젝트 루트의 `.env`에 `ALPHA_DATA_MODE=local`을 설정한다. 기본값은 `auto`다.
4. `docker compose up -d --build`로 시작한다. 대시보드 **데이터 준비**에서 **로컬 데이터 사용 중** 문구와 거래 상태 이력 파일을 확인한다.

| 모드 | 유효한 로컬 데이터가 없을 때 |
|---|---|
| `auto` | 두 키가 설정된 경우에만 기존 수집기를 실행한다. 수집 실패 시 로컬 파일을 다시 확인한다. |
| `local` | 키 설정과 관계없이 자동 수집을 실행하지 않는다. 유효한 로컬 데이터가 있어야 실행할 수 있다. |

직접 실행할 때 `ALPHA_DATA_MODE`나 `ALPHA_AUTHOR` 환경변수가 비어 있으면 프로젝트 `.env`의 값을 읽는다. UTF-8 BOM이 있는 파일도 지원한다. 모드가 잘못되면 자동 수집을 중지하고 설정 오류를 표시한다.

**데이터 준비** 화면에 파일 누락이 표시되면 해당 파일을 같은 배포본에서 복원한다. 버전이 다르면 원본과 전처리 파일이 한 세트인지 확인한다. 파일을 읽지 못하거나 필수 열이 없으면 파일 손상 여부와 읽기 권한을 점검한 뒤 백엔드를 다시 시작한다.

시작 시 전처리 코드와 원본 목록·크기로 계산한 버전을 `meta.json`과 대조하고, 2014~2024년 Parquet의 필수 열과 행 수를 확인한다. 버전이 다르거나 파일이 불완전하면 실데이터 실행을 보류한다. 정상 배포본에는 별도 재전처리가 필요 없다. 상태 이력은 별도로 검증한다. 로컬 전용 설정은 서버의 시장 데이터 자동 수집에 적용되며, GitHub 공용 풀 동기화와 수동 수집 명령은 별개다.

원본·전처리 데이터와 키는 Git에 추가하지 않는다. `data/raw/`, `data/processed/`, `storage/`, `.env`는 Git에서 제외되며 Docker는 시장 데이터를 이미지에 복사하지 않고 실행할 때 마운트한다.

### 직접 수집하기

`auto`에서 로컬 데이터가 없으면 `.env`에 `KRX_API_KEY`와 `DART_API_KEY`를 설정한 뒤 백엔드를 재시작한다. Docker에서는 `docker compose up -d backend`로 반영한다. API 사용이 불가능하면 위의 팀 데이터 설치 절차를 따른다.

단계별로 직접 실행하려면 아래 명령을 사용한다. KRX·DART 이용 권한과 호출 한도를 확인한다. 실제 시세와 키는 커밋하지 않는다. 2014년은 과거 창 준비, 2015~2021년은 IS, 2022~2024년은 Test다. OOS는 실행할 수 없다.

```sh
.venv/bin/python -m data.krx 2014-01-01 2024-12-31 --only price
.venv/bin/python -m data.krx 2014-01-01 2024-12-31 --only info
.venv/bin/python -m data.dart 2015 2024
.venv/bin/python -m data.prep
```

전처리 코드가 바뀌면 그 버전에 맞는 배포본을 사용하거나 필요한 원본을 갖춘 뒤 다시 전처리한다. 이전 판정 기준의 IS 결과로는 실데이터 Test를 제출할 수 없다.

### 사업보고서 글 변화량 만들기

`text_change`, `revenue_growth`, `op_income_change`를 쓰는 전략에만 `data/processed/reports.parquet`가 필요하다. 다른 전략의 데이터 버전과 결과에는 영향을 주지 않는다. 전처리를 마친 뒤 `.env`에 `DART_API_KEY`를 설정하고 실행한다.

```sh
.venv/bin/python -m data.reports collect --limit 30
.venv/bin/python -m data.reports collect
.venv/bin/python -m data.reports build
```

첫 명령은 30개사만 받아 본문이 제대로 추출되는지 점검한다. 원문은 `data/raw/reports/`에 기업별로 저장하며, 호출 한도에 걸리면 다음 날 같은 명령으로 이어받는다. 코스닥 기업을 모두 받기 전에는 `build`가 파일을 만들지 않는다. 팀은 같은 `reports.parquet`를 사용하고 파일이 바뀌면 이 필드를 쓰는 전략의 IS를 다시 실행한다.

### 거래 상태 이력 가져오기

전처리 이외에 시점별 거래 상태를 확인한 `data/processed/status.parquet`가 필요하다. 키는 `date`(거래일 timestamp), `code`(내부 문자열), 값은 `is_managed`, `halted`, `liquidating`(관리종목·거래정지·정리매매 여부, bool)이다. 날짜와 종목별로 한 행을 두고 미확인은 결측으로 유지한다. 원본에 없는 이력을 일괄 정상으로 추정하지 않는다. 불완전한 상태 자료, 가격 누락, 처리할 수 없는 권리 변화가 있으면 정식 통과를 보류한다.

`data.prep`은 이 파일을 생성하지 않는다. 파일이 없으면 관리 여부가 미확인인 코스피 종목이 제외되고 코스피 단독 평가는 보류된다.

1. 팀이 이용 권한을 가진 시점별 거래 상태 원장이나 거래소 지정·해제 공시를 대조해 그날 알 수 있었던 상태만 일별 UTF-8 CSV로 정리한다. 원천 자료는 저장소에서 제공하지 않는다.
2. 첫 행은 `date,code,is_managed,halted,liquidating`이다. 날짜는 YYYY-MM-DD, 코드는 연도별 Parquet의 내부 코드 그대로 쓴다. 앞자리 0과 `_2` 같은 접미사를 보존한다. 상태는 true/false 또는 1/0, 미확인은 빈칸으로 쓴다. 준비 기간을 포함해 2014~2024년을 대상으로 한다.
3. 저장소 루트에서 `python -m data.status data/raw/status.csv`를 실행한다. Windows에서는 `.venv\Scripts\python.exe -m data.status data/raw/status.csv`를 사용할 수 있다. 중복 키, 시세와 불일치하는 키, 잘못된 값이 있으면 이전 파일을 유지한다. 누락 행은 정상으로 간주하지 않는다. 팀은 동일한 파일을 사용하며 파일 변경 후에는 IS를 다시 실행한다.

### 이력이 끊긴 종목의 회수액

`status.parquet`까지 만든 뒤 `.venv/bin/python -m data.recoveries`를 실행하면, 합병·주식교환으로 사라진 보통주를 마지막 종가로 회수하는 `data/processed/recoveries.parquet`가 만들어진다. 팀 배포본에는 이미 들어 있다. 이때 조회한 공시 제목은 `data/raw/status/recovery_titles.json.gz`에 저장되며 전처리 버전에는 영향을 주지 않는다. `recoveries.parquet`에 없는 종목은 상장폐지나 코드 분리 시 실제 전략은 전액 손실로, 무작위 비교군은 가격 유지와 전액 손실 두 가지로 평가한다. 단절 당일 이미 확인된 회수액만 넣는다. 열은 `date`(기존 코드가 사라진 첫 거래일, timestamp), `code`(이전 내부 코드 문자열), `recovery_return`(주당 회수액 / 마지막 종가 − 1, 실수)이다. 예를 들어 마지막 종가의 40%를 회수했다면 −0.6이다. 나중에 알게 된 금액을 소급하지 않는다. 이 파일도 데이터 버전에 포함되므로 팀에서 동일하게 관리한다.

팀의 기준 파일을 검토할 때 `.venv/bin/python -m registry.calendar_export`로 IS 거래일만 출력한다. 누락된 거래일과 휴장일을 확인하고 승인한 JSON 배열을 `registry/is_sessions.json`으로 별도 코드 변경에 포함한다. 이 파일이 있으면 CI가 기간 내 날짜 전체를 대조한다. 없으면 IS 범위·주말·중복·정렬 및 공통 거래일 수까지 검사하며 휴장일과 누락일 전체를 확인할 수 없다.

### 재현 조건

- [연구 설정](registry/policy.json)은 초기 1억 원, 재평가 주기를 4등분한 시작일 4개, 무작위 1,000회, 시드 42, Newey–West 시차 5를 사용한다. 변경 시 기준과 설정 버전을 함께 갱신한다.
- 보유 20종목을 목표로 30위까지 유지하고 교체 자금을 분배한다. 매수 미체결은 취소하고 매도는 다음 날 재시도한다. 비용은 원 단위 반올림 전으로 계산한다. 상·하한가는 기준가와 당시 호가 단위로 계산한 가격으로 판정한다.
- 무작위 비교군은 실제 체결일·진입 및 교체 개수에 맞춰 동일비중 일별 수익률을 계산하고 실제 경로의 비용률을 차감한다. 비교군마다 개별 주문 원장을 재실행하지 않는다. IC는 다음 거래일 수익률을 사용한다. 창 민감도는 첫 기간 인수의 ±1일 변화다.
- Test는 개인별 동일 아이디어당 3회다. 수정안은 부모를 유지하고 이름만 바뀐 동일 정규화 수식도 묶는다. 별도 입력한 유사 아이디어까지 자동 분류하지 않는다. 요청 재전송은 같은 ID를 재사용하며 판정이 나오기 전에 실행 오류나 중단으로 끝난 제출은 기록만 남기고 횟수에서 제외한다. 통과·탈락·보류는 횟수에 남는다.

## 공용 알파풀

1. 호스트에서 `.venv/bin/python -m registry.pool`로 원격 main을 읽는다. 작업 트리는 바뀌지 않는다. 컨테이너는 Git 인증 정보 없이 호스트의 검증된 스냅샷을 읽는다. 컨테이너 사용 시 IS·Test·내보내기 전에 호스트 동기화를 실행한다. 직접 실행은 Git 체크아웃에서 자동으로 갱신한다.
2. 동기화 실패 또는 1시간 경과 시 이전 자료는 조회만 허용한다. IS 평가·Test 제출·내보내기에서는 공용 풀과 현재 작성자의 등록 대기 후보를 함께 비교한다. 대기 후보는 Test 통과에 연결된 IS 일별 초과수익만 사용하고 동일 초안과 이미 공용 풀에 등록된 ID는 대기 목록에서 제외한다. 새로 확인한 공용 풀과 대기 비교 대상이 모두 비었을 때만 상관 비교를 면제한다. 전략별로 날짜별 유효 시작일 수익률을 단순평균하고 공통 IS 252거래일 이상에서 부호 있는 Pearson 최대값이 0.7 미만인지 검사한다.
3. 대시보드에서 실제 통과 후보를 내보낸다. `storage/exports/<main 커밋>/<UUID>/` 아래의 `strategy.json`과 `excess_returns.parquet` 두 파일을 검토 후 등록 브랜치의 `alpha_pool/<UUID>/`에만 복사한다. 개인 DB, 원본, Test 수치가 포함되지 않았는지 확인한다.
4. 전략 등록은 코드 수정과 분리한다. [CI](.github/workflows/alpha-pool.yml)는 기준 브랜치의 검증기로 제출 파일과 기존 풀, 동시 제출 전략을 비교한다. main이 갱신되면 재동기화·재검증 후 다시 내보낸다. 저장소 관리자가 최신 main 필수 검사와 동료 승인 규칙을 설정한다. CI만으로 로컬 백테스트의 진위는 보장할 수 없다.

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
