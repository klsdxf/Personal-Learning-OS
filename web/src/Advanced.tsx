import React, { useState } from "react";
type Row = Record<string, any>;
type Props = {
  goal: Row;
  features: string[];
  api: (path: string, method?: string, data?: Row) => Promise<any>;
  reload: () => Promise<void>;
};
export function Advanced({ goal, features, api, reload }: Props) {
  const [code, setCode] = useState(""),
    [id, setId] = useState(""),
    [result, setResult] = useState<Row | null>(null),
    [grants, setGrants] = useState<string[]>([]),
    [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false);
  async function act(f: () => Promise<unknown>) {
    setBusy(true);
    try {
      setMessage("");
      await f();
    } catch (e) {
      setMessage((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const params = new URLSearchParams(location.search);
  const requested = location.pathname === "/settings/integrations/companion";
  const base = "goals/" + goal.id;
  return (
    <>
      {message && <aside role="alert">{message}</aside>}
      {features.includes("executions") && (
        <article>
          <h3>验证 Python 代码</h3>
          <p>
            读取一个整数。低于 5 时输出「低」，否则输出「高」。测试版本
            routing-2。
          </p>
          <label>
            程序
            <textarea value={code} onChange={(e) => setCode(e.target.value)} />
          </label>
          <button
            disabled={busy || !code.trim()}
            onClick={() =>
              act(async () => {
                const r = await api("executions", "POST", {
                  expected_version: goal.version,
                  goal_id: goal.id,
                  language: "python",
                  code,
                  test_revision: "routing-2",
                });
                setId(r.id);
                setResult(r);
                await reload();
              })
            }
          >
            提交执行
          </button>
          {id && (
            <button
              onClick={() =>
                act(async () => setResult(await api("executions/" + id)))
              }
            >
              读取执行结果
            </button>
          )}
          {result && (
            <p role="status">
              {result.status}{" "}
              {result.result?.passed != null &&
                ` · ${result.result.passed} / ${result.result.total}`}
            </p>
          )}
        </article>
      )}
      <article>
        <h3>学习搭子授权</h3>
        {requested && params.get("goal_id") === goal.id && (
          <>
            <p>
              允许搭子读取「{goal.objective}」的学习摘要。请求权限为{" "}
              {params.get("scope") || "summary:read"}。
            </p>
            <button
              disabled={busy}
              onClick={() =>
                act(async () => {
                  const q = Object.fromEntries(params);
                  const r = await api(base + "/authorize", "POST", {
                    ...q,
                    expected_version: goal.version,
                  });
                  location.assign(r.redirect);
                })
              }
            >
              授权此目标并返回
            </button>
            {params.get("redirect_uri") === "/companion/callback" && (
              <a
                href={
                  "/companion/?" + new URLSearchParams({ goal_id: goal.id })
                }
              >
                暂不授权，返回搭子
              </a>
            )}
          </>
        )}
        <button
          disabled={busy}
          onClick={() =>
            act(async () => {
              const list = await api(base + "/grants");
              setGrants(list);
              if (!list.length) setMessage("当前目标没有有效授权");
            })
          }
        >
          查看有效授权
        </button>
        {grants.map((grant) => (
          <p key={grant}>
            搭子 · {grant.slice(0, 8)}{" "}
            <button
              disabled={busy}
              onClick={() =>
                act(async () => {
                  await api(base + "/revoke", "POST", {
                    grant_id: grant,
                    expected_version: goal.version,
                  });
                  setGrants(grants.filter((x) => x !== grant));
                  await reload();
                })
              }
            >
              撤销授权
            </button>
          </p>
        ))}
      </article>
    </>
  );
}
