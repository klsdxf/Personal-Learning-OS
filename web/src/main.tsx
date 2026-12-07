import React, { FormEvent, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";
import { Advanced } from "./Advanced";
import { PlanEdit } from "./PlanEdit";

type Row = Record<string, any>;
const labels: Record<string, string> = {
  active: "学习中",
  draft: "草案",
  paused: "已暂停",
  completed: "已完成",
  archived: "已归档",
  passed: "通过",
  not_passed: "未通过",
  insufficient_evidence: "证据不足",
  not_assessed: "未验收",
  independent: "独立完成",
  hinted: "方向提示",
  guided: "分步辅助",
  revealed: "已看答案",
  assess: "开始验收",
  submit: "提交答案",
  ask: "提问",
  clarify: "澄清题意",
  guide: "分步引导",
  hint: "方向提示",
  reveal: "查看解答",
  switch_case: "更换案例",
  pause: "暂停",
  resume: "继续",
  skip: "跳过",
  end: "结束本轮",
  relearn: "返回教学",
  case_failed: "案例未通过审核，请换题或跳过",
  teach: "学习案例",
  report: "验收报告",
  pending: "待学习",
  ended: "已结束",
  in_progress: "学习中",
  skipped: "已跳过",
};
const name = (s: string) => labels[s] || s;
async function api(path: string, method = "GET", data?: Row) {
  const r = await fetch("/api/v1/" + path, {
    method,
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
    },
    body: data === undefined ? undefined : JSON.stringify(data),
  });
  const v = await r.json();
  if (!r.ok) throw Error(v.code || JSON.stringify(v.detail));
  return v;
}
function fields(e: FormEvent<HTMLFormElement>) {
  e.preventDefault();
  return Object.fromEntries(new FormData(e.currentTarget));
}

function SourcePassages({
  runId,
  queryId,
  version,
}: {
  runId: string;
  queryId: string;
  version: number;
}) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Row | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!open) return;
    let current = true;
    setData(null);
    setError("");
    api("runs/" + runId + "/sources/" + queryId)
      .then((value) => {
        if (current) setData(value);
      })
      .catch(() => {
        if (current) setError("无法读取引用，请重新展开后再试。");
      });
    return () => {
      current = false;
    };
  }, [open, runId, queryId, version]);
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>查看引用原文</summary>
      {open &&
        (error ? (
          <p role="alert">{error}</p>
        ) : !data ? (
          <p>正在读取引用…</p>
        ) : (
          <>
            {data.items.map((s: Row) => (
              <article key={s.id}>
                <strong>{s.title}</strong>
                <small>
                  版本 {s.revision} · 第 {s.page} 页 · 字符位置 {s.offset + 1}
                </small>
                <blockquote>{s.text}</blockquote>
              </article>
            ))}
            {data.unavailable > 0 && (
              <p>{data.unavailable} 条引用的来源已不可用。</p>
            )}
          </>
        ))}
    </details>
  );
}

