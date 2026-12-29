import { Check, LoaderCircle, KeyRound, AlertCircle } from "lucide-react";

const steps = [
  ["price", "KRX 일별 시세", "2014–2024"],
  ["info", "KRX 종목 정보", "2014–2024"],
  ["accounts", "DART 재무제표", "2015–2024"],
  ["prepare", "공시 반영 및 전처리", "연도별 저장"],
];

export type ImportState = {
  status: "idle" | "running" | "error" | "done";
  stage: string | null;
  message?: string;
  hasStatus: boolean;
  configured: boolean;
  mode?: string;
  source?: "local" | "api" | null;
};

export function DataSetup({
  job,
  ready,
}: {
  job: ImportState;
  ready: boolean;
}) {
  const localOnly = job.mode === "local";
  const auto = job.mode === "auto";
  const running = job.status === "running";
  const current = steps.findIndex(([key]) => key === job.stage);
  return (
    <div className="setup">
      <article>
        <h2>실데이터 준비</h2>
        <p>
          {localOnly
            ? "로컬 전용 모드입니다. KRX·DART API를 호출하지 않습니다."
            : auto
              ? "로컬 데이터를 먼저 확인하고, 유효한 데이터가 없을 때만 설정된 키로 수집합니다."
              : job.mode === undefined
                ? "설정을 확인하고 있습니다."
                : "데이터 모드 설정 오류로 자동 수집을 중지했습니다."}
        </p>
        <div className="config">
          <KeyRound size={17} />
          API 키 <span className="grow" />
          <span className={job.configured ? "tag PASS" : "tag"}>
            {!auto || job.source === "local"
              ? "사용 안 함"
              : job.configured
                ? "설정됨"
                : "미설정"}
          </span>
        </div>
        {!ready && !running && (
          <p>
            팀 데이터의 data/raw와 data/processed를 한 세트로 설치하고 서버를
            재시작하세요. 전처리 버전과 연도별 파일을 확인합니다.
          </p>
        )}
        {auto && !job.configured && !ready && (
          <>
            <p>
              직접 수집하려면 프로젝트 루트의 <code>.env</code>에 두 키를
              입력하세요.
            </p>
            <pre>{"KRX_API_KEY=\nDART_API_KEY="}</pre>
            <p>
              Docker 사용 시 아래 명령으로 설정을 반영한 후 페이지를
              새로고침하세요.
            </p>
            <pre>docker compose up -d backend</pre>
          </>
        )}
        {ready ? (
          <p className="hint">
            <Check size={16} />
            {job.source === "local"
              ? "로컬 데이터 사용 중 · data/processed"
              : "수집 및 전처리를 완료했습니다."}
          </p>
        ) : job.status === "error" ? (
          <p>
            오류 원인을 확인한 뒤 서버를 재시작하세요. 저장된 원본부터 이어서
            처리합니다.
          </p>
        ) : running ? (
          <p>
            첫 수집에는 시간이 걸릴 수 있습니다. 가상 시세는 계속 이용할 수
            있습니다.
          </p>
        ) : null}
      </article>
      <article>
        <div className="row">
          <h2>{job.source === "local" ? "저장된 데이터" : "진행 상황"}</h2>
          <span className="grow" />
          <span
            role="status"
            className={
              "tag " +
              (running
                ? ""
                : ready
                  ? "PASS"
                  : job.status === "error"
                    ? "ERROR"
                    : "")
            }
          >
            {running
              ? current < 0
                ? "시작 대기"
                : "진행 중"
              : ready
                ? "전처리 완료"
                : job.status === "error"
                  ? "실패"
                  : "시작 전"}
          </span>
        </div>
        <ol>
          {steps.map(([key, title, range], i) => {
            const done = ready || i < current;
            const active = current === i && !done;
            return (
              <li className="line" key={key}>
                <span
                  className={
                    "stage " + (done ? "PASS" : active ? "current" : "")
                  }
                >
                  {done ? (
                    <Check size={16} />
                  ) : active ? (
                    running ? (
                      <LoaderCircle size={16} className="animate-spin" />
                    ) : (
                      <AlertCircle size={16} />
                    )
                  ) : (
                    i + 1
                  )}
                </span>
                <b className="grow">{title}</b>
                <small>{range}</small>
              </li>
            );
          })}
        </ol>
        {job.message && (
          <p role="alert" className="warn">
            {job.message}
          </p>
        )}
        {running && <p>화면을 이동해도 서버에서 작업이 계속됩니다.</p>}
        <p className={job.hasStatus ? "" : "warn"}>
          {job.hasStatus
            ? "거래 상태 이력 파일이 있습니다."
            : "정식 검증에는 거래정지·관리종목 등을 확인한 거래 상태 이력(status.parquet)이 별도로 필요합니다."}
        </p>
      </article>
    </div>
  );
}
