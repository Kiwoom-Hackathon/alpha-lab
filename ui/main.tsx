import { createRoot } from "react-dom/client";
import { useState, useEffect, lazy, Suspense } from "react";
import {
  Orbit,
  Search,
  FileText,
  ChartNoAxesCombined,
  ClipboardCheck,
  ArrowRight,
  BookOpen,
  Check,
  ChevronRight,
  Database,
  FlaskConical,
  History,
  Layers3,
  LockKeyhole,
  Plus,
  RefreshCw,
  Terminal,
  X,
} from "lucide-react";
import {
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
} from "@tanstack/react-table";
import "pretendard/dist/web/static/pretendard-subset.css";
import "@fontsource/jetbrains-mono/400.css";
import "./style.css";
import { DataSetup, type ImportState } from "./DataSetup";
import type { Row, Pair } from "./Chart";
const Chart = lazy(() => import("./Chart"));
const Editor = lazy(() => import("./Editor"));
type Spec = {
  intent: string;
  expression: string;
  explanation: string;
  universe: string;
  universe_reason: string;
  horizon_type: string;
  rebalance_days: number;
  rebalance_reason: string;
  neutralize: string;
  assumptions: string[];
  unsupported: string[];
};
type Draft = {
  id: string;
  spec: Spec;
  status: string;
  version: number;
  created_at: string;
};
type CheckResult = { value: number | null; status: string; rule: string };
type Run = {
  id: string;
  period: string;
  status: string;
  draft: string;
  created: string;
  author: string;
  source: string;
  demo: boolean | number;
  used: number;
  current: boolean;
  candidate: string;
  spec: Spec;
  passed_at: string;
  result: {
    message?: string;
    metrics?: Record<string, any>;
    annual?: Record<string, number>;
    checks?: Record<string, CheckResult>;
    pool_commit: string;
    criteria_version: string;
  };
};
type Shared = {
  strategy_id: string;
  author: string;
  expression: string;
  explanation: string;
  universe: string;
  neutralize: string;
  rebalance_days: number;
  horizon_type: string;
  is_metrics: { net_excess: number; mdd: number };
};
type Pool = {
  items: Shared[];
  commit: string | null;
  updated?: string;
  error?: string;
};
const types: Record<string, number[]> = {
  short_reaction: [5, 10],
  trend: [20, 40],
  fundamental_risk: [40, 60],
};
const labels: Record<string, string> = {
  short_reaction: "단기 반전·반응",
  trend: "추세",
  fundamental_risk: "재무·위험",
  net_excess: "초과수익",
  stress_excess: "슬리피지 스트레스",
  mdd_gap: "낙폭 차이",
  positive_years: "초과수익 연도",
  random_percentile: "무작위 백분위",
  nw_t_before_cost: "비용 전 t값",
  peer_corr: "최대 상관",
  pending: "검토 대기",
  approved: "승인 완료",
  unsupported: "미지원",
  INCOMPLETE: "평가 보류",
  RUNNING: "계산 중",
  INTERRUPTED: "중단",
  ERROR: "오류",
};
const blank: Spec = {
  intent: "",
  explanation: "",
  expression: "",
  horizon_type: "trend",
  rebalance_days: 20,
  universe: "all",
  neutralize: "none",
  assumptions: [],
  unsupported: [],
  universe_reason: "전체 시장",
  rebalance_reason: "20거래일마다 재평가",
};
const example = {
  ...blank,
  intent: "영업이익 상위 기업",
  expression: "rank(op_income)",
  explanation: "영업이익이 높은 종목부터 20개를 선택합니다.",
  horizon_type: "fundamental_risk",
  rebalance_days: 40,
  rebalance_reason: "40거래일마다 재평가",
};
let token = "";
async function api(path: string, body?: unknown) {
  const response = await fetch("/api/" + path, {
    method: body ? "POST" : "GET",
    headers: { "X-Alpha-Session": token, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw Error(
      typeof error.detail === "string"
        ? error.detail
        : "서버 연결 또는 입력값을 확인하세요.",
    );
  }
  return response.json();
}
const pct = (x?: number) => (x == null ? "—" : (100 * x).toFixed(2) + "%");
const badge = (s: string) => (
  <span className={"tag " + s}>{labels[s] || s}</span>
);
function Table<T>({ data, columns }: { data: T[]; columns: ColumnDef<T>[] }) {
  const table = useReactTable({
    data,
    columns,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });
  return (
    <div className="overflow-auto">
      <table>
        <thead>
          {table.getHeaderGroups().map((g) => (
            <tr key={g.id}>
              {g.headers.map((h) => (
                <th key={h.id} onClick={h.column.getToggleSortingHandler()}>
                  {String(h.column.columnDef.header)}{" "}
                  {h.column.getIsSorted() === "asc"
                    ? "↑"
                    : h.column.getIsSorted()
                      ? "↓"
                      : ""}
                </th>
              ))}
            </tr>
          ))}
        </thead>
        <tbody>
          {table.getRowModel().rows.map((r) => (
            <tr key={r.id}>
              {r.getVisibleCells().map((c) => (
                <td key={c.id}>
                  {flexRender(c.column.columnDef.cell, c.getContext())}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {!data.length && <p className="empty">표시할 기록이 없습니다.</p>}
    </div>
  );
}
function Details({ run, other }: { run: Run; other?: Run }) {
  const [points, set] = useState<Row[]>([]),
    [second, setSecond] = useState<Row[]>(),
    [error, fail] = useState("");
  useEffect(() => {
    if (!run.result.metrics) return;
    let alive = true;
    Promise.all([
      api("chart/" + run.id),
      other ? api("chart/" + other.id) : undefined,
    ])
      .then(([a, b]) => {
        if (alive) {
          set(a);
          setSecond(b);
        }
      })
      .catch((e) => fail(e.message));
    return () => {
      alive = false;
    };
  }, [run.id, run.status, other?.id]);
  const { metrics: m, checks, annual, message } = run.result;
  if (!m) return <p>{message || labels[run.status]}</p>;
  return (
    <>
      <section className="row">
        <h2>IS 결과</h2>
        {badge(run.status)}
        <span className="grow" />
        <small>
          {points.length ? points[0].date + " – " + points.at(-1)?.date : "IS"}
        </small>
      </section>
      {m.random_affected > 0 && !m.random_missing && (
        <p className={checks?.random_percentile?.status === "INCOMPLETE" ? "warn" : ""}>
          무작위 비교군 {m.random_total}회 중 {m.random_affected}회 손익 차이 · 가격 유지 {pct(m.random_lower)} · 전액 손실 {pct(m.random_upper)}
        </p>
      )}
      {m.warnings?.map((s: string) => (
        <p key={s} className="warn">
          통과 차단 · {s}
        </p>
      ))}
      {m.notices?.map((s: string) => <p key={s}>기록 · {s}</p>)}
      {Object.entries(checks || {})
        .filter(([, c]) => c.status !== "PASS")
        .map(([k, c]) => (
          <p key={k} className="warn">
            {labels[k]} · {labels[c.status] || "탈락"} · 기준 {c.rule}
          </p>
        ))}
      <div className="metrics">
        {[
          ["누적 수익", pct(m.net_return)],
          ["초과수익", pct(m.net_excess)],
          ["최대 낙폭", pct(m.mdd)],
          ["최대 상관", m.peer_corr?.toFixed(3) ?? "—"],
        ].map(([k, v]) => (
          <div key={k}>
            <small>{k}</small>
            <strong>{v}</strong>
          </div>
        ))}
      </div>
      <h3>누적 수익률</h3>
      {error}
      {other && (
        <p>
          {run.spec.intent} / {other.spec.intent} ·{" "}
          {run.spec.universe === other.spec.universe ? "동일" : "다른"} 유니버스
          ·{" "}
          {points[0]?.date === second?.[0]?.date &&
          points.at(-1)?.date === second?.at(-1)?.date
            ? "동일"
            : "다른"}{" "}
          기간
        </p>
      )}
      <Chart rows={points} compare={second} />
      <details>
        <summary>검증 기준과 연도별 성과</summary>
        {Object.entries(checks || {}).map(([k, c]) => (
          <div className="line" key={k}>
            <span>{labels[k]}</span>
            <code>
              {c.value?.toFixed(4) ?? "—"} {c.rule}
            </code>
            {badge(c.status)}
          </div>
        ))}
        <p>
          가장 유사한 전략 · {m.closest || "없음"}　기준 v
          {run.result.criteria_version}　풀{" "}
          {run.result.pool_commit?.slice(0, 8) || "미확인"}
        </p>
        <h3>낙폭</h3>
        <Chart rows={points} draw />
        {Object.entries(annual || {}).map(([y, v]) => (
          <div className="line" key={y}>
            {y}년 초과수익 <code>{pct(v)}</code>
          </div>
        ))}
        <p>
          연환산 {pct(m.annualized)} · 회전율 {pct(m.turnover)} · 9일 중앙값{" "}
          {pct(m.nine_day_median)} · 9일 양수 비율 {pct(m.nine_day_positive)} ·
          9일 하위 5% {pct(m.nine_day_p05)}
        </p>
        <h3>참고 지표</h3>
        <p>
          IR {m.ir?.toFixed(3) ?? "—"} · IC {m.ic?.toFixed(3) ?? "—"} · ICIR{" "}
          {m.icir?.toFixed(3) ?? "—"} · Rank IC {m.rank_ic?.toFixed(3) ?? "—"}
        </p>
        <p>수익 거래 중 상위 5개 기여율 {pct(m.top5_gain_share)}</p>
        {Object.entries(m.sensitivity || {}).length > 0 && (
          <h3>첫 번째 창 길이 변경 시 초과수익</h3>
        )}
        {Object.entries(m.sensitivity || {}).map(([expression, value]) => (
          <div className="line" key={expression}>
            <code>{expression}</code>
            {pct(value as number)}
          </div>
        ))}
      </details>
    </>
  );
}
function App() {
  const [job, setJob] = useState<ImportState>({
    status: "idle",
    stage: null,
    hasStatus: false,
    configured: false,
  });
  const [tab, go] = useState(0),
    [drafts, setDrafts] = useState<Draft[]>([]),
    [runs, setRuns] = useState<Run[]>([]),
    [ready, setReady] = useState(false),
    [author, setAuthor] = useState("");
  const [demo, simulate] = useState(true),
    [selected, select] = useState(""),
    [edit, editSpec] = useState<Spec | null>(null),
    [busy, working] = useState(false),
    [error, fail] = useState(""),
    [notice, notify] = useState("");
  const [filter, search] = useState(""),
    [status, filterStatus] = useState(""),
    [since, setSince] = useState(""),
    [compare, choose] = useState<Run[]>([]),
    [detail, show] = useState<Run>(),
    [pool, setPool] = useState<Pool>({ items: [], commit: null }),
    [pairs, setPairs] = useState<Pair>(),
    [pending, toggle] = useState(false),
    [picked, pick] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const visibleDrafts = drafts.filter(({ spec }) =>
    [spec.intent, spec.expression].some((value) =>
      value.toLowerCase().includes(query.trim().toLowerCase()),
    ),
  );
  const draft = drafts.find((d) => d.id === selected);
  const history = runs.filter((r) => r.draft === selected && !!r.demo === demo);
  const last = history.find((r) => r.period === "IS"),
    test = history.find((r) => r.source === last?.id && r.period === "Test");
  // 가상 시세는 서버가 버전을 다시 검사하지 않는다.
  const outdated = last?.status === "PASS" && !demo && !last.current;
  const active = runs.some((r) => r.status === "RUNNING");
  async function refresh() {
    const v = await api("state");
    setDrafts(v.drafts);
    setRuns(v.runs);
    setReady(v.ready);
    if (v.ingestion) setJob(v.ingestion);
    setAuthor(v.author);
  }
  async function action(fn: () => Promise<void>) {
    working(true);
    fail("");
    notify("");
    try {
      await fn();
    } catch (e) {
      fail((e as Error).message);
    } finally {
      working(false);
    }
  }
  async function sync(remote = false) {
    setPool(remote ? await api("pool/sync", {}) : await api("pool"));
    setPairs(undefined);
    pick([]);
  }
  useEffect(() => {
    action(async () => {
      token = (await api("session")).token;
      await refresh();
    });
  }, []);
  useEffect(() => {
    if (active || job.status === "running") {
      const t = setInterval(
        () => refresh().catch((e) => fail(e.message)),
        2000,
      );
      return () => clearInterval(t);
    }
  }, [active, job.status]);
  function open(d: string) {
    select(d);
    editSpec(null);
    go(0);
    show(undefined);
    fail("");
  }
  function save() {
    if (edit)
      action(async () => {
        const d = await api("drafts", {
          request_id: crypto.randomUUID(),
          spec: edit,
          parent_id: selected || null,
        });
        await refresh();
        open(d.draft_id);
      });
  }
  function submit(period: string) {
    action(async () => {
      const key = ["run", selected, period, demo].join(":");
      const request = sessionStorage.getItem(key) || crypto.randomUUID();
      sessionStorage.setItem(key, request);
      await api("run", { request, draft: selected, period, demo });
      sessionStorage.removeItem(key);
      await refresh();
    });
  }
  const pages = ["시뮬레이션", "실험 기록", "알파풀", "데이터 준비"],
    icons = [FlaskConical, History, Layers3, Database];
  const form = edit && (
    <>
      <div className="row">
        <h2>{selected ? "전략 수정" : "수식 직접 입력"}</h2>
        <span className="grow" />
        <button onClick={() => editSpec(null)}>
          <X size={16} />
          취소
        </button>
      </div>
      <label>
        전략 이름과 의도
        <input
          value={edit.intent}
          onChange={(e) => editSpec({ ...edit, intent: e.target.value })}
        />
      </label>
      <label>수식</label>
      <Editor
        value={edit.expression}
        change={(s) => editSpec((prev) => prev && { ...prev, expression: s })}
      />
      <label>
        수식 설명
        <input
          value={edit.explanation}
          onChange={(e) => editSpec({ ...edit, explanation: e.target.value })}
        />
      </label>
      <div className="grid2">
        {Object.entries({
          universe: ["all", "kospi", "kosdaq", "large", "mid_small"],
          neutralize: ["none", "size"],
          horizon_type: Object.keys(types),
          rebalance_days: types[edit.horizon_type],
        }).map(([k, opts], i) => (
          <label key={k}>
            {["유니버스", "중립화", "전략 유형", "재평가 주기"][i]}
            <select
              value={String(edit[k as keyof Spec])}
              onChange={(e) => {
                const v = e.target.value;
                const change = {
                  ...edit,
                  [k]: k === "rebalance_days" ? +v : v,
                };
                if (k === "horizon_type") change.rebalance_days = types[v][0];
                if (k === "universe") change.universe_reason = v + " 대상 선택";
                if (k === "rebalance_days" || k === "horizon_type")
                  change.rebalance_reason =
                    change.rebalance_days + "거래일마다 재평가";
                editSpec(change);
              }}
            >
              {opts.map((x) => (
                <option key={x} value={x}>
                  {labels[x] || x}
                </option>
              ))}
            </select>
          </label>
        ))}
      </div>
      {(["assumptions", "unsupported"] as const).map((k) => (
        <label key={k}>
          {k === "unsupported" ? "미지원 항목" : "가정"}
          <input
            value={edit[k].join(",")}
            onChange={(e) =>
              editSpec({
                ...edit,
                [k]: e.target.value ? e.target.value.split(",") : [],
              })
            }
          />
        </label>
      ))}
      <button disabled={busy} className="primary" onClick={save}>
        검증 후 초안 저장 <ArrowRight size={16} />
      </button>
    </>
  );
  const nav = (i: number) => {
    go(i);
    fail("");
    notify("");
    if (i === 2) action(sync);
    if (i === 3 || i === 0) action(refresh);
  };
  const poolRuns = runs.filter(
    (r) =>
      r.candidate && !pool.items.some((x) => x.strategy_id === r.candidate),
  );
  const matrix: Pair = pairs
    ? Object.fromEntries(
        picked
          .filter((id) => pairs[id])
          .map((id) => [
            id,
            Object.fromEntries(
              picked
                .filter((other) => pairs[id][other])
                .map((other) => [other, pairs[id][other]]),
            ),
          ]),
      )
    : {};
  return (
    <div className="layout">
      <aside>
        <div className="brand">
          <div className="mark">
            <Orbit size={28} />
          </div>
          Alpha Lab
        </div>
        <small className="eyebrow">WORKSPACE</small>
        <nav>
          {pages.map((p, i) => {
            const Icon = icons[i];
            return (
              <button
                key={p}
                aria-current={tab === i ? "page" : undefined}
                className={tab === i ? "sel" : ""}
                onClick={() => nav(i)}
              >
                <Icon size={18} />
                {p}
              </button>
            );
          })}
        </nav>
        <div className="foot">
          <span className={author ? "dot" : ""} />
          {author || "연결 중"} <small> · 개인 SQLite</small>
        </div>
      </aside>
      <main>
        <header>
          <div>
            <h1>{pages[tab]}</h1>
            <p>
              {
                [
                  "전략 초안을 검토하고 과거 데이터로 검증합니다.",
                  "개인별 실행 이력과 IS 결과를 비교합니다.",
                  "두 구간을 통과한 전략과 팀 공용 전략을 관리합니다.",
                  "서버의 자동 수집 및 전처리 상태를 확인합니다.",
                ][tab]
              }
            </p>
          </div>
          {tab === 0 ? (
            <div className="switch">
              {["가상 시세", "실데이터"].map((x, i) => (
                <button
                  key={x}
                  onClick={() => simulate(!i)}
                  aria-pressed={demo === !i}
                  className={demo === !i ? "on" : ""}
                >
                  {x}
                </button>
              ))}
            </div>
          ) : (
            <button
              onClick={() => action(tab === 2 ? () => sync(true) : refresh)}
            >
              <RefreshCw size={15} />
              {tab === 2 ? "동기화" : "새로고침"}
            </button>
          )}
        </header>
        {error && (
          <p role="alert" className="warn">
            {error}
          </p>
        )}
        {notice && <p>{notice}</p>}
        {tab === 3 && <DataSetup job={job} ready={ready} />}
        {tab === 0 && (
          <>
            {!demo && ready && !job.hasStatus && (
              <p className="warn">status.parquet이 없어 관리종목 여부가 미확인인 코스피 종목은 제외됩니다. 정식 통과에는 거래 상태 이력이 필요합니다.</p>
            )}
            {!demo && !ready && (
              <p className="warn">
                {job.status === "running"
                  ? "데이터를 준비하고 있습니다."
                  : "실데이터 준비가 필요합니다."}{" "}
                <button className="link" onClick={() => nav(3)}>
                  준비 상태 보기 <ArrowRight size={14} />
                </button>
              </p>
            )}
            <section className="steps" aria-label="전략 검증 현황">
              <div>
                <span>
                  <FileText />
                  전략 초안
                </span>
                <b>{draft ? badge(draft.status) : drafts.length + "개"}</b>
              </div>
              <div>
                <span>
                  <ChartNoAxesCombined />
                  IS 검증
                </span>
                <b>
                  {last ? badge(last.status) : draft ? "미실행" : "선택 전"}
                </b>
              </div>
              <div>
                <span>
                  <ClipboardCheck />
                  Test 제출
                </span>
                <b>
                  {draft ? (
                    <>
                      {last?.used || 0} / 3 {test && badge(test.status)}
                    </>
                  ) : (
                    "선택 전"
                  )}
                </b>
              </div>
              <div>
                <span>
                  <LockKeyhole />
                  OOS 검증
                </span>
                <b>잠금</b>
              </div>
            </section>
            <article>
              {form ||
                (!draft ? (
                  <>
                    <div className="row">
                      <h2>전략 초안</h2>
                      <span className="grow" />
                      <button
                        onClick={() => action(refresh)}
                        title="초안 새로고침"
                      >
                        <RefreshCw size={16} /> 새로고침
                      </button>
                      <button
                        className="primary"
                        onClick={() => editSpec(blank)}
                      >
                        <Plus size={17} />
                        직접 입력
                      </button>
                    </div>
                    {drafts.length > 0 && (
                      <div className="finder">
                        <Search size={17} />
                        <input
                          type="search"
                          aria-label="초안 검색"
                          placeholder="전략 이름 또는 수식 검색"
                          value={query}
                          onChange={(e) => setQuery(e.target.value)}
                        />
                      </div>
                    )}
                    {!!drafts.length && !visibleDrafts.length && (
                      <p className="empty">검색 결과가 없습니다.</p>
                    )}
                    {visibleDrafts.map((d) => (
                      <button
                        className="draft"
                        key={d.id}
                        onClick={() => open(d.id)}
                      >
                        <div>
                          <b>{d.spec.intent}</b>
                          <small>
                            {labels[d.spec.horizon_type]} ·{" "}
                            {d.spec.rebalance_days}거래일
                          </small>
                          <code>{d.spec.expression}</code>
                        </div>
                        {badge(d.status)}
                        <ChevronRight size={16} />
                      </button>
                    ))}
                    {!drafts.length && (
                      <div className="empty">
                        <Terminal size={30} />
                        <h3>저장된 초안이 없습니다</h3>
                        <p>
                          Codex 또는 Claude에서 Alpha Lab에 전략 초안을 저장한
                          뒤 새로고침하세요.
                        </p>
                      </div>
                    )}
                    {demo && (
                      <div className="sample">
                        <BookOpen size={21} />
                        <div>
                          <b>예제 전략으로 시작하기</b>
                          <p>영업이익 상위 20종목 · 40거래일마다 재평가</p>
                        </div>
                        <button onClick={() => editSpec(example)}>
                          예제 열기 <ArrowRight size={15} />
                        </button>
                      </div>
                    )}
                  </>
                ) : (
                  <>
                    <div className="row">
                      <button onClick={() => open("")}>목록</button>
                      <h2>{draft.spec.intent}</h2>
                      {badge(draft.status)}
                      <span className="grow" />
                      <button onClick={() => editSpec(draft.spec)}>수정</button>
                    </div>
                    <pre>{draft.spec.expression}</pre>
                    <p>{draft.spec.explanation}</p>
                    <div className="chips">
                      {[
                        draft.spec.universe.toUpperCase(),
                        draft.spec.neutralize === "size"
                          ? "시총 중립"
                          : "중립화 없음",
                        draft.spec.rebalance_days + " 거래일",
                        "20종목 고정",
                      ].map((x) => (
                        <span key={x}>{x}</span>
                      ))}
                    </div>
                    <p>
                      {draft.spec.universe_reason} ·{" "}
                      {draft.spec.rebalance_reason} ·{" "}
                      {labels[draft.spec.horizon_type]}
                    </p>
                    {draft.spec.assumptions.map((s) => (
                      <p key={s}>가정 · {s}</p>
                    ))}
                    {draft.spec.unsupported.map((s) => (
                      <p key={s} className="warn">
                        미지원 · {s}
                      </p>
                    ))}
                    <div className="row end">
                      {draft.status !== "approved" ? (
                        <button
                          disabled={draft.status !== "pending" || busy}
                          className="primary"
                          onClick={() =>
                            action(async () => {
                              await api("approve", {
                                draft: selected,
                                version: draft.version,
                              });
                              await refresh();
                            })
                          }
                        >
                          <Check size={17} />
                          조건 확인 및 승인
                        </button>
                      ) : (
                        <>
                          <button
                            className={
                              last?.status === "PASS" && !outdated
                                ? ""
                                : "primary"
                            }
                            disabled={busy || active || (!demo && !ready)}
                            onClick={() => submit("IS")}
                          >
                            {active
                              ? "실행 중…"
                              : last
                                ? "IS 다시 실행"
                                : "IS 실행"}
                            <ArrowRight size={16} />
                          </button>
                          {outdated && (
                            <span className="warn">
                              평가 기준 또는 엔진 변경으로 IS 재실행 필요
                            </span>
                          )}
                          {last?.status === "PASS" && !outdated && (
                            <button
                              className="primary"
                              disabled={
                                busy ||
                                active ||
                                last.used >= 3 ||
                                test?.status === "PASS"
                              }
                              onClick={() => submit("Test")}
                            >
                              Test 제출 {last.used}/3
                            </button>
                          )}
                        </>
                      )}
                    </div>
                    {test && <p>Test {badge(test.status)}</p>}
                  </>
                ))}
            </article>
            {last && !edit && (
              <article>
                <Details run={last} />
              </article>
            )}
            <p className="hint">
              <Database size={14} />
              {demo
                ? "가상 데이터 전용 · 실험 횟수 별도 집계 · 공용 등록 불가"
                : "실데이터 · 개인별 동일 아이디어 Test 최대 3회"}
            </p>
          </>
        )}
        {tab === 1 && (
          <article>
            <div className="row">
              <input
                placeholder="전략명, 작성자 검색"
                value={filter}
                onChange={(e) => search(e.target.value)}
              />
              <input
                type="date"
                value={since}
                onChange={(e) => setSince(e.target.value)}
              />
              <select
                value={status}
                onChange={(e) => filterStatus(e.target.value)}
              >
                <option value="">모든 상태</option>
                {[
                  "PASS",
                  "FAIL",
                  "INCOMPLETE",
                  "ERROR",
                  "RUNNING",
                  "INTERRUPTED",
                ].map((v) => (
                  <option key={v} value={v}>
                    {labels[v] || v}
                  </option>
                ))}
              </select>
            </div>
            <Table<Run>
              data={runs.filter(
                (r) =>
                  (r.spec.intent + r.author).includes(filter) &&
                  (!status || r.status === status) &&
                  r.created >= since,
              )}
              columns={[
                {
                  header: "비교",
                  cell: ({ row: { original: r } }) =>
                    r.period === "IS" && r.result.metrics ? (
                      <input
                        type="checkbox"
                        aria-label="IS 비교"
                        checked={compare.some((x) => x.id === r.id)}
                        onChange={(e) =>
                          choose(
                            e.target.checked
                              ? [...compare.slice(-1), r]
                              : compare.filter((x) => x.id !== r.id),
                          )
                        }
                      />
                    ) : null,
                },
                { header: "실행 시각 (UTC)", accessorKey: "created" },
                { header: "작성자", accessorKey: "author" },
                {
                  header: "전략",
                  cell: ({ row: { original: r } }) => (
                    <button className="link" onClick={() => show(r)}>
                      {r.demo ? "[가상] " : ""}
                      {r.spec.intent}
                    </button>
                  ),
                },
                { header: "구간", accessorKey: "period" },
                {
                  header: "상태",
                  accessorKey: "status",
                  cell: (c) => badge(String(c.getValue())),
                },
                {
                  header: "IS 초과수익",
                  accessorFn: (r) => r.result.metrics?.net_excess,
                  cell: (c) => pct(c.getValue() as number),
                },
              ]}
            />
            {compare.length === 2 && (
              <Details run={compare[0]} other={compare[1]} />
            )}
          </article>
        )}
        {detail && tab === 1 && (
          <div className="overlay" onClick={() => show(undefined)}>
            <article onClick={(e) => e.stopPropagation()}>
              <div className="row">
                <h2>{detail.spec.intent}</h2>
                {badge(detail.status)}
                <span className="grow" />
                <button aria-label="닫기" onClick={() => show(undefined)}>
                  <X size={18} />
                </button>
              </div>
              <pre>{detail.spec.expression}</pre>
              <p>
                {detail.spec.universe} · {detail.spec.neutralize} ·{" "}
                {detail.spec.rebalance_days}일
              </p>
              <button
                onClick={() => {
                  open(detail.draft);
                  simulate(!!detail.demo);
                  editSpec(detail.spec);
                }}
              >
                수정안 불러오기
              </button>
              {detail.period === "IS" && <Details run={detail} />}
            </article>
          </div>
        )}
        {tab === 2 && (
          <article>
            <div className="row">
              <button
                className={pending ? "" : "on"}
                onClick={() => toggle(false)}
              >
                공용 알파풀 {pool.items.length}
              </button>
              <button
                className={pending ? "on" : ""}
                onClick={() => toggle(true)}
              >
                내 등록 대기 {poolRuns.length}
              </button>
            </div>
            {pending ? (
              <>
                <p>IS·Test 통과 후보 · OOS 검증 전</p>
                {poolRuns.length === 0 && (
                  <p className="empty">내보낼 실데이터 후보가 없습니다.</p>
                )}
                {poolRuns.map((r) => (
                  <details key={r.id}>
                    <summary>
                      {r.spec.intent} · {r.passed_at}
                    </summary>
                    <pre>{r.spec.expression}</pre>
                    <p>{r.spec.explanation}</p>
                    <p>
                      {r.spec.universe} · {r.spec.neutralize} ·{" "}
                      {r.spec.rebalance_days}일 · {r.used}회
                    </p>
                    <p>
                      전략 ID {r.candidate} · IS 초과수익{" "}
                      {pct(
                        runs.find((i) => i.id === r.source)?.result.metrics
                          ?.net_excess,
                      )}{" "}
                      · 기준 v
                      {
                        runs.find((i) => i.id === r.source)?.result
                          .criteria_version
                      }
                    </p>
                    <button
                      onClick={() =>
                        action(async () => {
                          const v = await api("export/" + r.candidate, {});
                          notify("저장 완료 · " + v.path);
                        })
                      }
                    >
                      내보내기
                    </button>
                  </details>
                ))}
              </>
            ) : (
              <>
                <p>
                  {pool.error ||
                    (pool.commit && pool.updated
                      ? "main · " +
                        pool.commit.slice(0, 8) +
                        " · " +
                        new Date(pool.updated).toLocaleString("ko-KR")
                      : "공용 풀 확인 중…")}
                </p>
                {pool.items.length === 0 ? (
                  <p className="empty">등록된 공용 전략이 없습니다.</p>
                ) : (
                  pool.items.map((x) => (
                    <details key={x.strategy_id}>
                      <summary>
                        <input
                          type="checkbox"
                          aria-label="상관 비교에 추가"
                          checked={picked.includes(x.strategy_id)}
                          onChange={(e) =>
                            pick(
                              e.target.checked
                                ? [...picked, x.strategy_id]
                                : picked.filter((id) => id !== x.strategy_id),
                            )
                          }
                        />
                        　{x.strategy_id.slice(0, 8)}　{x.author}　{x.universe}
                        　{pct(x.is_metrics.net_excess)}
                      </summary>
                      <pre>{x.expression}</pre>
                      <p>{x.explanation}</p>
                      <p>
                        {x.neutralize} · {x.rebalance_days}일 · MDD{" "}
                        {pct(x.is_metrics.mdd)}
                      </p>
                    </details>
                  ))
                )}
                {pool.items.length > 0 && (
                  <details
                    onToggle={(e) => {
                      if (e.currentTarget.open && pool.items.length > 1)
                        action(async () => setPairs(await api("pool/pairs")));
                    }}
                  >
                    <summary>전략 유형과 상관관계 분석</summary>
                    {Object.keys(types).map((k) => (
                      <p key={k}>
                        {labels[k]}　
                        {pool.items.filter((x) => x.horizon_type === k).length}
                        개
                      </p>
                    ))}
                    {picked.length < 2 && (
                      <p>비교할 전략을 두 개 이상 선택하세요.</p>
                    )}
                    {picked.length >= 2 && pairs && (
                      <>
                        <Chart pairs={matrix} />
                        {Object.entries(matrix).flatMap(([k, v]) =>
                          Object.entries(v)
                            .filter(([j]) => j > k)
                            .map(([j, x]) => (
                              <p key={j + k}>
                                {k.slice(0, 7)} · {j.slice(0, 7)}　{x.days}일　
                                {x.corr?.toFixed(3) ?? "평가 보류"}
                              </p>
                            )),
                        )}
                      </>
                    )}
                  </details>
                )}
              </>
            )}
          </article>
        )}
      </main>
    </div>
  );
}
createRoot(document.getElementById("root")!).render(
  <Suspense fallback={<div className="empty">Alpha Lab 로딩 중…</div>}>
    <App />
  </Suspense>,
);