function App() {
  const [logged, L] = useState(false),
    [goals, G] = useState<Row[]>([]),
    [g, S] = useState<Row | null>(null),
    [tab, T] = useState("工作台"),
    [error, E] = useState(""),
    [busy, B] = useState(false),
    [features, F] = useState<string[]>([]);
  const [query, Q] = useState(""),
    [hits, H] = useState<Row[]>([]),
    [metrics, M] = useState<Row | null>(null);
  const [strategies, setStrategies] = useState<Record<string, string>>({});
  const [companionPath, setCompanionPath] = useState<string | null>(null);
  const [preview, setPreview] = useState("");
  useEffect(() => setPreview(""), [g?.id, g?.strategy, tab]);
  const selection = g?.strategy_history.findLast(
    (r: Row) => r.decision !== "reject",
  );
  async function load(id?: string) {
    const list = await api("goals");
    G(list.items);
    F(list.features);
    setCompanionPath(list.companion_path || null);
    setStrategies(list.strategy_options || {});
    L(true);
    if (id) {
      S(await api("goals/" + encodeURIComponent(id)));
      localStorage.setItem("goal", id);
    } else {
      localStorage.removeItem("goal");
      S(null);
    }
  }
  useEffect(() => {
    api("goals")
      .then(async (list) => {
        const params = new URLSearchParams(location.search);
        const explicitGoal = params.get("goal_id") || params.get("goal");
        const saved = localStorage.getItem("goal");
        T(
          location.pathname.endsWith("/companion")
            ? "设置"
            : params.get("tab") || "工作台",
        );
        await load(
          explicitGoal ||
            (list.items.some((x: Row) => x.id === saved)
              ? saved || undefined
              : undefined),
        );
      })
      .catch((e) => {
        if (e.message !== "LOGIN_REQUIRED") E(e.message);
      });
  }, []);
  async function perform(fn: () => Promise<unknown>) {
    E("");
    B(true);
    try {
      await fn();
    } catch (e) {
      E((e as Error).message);
      if ((e as Error).message.startsWith("STALE") && g) await load(g.id);
    } finally {
      B(false);
    }
  }
  const cmd = async (path: string, p: Row = {}, method = "POST") => {
    await api(path, method, { expected_version: g?.version, ...p });
    await load(g?.id);
  };
  function button(label: string, fn: () => Promise<unknown>) {
    return (
      <button key={label} disabled={busy} onClick={() => perform(fn)}>
        {label}
      </button>
    );
  }
  function form(
    fn: (data: Row) => Promise<unknown>,
    children: React.ReactNode,
    label: string,
  ) {
    return (
      <form
        onSubmit={(e) => {
          const data = fields(e);
          perform(() => fn(data));
        }}
      >
        {children}
        <button disabled={busy}>{label}</button>
      </form>
    );
  }
  const plan = g?.plans.find((p: Row) => p.id === g.active_plan_id),
    pending = g?.plans.findLast(
      (p: Row) => p.status === "pending_confirmation",
    );
  const run =
    g?.runs.findLast(
      (r: Row) => r.node !== "completed" && r.node !== "paused",
    ) || g?.runs.findLast((r: Row) => r.node === "paused");
  const attempt = run && g?.attempts.find((a: Row) => a.id === run.attempt_id);
  useEffect(() => {
    if (
      !run ||
      run.node === "paused" ||
      g?.status !== "active" ||
      tab !== "工作台"
    )
      return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        api("runs/" + run.id + "/heartbeat", "POST", {
          expected_version: run.version,
        }).catch(() => {});
      }
    }, 60000);
    return () => window.clearInterval(timer);
  }, [run?.id, run?.version, run?.node, g?.status, tab]);
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (!g || params.get("goal") !== g.id || tab !== params.get("tab")) return;
    const version = params.get("plan_version");
    if (version !== null && Number(version) !== (g.plan_version || 0)) {
      E("该入口的路线已更新，请在当前路线重新选择任务。");
      return;
    }
    const target = params.get("target");
    if (target) document.getElementById("learning-" + target)?.focus();
  }, [g?.id, tab]);
  function action(a: string, p: Row = {}) {
    return cmd("runs/" + run.id + "/actions", {
      expected_version: run.version,
      wait_id: run.wait_id,
      action: a,
      payload: p,
    });
  }
  function report(a: Row) {
    const r = a.result;
    return (
      <article key={a.id}>
        <h3>
          {name(r.status)} · {r.score} 分
        </h3>
        <p>
          {name(r.assistance)} · {r.level} · {r.rubric_revision}
        </p>
        <table>
          <thead>
            <tr>
              <th>输入</th>
              <th>提交的分支</th>
              <th>分项得分</th>
            </tr>
          </thead>
          <tbody>
            {r.criteria.map((c: Row) => (
              <tr key={c.criterion_id}>
                <td>{c.input}</td>
                <td>{c.submitted || "缺失"}</td>
                <td>{c.score}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <details>
          <summary>证据与申诉</summary>
          {(a.attachments || []).map((x: Row) => (
            <p key={x.id}>
              <a
                href={"/api/v1/attachments/" + x.id}
                target="_blank"
                rel="noreferrer"
              >
                {x.title} · 自报截图
              </a>
            </p>
          ))}
          <p>{a.question.prompt}</p>
          <p>证据编号 {a.id}</p>
          {form(
            (d) => cmd("attempts/" + a.id + "/appeals", d),
            <input name="reason" placeholder="说明复核理由" required />,
            "提交申诉",
          )}
          {a.appeals.map((x: Row) => (
            <p key={x.id}>已登记 · {x.reason}</p>
          ))}
        </details>
      </article>
    );
  }
  return (
    <>
      <header>
        <b>研习室</b>
        <span>Personal Learning OS</span>
        {logged && companionPath && (
          <a
            href={
              companionPath +
              (g ? "?" + new URLSearchParams({ goal_id: g.id }) : "")
            }
          >
            学习搭子
          </a>
        )}
        {logged &&
          button("退出", async () => {
            await api("auth/logout", "POST", {});
            L(false);
            S(null);
            G([]);
            H([]);
            M(null);
            localStorage.removeItem("goal");
          })}
      </header>
      <main>
        {error && <aside role="alert">{error}</aside>}
        {!logged ? (
          <section className="entry">
            <h1>进入研习室</h1>
            <p>登录以继续你的学习目标。</p>
            {form(
              async (d) => {
                await api("auth/" + d.mode, "POST", d);
                const p = new URLSearchParams(location.search);
                if (p.get("next") === "companion") {
                  const goal = p.get("goal");
                  location.assign(
                    "/companion/" +
                      (goal
                        ? "?" + new URLSearchParams({ goal_id: goal })
                        : ""),
                  );
                  return;
                }
                await load(p.get("goal_id") || p.get("goal") || undefined);
                if (location.pathname.endsWith("/companion")) T("设置");
                else T(p.get("tab") || "工作台");
              },
              <>
                <label>
                  账户
                  <input name="login" required minLength={2} />
                </label>
                <label>
                  密码
                  <input
                    name="password"
                    type="password"
                    minLength={10}
                    required
                  />
                </label>
                <label>
                  账户操作
                  <select name="mode">
                    <option value="login">登录</option>
                    <option value="register">创建账户</option>
                  </select>
                </label>
              </>,
              "继续",
            )}
          </section>
        ) : (
          <div className="layout">
            <nav>
              <h2>学习目标</h2>
              {goals.map((x) => (
                <button
                  className={x.id === g?.id ? "selected" : ""}
                  key={x.id}
                  onClick={() =>
                    perform(async () => {
                      await load(x.id);
                      T(
                        location.pathname.endsWith("/companion")
                          ? "设置"
                          : "工作台",
                      );
                      H([]);
                      M(null);
                    })
                  }
                >
                  {x.objective}
                  <small>{name(x.status)}</small>
                </button>
              ))}
              {button("＋ 新建目标", async () => {
                S(null);
                T("工作台");
              })}
            </nav>
            <section>
              {!g ? (
                <>
                  <h1>开始一个学习目标</h1>
                  <p>首发课程 · 条件路由 / 两项独立应用任务</p>
                  {form(
                    async (d) => {
                      const x = await api("goals", "POST", d);
                      await load(x.id);
                    },
                    <>
                      <label>
                        希望用条件路由解决什么问题？
                        <input name="objective" required />
                      </label>
                      <label>
                        时间和约束
                        <input name="constraints" />
                      </label>
                    </>,
                    "创建目标",
                  )}
                </>
              ) : (
                <>
                  <small>{name(g.status)} · 条件路由课程</small>
                  <h1>{g.objective}</h1>
                  <div className="tabs">
                    {["工作台", "档案", "扩展", "设置"].map((t) => (
                      <button
                        className={t === tab ? "selected" : ""}
                        key={t}
                        onClick={() => T(t)}
                      >
                        {t}
                      </button>
                    ))}
                  </div>
                  {tab === "工作台" && (
                    <>
                      {g.status === "paused" ? (
                        button("恢复目标", () =>
                          cmd("goals/" + g.id, { status: "active" }, "PATCH"),
                        )
                      ) : g.status === "archived" ||
                        g.status === "completed" ? (
                        <p>
                          {name(g.status)}，可在档案查看学习记录。
                          {g.unmet?.length > 0 &&
                            "尚未独立通过：" + g.unmet.join("、")}
                        </p>
                      ) : (
                        <>
                          {!g.profile_id && (
                            <>
                              <h2>确认起点</h2>
                              {button("使用已保存的通用画像", () =>
                                cmd("goals/" + g.id + "/profiles", {
                                  use_global: true,
                                }),
                              )}
                              {form(
                                (d) => cmd("goals/" + g.id + "/profiles", d),
                                <>
                                  <label>
                                    目前水平（可留空）
                                    <input name="level" />
                                  </label>
                                  <label>
                                    初步达标标准（可留空）
                                    <input name="standard" />
                                  </label>
                                  <label>
                                    验收层级
                                    <select
                                      name="target_level"
                                      defaultValue="L3"
                                    >
                                      <option value="L1">L1 辨认</option>
                                      <option value="L2">L2 自述原理</option>
                                      <option value="L3">L3 独立应用</option>
                                      <option value="L4">
                                        L4 陌生场景迁移
                                      </option>
                                    </select>
                                  </label>
                                </>,
                                "生成画像草案",
                              )}
                              {g.profiles
                                .filter((x: Row) => x.status === "draft")
                                .map((p: Row) => (
                                  <article key={p.id}>
                                    {Object.entries(p.fields).map(
                                      ([k, f]: [string, any]) => (
                                        <p key={k}>
                                          {k === "level" ? "水平" : "标准"} ·{" "}
                                          {f.value || "未知"}（
                                          {f.source === "unknown"
                                            ? "待验证"
                                            : f.source === "confirmed_profile"
                                              ? "已确认通用画像"
                                              : "自述"}
                                          ）
                                        </p>
                                      ),
                                    )}
                                    {button("确认画像", () =>
                                      cmd("profiles/" + p.id + "/decision", {
                                        decision: "accept",
                                      }),
                                    )}
                                    {button("确认并保存为通用画像", () =>
                                      cmd("profiles/" + p.id + "/decision", {
                                        decision: "accept",
                                        save_global: true,
                                      }),
                                    )}
                                    {button("拒绝", () =>
                                      cmd("profiles/" + p.id + "/decision", {
                                        decision: "reject",
                                      }),
                                    )}
                                  </article>
                                ))}
                            </>
                          )}
                          {g.profile_id && !plan && !pending && (
                            <>
                              <h2>前置诊断</h2>
                              {form(
                                (d) => cmd("goals/" + g.id + "/diagnostics", d),
                                <label>
                                  若 x &lt; 5 走低，否则走高。x=5 走哪一支？
                                  <input name="answer" />
                                </label>,
                                "记录诊断",
                              )}
                              {g.diagnostics.map((d: Row) => (
                                <p key={d.id}>
                                  {d.passed ? "已验证" : "边界条件待验证"}
                                </p>
                              ))}
                              {button("生成学习路线", () =>
                                cmd("goals/" + g.id + "/plans"),
                              )}
                            </>
                          )}
                          {pending && (
                            <>
                              <h2>路线待确认</h2>
                              {pending.base_task_states &&
                                pending.diff.map((c: Row, i: number) => {
                                  const fields: Record<string, string> = {
                                    objective: "学习目标",
                                    deadline: "关键期限",
                                    level: "验收层级",
                                    required: "必修",
                                    depends_on: "先修任务",
                                  };
                                  const value = (x: any) =>
                                    Array.isArray(x)
                                      ? x
                                          .map(
                                            (id) =>
                                              plan.tasks.find(
                                                (t: Row) => t.id === id,
                                              )?.title,
                                          )
                                          .join("、") || "无"
                                      : typeof x === "boolean"
                                        ? x
                                          ? "是"
                                          : "否"
                                        : x || "未设置";
                                  return (
                                    <p key={i}>
                                      {c.task} {fields[c.field]} ·{" "}
                                      {value(c.from)} → {value(c.to)}
                                    </p>
                                  );
                                })}
                              <p>{pending.assumptions.join(" · ")}</p>
                              {pending.tasks.map((t: Row) => (
                                <article key={t.id}>
                                  <h3>{t.title}</h3>
                                  <p>
                                    {t.definition} · {t.minutes} 分钟
                                  </p>
                                </article>
                              ))}
                              {button("确认路线", () =>
                                cmd("plans/" + pending.id + "/decision", {
                                  decision: "accept",
                                }),
                              )}
                              {button("拒绝路线", () =>
                                cmd("plans/" + pending.id + "/decision", {
                                  decision: "reject",
                                }),
                              )}
                            </>
                          )}
                          {plan && !run && (
                            <>
                              <h2>当前路线</h2>
                              <PlanEdit
                                key={plan.id}
                                tasks={plan.tasks}
                                objective={g.objective}
                                deadline={g.deadline}
                                busy={busy}
                                submit={(data) =>
                                  perform(() =>
                                    cmd("goals/" + g.id + "/plans", {
                                      ...data,
                                      base_plan: plan.id,
                                    }),
                                  )
                                }
                              />
                              {plan.tasks.map((t: Row) => (
                                <article
                                  key={t.id}
                                  id={"learning-" + t.id}
                                  tabIndex={-1}
                                >
                                  <small>
                                    {name(t.status)} · {t.minutes} 分钟
                                  </small>
                                  <h3>{t.title}</h3>
                                  <p>{t.definition}</p>
                                  {button("开始任务", () =>
                                    cmd("tasks/" + t.id + "/runs"),
                                  )}
                                  {t.depends_on.some(
                                    (id: string) =>
                                      plan.tasks.find((x: Row) => x.id === id)
                                        ?.status !== "ended",
                                  ) &&
                                    button("接受前置风险并开始", () =>
                                      cmd("tasks/" + t.id + "/runs", {
                                        accept_risk: true,
                                      }),
                                    )}
                                </article>
                              ))}
                            </>
                          )}
                          {run?.recovery_required &&
                            button("从最近检查点恢复", () =>
                              cmd("runs/" + run.id + "/recover", {
                                expected_version: run.version,
                              }),
                            )}
                          {run && !run.recovery_required && (
                            <>
                              <h2 id={"learning-" + run.task_id} tabIndex={-1}>
                                {name(run.node)}
                              </h2>
                              {plan?.tasks
                                .find((t: Row) => t.id === run.task_id)
                                ?.questions?.map((q: Row) => (
                                  <p key={q.run_id + "-" + q.message_index}>
                                    本轮待讨论 · {q.text}
                                  </p>
                                ))}
                              {run.node === "teach" && (
                                <>
                                  <p>
                                    {g.strategy_template ||
                                      strategies[g.strategy]}
                                  </p>
                                  {run.context?.evidence_ids?.length > 0 && (
                                    <details>
                                      <summary>查看本轮引用的验收记录</summary>
                                      {g.attempts
                                        .filter(
                                          (a: Row) =>
                                            a.result &&
                                            run.context.evidence_ids.includes(
                                              a.id,
                                            ),
                                        )
                                        .map(report)}
                                    </details>
                                  )}
                                  <article>
                                    <p>{run.lesson.prompt}</p>
                                    <p>
                                      案例输出 ·{" "}
                                      {run.lesson.example.join(" / ")}
                                    </p>
                                  </article>
                                </>
                              )}
                              {["teach", "case_failed"].includes(run.node) &&
                                run.lesson.quality && (
                                  <details>
                                    <summary>案例审核记录</summary>
                                    {run.lesson.quality.checked?.length > 0 && (
                                      <p>
                                        已核验 ·{" "}
                                        {run.lesson.quality.checked.join("、")}
                                      </p>
                                    )}
                                    {run.lesson.quality.unverified?.length >
                                      0 && (
                                      <p>
                                        待验证 ·{" "}
                                        {run.lesson.quality.unverified.join(
                                          "、",
                                        )}
                                      </p>
                                    )}
                                    {run.lesson.quality.previous_failures
                                      ?.length > 0 && (
                                      <ol>
                                        {run.lesson.quality.previous_failures.map(
                                          (reason: string, i: number) => (
                                            <li key={i}>{reason}</li>
                                          ),
                                        )}
                                      </ol>
                                    )}
                                    {run.lesson.quality.version && (
                                      <small>
                                        审核版本 {run.lesson.quality.version}
                                      </small>
                                    )}
                                  </details>
                                )}
                              {run.node === "assess" && (
                                <article>
                                  {attempt.question.prompt}
                                  <label>
                                    本地运行截图（自报证据）
                                    <input
                                      type="file"
                                      accept="image/png,image/jpeg"
                                      onChange={(e) => {
                                        const file = e.target.files?.[0];
                                        if (!file) return;
                                        perform(async () => {
                                          if (file.size > 3_000_000)
                                            throw Error("截图超过 3 MB");
                                          const base64 =
                                            await new Promise<string>(
                                              (resolve, reject) => {
                                                const r = new FileReader();
                                                r.onload = () =>
                                                  resolve(
                                                    String(r.result).split(
                                                      ",",
                                                    )[1],
                                                  );
                                                r.onerror = reject;
                                                r.readAsDataURL(file);
                                              },
                                            );
                                          await cmd(
                                            "attempts/" +
                                              attempt.id +
                                              "/attachments",
                                            { title: file.name, base64 },
                                          );
                                        });
                                      }}
                                    />
                                  </label>
                                  {(attempt.attachments || []).map((x: Row) => (
                                    <p key={x.id}>{x.title} · 已附上</p>
                                  ))}
                                </article>
                              )}
                              {run.node === "report" && report(attempt)}
                              {run.messages.map((m: Row, i: number) => (
                                <div key={i}>
                                  <p>
                                    {m.text} {m.reply}
                                  </p>
                                  {m.source_count > 0 &&
                                    features.includes("documents") && (
                                      <SourcePassages
                                        runId={run.id}
                                        queryId={m.source_query_id}
                                        version={g.version}
                                      />
                                    )}
                                </div>
                              ))}
                              {run.next_actions.includes("ask") &&
                                form(
                                  (d) =>
                                    action("ask", {
                                      text: d.text,
                                      use_documents: d.use_documents === "on",
                                    }),
                                  <>
                                    <label>
                                      关于当前案例的问题
                                      <input name="text" required />
                                    </label>
                                    {features.includes("documents") && (
                                      <label>
                                        <input
                                          type="checkbox"
                                          name="use_documents"
                                        />
                                        引用此目标的资料
                                      </label>
                                    )}
                                  </>,
                                  "提问",
                                )}
                              {run.next_actions.includes("submit") &&
                                form(
                                  (d) => action("submit", d),
                                  <>
                                    <label>
                                      {attempt.question.rubric.level === "L3"
                                        ? "三个分支标签"
                                        : attempt.question.instruction}
                                      <input name="answer" required />
                                    </label>
                                    <label>
                                      使用的外援（如有）
                                      <input name="external_help" />
                                    </label>
                                  </>,
                                  "提交答案",
                                )}
                              {run.next_actions
                                .filter(
                                  (a: string) => !["ask", "submit"].includes(a),
                                )
                                .map((a: string) =>
                                  button(name(a), () => action(a)),
                                )}
                            </>
                          )}
                        </>
                      )}
                    </>
                  )}
                  {tab === "档案" && (
                    <>
                      <h2>学习历史</h2>
                      <details>
                        <summary>按时间或关键字查找记录</summary>
                        <input
                          aria-label="历史关键字或日期"
                          value={query}
                          onChange={(e) => Q(e.target.value)}
                        />
                        {[...g.history]
                          .reverse()
                          .filter((e: Row) =>
                            [e.type, e.at, e.ref].join(" ").includes(query),
                          )
                          .map((e: Row) => (
                            <p key={e.id}>
                              {new Date(e.at).toLocaleString()} · {e.type}
                            </p>
                          ))}
                      </details>
                      <h2>验收报告</h2>
                      {g.diagnostics.length > 0 && (
                        <details>
                          <summary>前置诊断与申诉</summary>
                          {g.diagnostics.map((d: Row) => (
                            <article key={d.id}>
                              <p>
                                {d.prompt} · {d.passed ? "已验证" : "待验证"}
                              </p>
                              <p>
                                {d.answer ||
                                  (d.source ? "复用了已有证据" : "已跳过")}
                              </p>
                              {form(
                                (data) =>
                                  cmd("goals/" + g.id + "/diagnostic-appeals", {
                                    ...data,
                                    diagnostic_id: d.id,
                                  }),
                                <input
                                  aria-label="诊断申诉理由"
                                  name="reason"
                                  required
                                />,
                                "提交诊断申诉",
                              )}
                              {(d.appeals || []).map((a: Row) => (
                                <p key={a.id}>
                                  {a.reason} · {a.explanation || "等待复核"}
                                </p>
                              ))}
                            </article>
                          ))}
                        </details>
                      )}
                      {g.attempts.filter((a: Row) => a.result).map(report)}
                      <h2>三段复盘</h2>
                      {button("刷新记录", () => load(g.id))}
                      {g.runs
                        .filter(
                          (r: Row) =>
                            r.review_job &&
                            !g.reviews.some((v: Row) => v.run_id === r.id),
                        )
                        .map((r: Row) => (
                          <p key={r.id}>
                            {button("查看复盘进度", async () => {
                              const j = await api("jobs/" + r.review_job);
                              if (j.status === "failed_retryable")
                                await api(
                                  "jobs/" + r.review_job + "/retry",
                                  "POST",
                                  {},
                                );
                              await load(g.id);
                              if (j.status !== "completed")
                                E(
                                  j.status === "failed_retryable"
                                    ? "复盘已重新排队"
                                    : "复盘正在排队",
                                );
                            })}
                          </p>
                        ))}
                      {g.reviews.map((r: Row) => (
                        <article
                          key={r.id}
                          id={"learning-" + r.id}
                          tabIndex={-1}
                        >
                          {r.sections.map((s: Row) => (
                            <p key={s.name}>
                              <b>{s.name}</b> · {s.text}（{s.kind}）
                            </p>
                          ))}
                        </article>
                      ))}
                      {plan &&
                        g.runs.flatMap((r: Row) =>
                          r.messages.flatMap((m: Row, index: number) =>
                            m.kind === "ask" &&
                            m.text &&
                            plan.tasks.some(
                              (t: Row) => t.status === "pending",
                            ) ? (
                              <details key={r.id + "-" + index}>
                                <summary>{m.text}</summary>
                                {form(
                                  (d) =>
                                    cmd("runs/" + r.id + "/propose-question", {
                                      expected_version: r.version,
                                      message_index: index,
                                      task_id: d.task_id,
                                    }),
                                  <label>
                                    待讨论的任务
                                    <select name="task_id">
                                      {plan.tasks
                                        .filter(
                                          (t: Row) => t.status === "pending",
                                        )
                                        .map((t: Row) => (
                                          <option key={t.id} value={t.id}>
                                            {t.title}
                                          </option>
                                        ))}
                                    </select>
                                  </label>,
                                  "提议纳入路线",
                                )}
                              </details>
                            ) : (
                              []
                            ),
                          ),
                        )}
                      {g.adjustments.map((a: Row) => (
                        <article key={a.id}>
                          {a.field === "questions"
                            ? "纳入路线的问题 · " + a.to[a.to.length - 1].text
                            : `预计投入 ${a.from} → ${a.to} 分钟`}{" "}
                          {a.status === "pending_confirmation"
                            ? ["accept", "reject"].map((d, i) =>
                                button(["接受调整", "拒绝调整"][i], () =>
                                  cmd("adjustments/" + a.id + "/decision", {
                                    decision: d,
                                  }),
                                ),
                              )
                            : a.status === "accepted" &&
                              button("撤回调整", () =>
                                cmd("adjustments/" + a.id + "/decision", {
                                  decision: "undo",
                                }),
                              )}
                        </article>
                      ))}
                      <h2>学习记忆</h2>
                      {button("从复盘重建记忆", () =>
                        cmd("goals/" + g.id + "/rebuild-memory"),
                      )}
                      {g.memories.map((m: Row) => (
                        <article key={m.id}>
                          <b>
                            {m.key} ·{" "}
                            {m.category === "route_fit"
                              ? "路线适配"
                              : "学生表现"}
                            （{m.corrected ? "用户更正" : m.basis || "事实"}）
                          </b>
                          <p>
                            {m.value} · 来源 {m.source}
                          </p>
                          {form(
                            (d) => cmd("memories/" + m.id, d, "PATCH"),
                            <>
                              <input
                                aria-label="更正内容"
                                name="value"
                                required
                              />
                              <input aria-label="理由" name="reason" required />
                            </>,
                            "更正",
                          )}
                          {button("清除这条记忆", () =>
                            cmd("memories/" + m.id, {}, "DELETE"),
                          )}
                        </article>
                      ))}
                    </>
                  )}
                  {tab === "扩展" && (
                    <>
                      {features.includes("strategies") && (
                        <>
                          <h2>教学策略</h2>
                          <p>当前策略 · {g.strategy}</p>
                          <label>
                            预览策略
                            <select
                              disabled={busy}
                              value={preview || g.strategy}
                              onChange={(e) => setPreview(e.target.value)}
                            >
                              {Object.keys(strategies).map((k) => (
                                <option key={k}>{k}</option>
                              ))}
                            </select>
                          </label>
                          <p>{strategies[preview || g.strategy]}</p>
                          {preview && preview !== g.strategy && (
                            <>
                              {button("应用策略", () =>
                                cmd("goals/" + g.id + "/strategies", {
                                  strategy: preview,
                                }),
                              )}
                              {button("保留当前策略", async () => {
                                await cmd("goals/" + g.id + "/strategies", {
                                  strategy: preview,
                                  decision: "reject",
                                });
                                setPreview("");
                              })}
                            </>
                          )}
                          {selection &&
                            selection.decision !== "undo" &&
                            button("撤回上次切换", () =>
                              cmd("goals/" + g.id + "/strategies", {
                                decision: "undo",
                                selection_id: selection.id,
                              }),
                            )}
                        </>
                      )}
                      {features.includes("documents") && (
                        <>
                          <h2>参考资料</h2>
                          <label>
                            导入 PDF、Markdown 或文本
                            <input
                              type="file"
                              accept=".pdf,.md,.txt,.py,.ts,.js"
                              onChange={(e) => {
                                const file = e.target.files?.[0];
                                if (!file) return;
                                perform(async () => {
                                  if (file.size > 3_000_000)
                                    throw Error("文件超过 3 MB");
                                  if (
                                    file.name.toLowerCase().endsWith(".pdf")
                                  ) {
                                    const base64 = await new Promise<string>(
                                      (resolve, reject) => {
                                        const reader = new FileReader();
                                        reader.onload = () =>
                                          resolve(
                                            String(reader.result).split(",")[1],
                                          );
                                        reader.onerror = reject;
                                        reader.readAsDataURL(file);
                                      },
                                    );
                                    await cmd("documents", {
                                      goal_id: g.id,
                                      title: file.name,
                                      format: "pdf",
                                      base64,
                                    });
                                  } else
                                    await cmd("documents", {
                                      goal_id: g.id,
                                      title: file.name,
                                      text: await file.text(),
                                    });
                                });
                              }}
                            />
                          </label>
                          {form(
                            (d) => cmd("documents", { ...d, goal_id: g.id }),
                            <>
                              <input
                                name="title"
                                aria-label="资料标题"
                                required
                              />
                              <textarea
                                name="text"
                                aria-label="正文"
                                required
                              />
                            </>,
                            "保存资料",
                          )}
                          {g.documents.map((d: Row) => (
                            <p key={d.id}>
                              {d.title} · {d.status}{" "}
                              {["queued", "failed_retryable"].includes(
                                d.status,
                              ) &&
                                button("取消解析", () =>
                                  cmd("jobs/" + d.job_id + "/cancel", {}),
                                )}
                              {d.status === "failed_retryable" &&
                                button("重试解析", () =>
                                  cmd("jobs/" + d.job_id + "/retry", {}),
                                )}
                              {button("删除资料", async () => {
                                await cmd("documents/" + d.id, {}, "DELETE");
                                H([]);
                              })}
                            </p>
                          ))}
                          <label>
                            查找来源
                            <input
                              value={query}
                              onChange={(e) => Q(e.target.value)}
                            />
                          </label>
                          {button("检索", async () =>
                            H(
                              await api(
                                "goals/" +
                                  g.id +
                                  "/search?q=" +
                                  encodeURIComponent(query),
                              ),
                            ),
                          )}
                          {hits.map((c) => (
                            <blockquote key={c.id}>
                              {c.text}
                              <footer>
                                {c.title} · 第 {c.page} 页
                              </footer>
                            </blockquote>
                          ))}
                        </>
                      )}
                      {features.includes("concepts") && plan && (
                        <>
                          <h2>概念关系</h2>
                          {form(
                            (d) =>
                              cmd("concept-edges", { ...d, goal_id: g.id }),
                            <>
                              {["from", "to"].map((k, i) => (
                                <label key={k}>
                                  {i ? "后续概念" : "起始概念"}
                                  <select
                                    name={k}
                                    defaultValue={plan.tasks[i]?.concept}
                                  >
                                    {plan.tasks.map((t: Row) => (
                                      <option key={t.id}>{t.concept}</option>
                                    ))}
                                  </select>
                                </label>
                              ))}
                              <select name="kind" aria-label="关系">
                                <option value="required">必须先修</option>
                                <option value="recommended">建议先修</option>
                                <option value="related">相关</option>
                              </select>
                            </>,
                            "添加关系",
                          )}
                          {g.concept_edges.map((e: Row, i: number) => (
                            <p key={i}>
                              {e.from} → {e.to} · {e.kind}
                            </p>
                          ))}
                        </>
                      )}
                      {features.includes("reviews") && (
                        <>
                          <h2>复习排程</h2>
                          {g.schedules.map((s: Row) => (
                            <article
                              key={s.id}
                              id={"learning-" + s.id}
                              tabIndex={-1}
                            >
                              {s.key} · {s.level} ·{" "}
                              {new Date(s.due_at).toLocaleDateString()}{" "}
                              {form(
                                (d) =>
                                  cmd(
                                    "schedules/" + s.id,
                                    { due_at: new Date(d.due).toISOString() },
                                    "PATCH",
                                  ),
                                <input
                                  required
                                  aria-label="新的复习时间"
                                  type="datetime-local"
                                  name="due"
                                />,
                                "改期",
                              )}
                              {!s.paused &&
                                g.status === "active" &&
                                (!run || run.node === "paused") &&
                                button("开始复习", async () => {
                                  await cmd("schedules/" + s.id + "/runs", {
                                    due_revision: s.revision,
                                  });
                                  T("工作台");
                                })}
                              {run && run.node !== "paused" && (
                                <small>
                                  请先暂停或结束当前任务，再开始复习。
                                </small>
                              )}
                              {button(s.paused ? "恢复排程" : "暂停排程", () =>
                                cmd(
                                  "schedules/" + s.id,
                                  { paused: !s.paused },
                                  "PATCH",
                                ),
                              )}
                            </article>
                          ))}
                        </>
                      )}
                      {features.includes("analytics") && (
                        <>
                          <h2>学习统计</h2>
                          {button("读取最新统计", async () =>
                            M(await api("goals/" + g.id + "/analytics")),
                          )}
                          {metrics && (
                            <article>
                              <p>
                                验收 {metrics.sample} 次 · 复试{" "}
                                {metrics.retests} 次
                              </p>
                              <p>
                                独立掌握 {metrics.coverage.demonstrated} /{" "}
                                {metrics.coverage.planned} 项
                              </p>
                              {Object.entries(metrics.groups).map(
                                ([k, v]: [string, any]) => (
                                  <p key={k}>
                                    {k} · 独立通过 {v.independent_pass} /{" "}
                                    {v.scorable_independent} · 辅助通过{" "}
                                    {v.assisted_pass}
                                  </p>
                                ),
                              )}
                              <p>
                                证据完整{" "}
                                {metrics.evidence_completeness.complete} /{" "}
                                {metrics.evidence_completeness.submitted} ·
                                延迟复验保留 {metrics.retention.retained} /{" "}
                                {metrics.retention.tested}
                              </p>
                              {Object.entries(metrics.weeks).map(
                                ([week, data]: [string, any]) => (
                                  <details key={week}>
                                    <summary>
                                      {week} 当周首次独立通过{" "}
                                      {
                                        data.first_independent_attempt_ids
                                          .length
                                      }{" "}
                                      项
                                    </summary>
                                    {g.attempts
                                      .filter((a: Row) =>
                                        data.first_independent_attempt_ids.includes(
                                          a.id,
                                        ),
                                      )
                                      .map(report)}
                                  </details>
                                ),
                              )}
                            </article>
                          )}
                        </>
                      )}
                    </>
                  )}
                  {tab === "设置" && (
                    <>
                      <h2>目标与账户</h2>
                      {button(
                        g.timing_authorization?.enabled
                          ? "取消时长微调授权"
                          : "允许未开始的任务每次延长 5 分钟",
                        () =>
                          cmd("goals/" + g.id + "/timing-authorization", {
                            enabled: !g.timing_authorization?.enabled,
                          }),
                      )}
                      {button(
                        g.memory_enabled === false
                          ? "开启学习记忆"
                          : "关闭学习记忆",
                        () =>
                          cmd("goals/" + g.id + "/memory-settings", {
                            enabled: g.memory_enabled === false,
                          }),
                      )}
                      {g.memory_enabled !== false && (
                        <fieldset>
                          <legend>生成及使用的记忆类别</legend>
                          {Object.entries({
                            performance: "学生表现（事实）",
                            route_fit: "路线适配（推断）",
                          }).map(([category, label]) => (
                            <label key={category}>
                              <input
                                type="checkbox"
                                disabled={busy}
                                checked={
                                  g.memory_categories?.[category] ??
                                  category === "performance"
                                }
                                onChange={(e) => {
                                  const enabled = e.currentTarget.checked;
                                  perform(() =>
                                    cmd("goals/" + g.id + "/memory-settings", {
                                      category,
                                      enabled,
                                    }),
                                  );
                                }}
                              />{" "}
                              {label}
                            </label>
                          ))}
                        </fieldset>
                      )}
                      <Advanced
                        key={g.id}
                        goal={g}
                        api={api}
                        features={features}
                        reload={() => load(g.id)}
                      />
                      {["json", "markdown"].map((format) =>
                        button("导出 " + format, async () => {
                          const job = await api("exports", "POST", { format });
                          let snapshot = await api("jobs/" + job.job_id);
                          for (
                            let i = 0;
                            snapshot.status === "pending" && i < 90;
                            i++
                          ) {
                            await new Promise((resolve) =>
                              setTimeout(resolve, 500),
                            );
                            snapshot = await api("jobs/" + job.job_id);
                          }
                          if (!snapshot.data)
                            throw Error(
                              "导出作业尚未完成，请检查教学 worker。",
                            );
                          const data = snapshot.data;
                          const url = URL.createObjectURL(
                            new Blob([
                              data.content ?? JSON.stringify(data, null, 2),
                            ]),
                          );
                          const a = document.createElement("a");
                          a.href = url;
                          a.download =
                            "learning." + (format === "json" ? "json" : "md");
                          a.click();
                          setTimeout(() => URL.revokeObjectURL(url), 1000);
                        }),
                      )}
                      {g.status === "active" &&
                        button("暂停学习目标", () =>
                          cmd("goals/" + g.id, { status: "paused" }, "PATCH"),
                        )}
                      {g.status === "active" &&
                        button("标记目标完成", () =>
                          cmd(
                            "goals/" + g.id,
                            { status: "completed" },
                            "PATCH",
                          ),
                        )}
                      {g.status !== "archived" &&
                        button("归档目标", () =>
                          cmd("goals/" + g.id, { status: "archived" }, "PATCH"),
                        )}
                      {button("删除目标", async () => {
                        if (window.confirm("永久删除本目标及学习记录？")) {
                          await api("goals/" + g.id, "DELETE", {
                            expected_version: g.version,
                          });
                          await load();
                        }
                      })}
                      {button("删除账户", async () => {
                        if (window.confirm("永久删除账户及所有目标？")) {
                          await api("account", "DELETE", {});
                          location.reload();
                        }
                      })}
                    </>
                  )}
                </>
              )}
            </section>
          </div>
        )}
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
