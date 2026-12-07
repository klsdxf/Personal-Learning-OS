"use strict";
const $ = (id) => document.getElementById(id);
const reasons = {
  appointment: "明确预约",
  window: "确认学习窗口",
  review: "到期复习",
  progress: "新成果",
  restore: "恢复学习",
  idle: "闲置提醒",
};
const states = {
  available: "站内可读",
  scheduled: "待提醒",
  fired: "已触发",
  cancelled: "已取消",
  expired: "已过期",
  suppressed: "已拦截",
  unknown: "结果待核实",
  accepted_by_provider: "通道已接收",
  QUIET_HOURS: "静默时段",
  PAUSED: "提醒已暂停",
  DAILY_CAP: "已达今日上限",
  WEEKLY_CAP: "已达本周上限",
  NO_CONSENT: "缺少授权",
};
const combined = location.pathname.startsWith("/companion/");
let token = combined ? null : sessionStorage.getItem("companion-key"),
  settings,
  active,
  personas,
  page = "chat";
const values = (id) => Object.fromEntries(new FormData($(id)));
function node(tag, text, root) {
  const n = document.createElement(tag);
  n.textContent = text;
  root.append(n);
  return n;
}
function action(root, label, fn) {
  const b = node("button", label, root);
  b.type = "button";
  b.onclick = () => run(fn, b);
  return b;
}
async function run(fn, button) {
  if (button) button.disabled = true;
  $("status").textContent = "";
  try {
    await fn();
  } catch (e) {
    $("status").textContent = e.message;
  } finally {
    if (button) button.disabled = false;
  }
}
const errors = {
  UNAUTHORIZED: "密钥无效，请重新登录。",
  STALE_VERSION: "设置已更新，请刷新后重试。",
  STALE_PLAN: "计划已更新，请重新读取目标卡。",
  NO_CONSENT: "请先在设置中授权此类提醒。",
  SCOPE_REVOKED: "请检查教学授权及搭子读取设置。",
  CHANNEL_UNAVAILABLE: "该通道尚未配置。",
  TEACHING_UNAVAILABLE: "教学端暂时不可用。",
  STATE_EXPIRED: "授权请求已过期，请返回研习室重新选择学习搭子。",
  TIME_IN_PAST: "请选择未来的时间。",
  CHAT_PAUSED: "请先恢复对话。",
};
async function api(path, method = "GET", body) {
  const headers = combined ? {} : { Authorization: "Bearer " + token };
  if (method !== "GET")
    Object.assign(headers, {
      "Content-Type": "application/json",
      "Idempotency-Key": crypto.randomUUID(),
    });
  const r = await fetch("/api/v1/companion/" + path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json();
  if (combined && r.status === 401 && data.code === "LOGIN_REQUIRED") {
    const next = new URLSearchParams({ next: "companion" });
    const goal = new URLSearchParams(location.search).get("goal_id");
    if (goal) next.set("goal", goal);
    location.replace("/?" + next);
    throw Error("请先登录教学工作台。");
  }
  if (!r.ok)
    throw Object.assign(Error(errors[data.code] || data.code || "请求失败"), {
      code: data.code,
    });
  return data;
}
async function list(path) {
  let out = [],
    cursor;
  do {
    const data = await api(
      path + (cursor ? "?cursor=" + encodeURIComponent(cursor) : ""),
    );
    out.push(...data.items);
    cursor = data.next_cursor;
  } while (cursor);
  return out;
}
function form(id, fn) {
  $(id).onsubmit = (e) => {
    e.preventDefault();
    run(fn, e.submitter);
  };
}
function click(id, fn) {
  $(id).onclick = () => run(fn, $(id));
}
async function prefs(data) {
  await api("settings", "PATCH", {
    ...data,
    expected_version: settings.version,
  });
  await refresh();
}
async function refresh() {
  settings = await api("settings");
  personas = await list("personas");
  $("mode").textContent = settings.demo
    ? "演示空间 · 合成教学数据"
    : "个人学习空间";
  $("person").textContent = personas.find(
    (p) => p.id === settings.persona_id,
  ).name;
  $("pause").textContent = settings.paused_chat ? "恢复对话" : "暂停对话";
  $("goal").querySelector("[data-authorize]").hidden = settings.demo;
  if (settings.demo && !$("goal").elements.goal_id.value)
    $("goal").elements.goal_id.value = "g1";
  const f = $("prefs").elements;
  for (const k of ["enabled", "teaching"]) f[k].checked = settings[k];
  for (const k of [
    "tzid",
    "quiet_start",
    "quiet_end",
    "daily_cap",
    "weekly_cap",
    "total_cap",
    "cooldown_hours",
  ])
    f[k].value = settings[k];
  renderReasons();
  await openPage(page);
}
async function login() {
  const params = new URLSearchParams(location.search);
  let goal = combined ? params.get("goal_id") : null;
  if (
    location.pathname === "/callback" ||
    location.pathname === "/companion/callback"
  ) {
    const q = new URLSearchParams(location.search);
    const grant = await api("teaching-callback", "POST", {
      state: q.get("state"),
      code: q.get("code"),
    });
    goal = grant.authorized_goal_id;
    history.replaceState(
      null,
      "",
      combined ? "/companion/?" + new URLSearchParams({ goal_id: goal }) : "/",
    );
    page = "plan";
  }
  if (goal) {
    $("goal").elements.goal_id.value = goal;
    page = "plan";
  }
  if (combined) {
    $("studio").hidden = false;
    $("studio").href = goal ? "/?" + new URLSearchParams({ goal }) : "/";
    $("goal").elements.goal_id.closest("label").hidden = true;
    $("goal").hidden = !goal;
    if (!goal)
      node(
        "p",
        "请先在教学工作台选择学习目标，再从该目标进入搭子。",
        $("plan"),
      );
  }
  await refresh();
  if (!combined) sessionStorage.setItem("companion-key", token);
  $("login").hidden = true;
  $("workspace").hidden = false;
}
form("login", async () => {
  token = values("login").token;
  await login();
});
click("logout", async () => {
  if (combined) {
    const response = await fetch("/api/v1/auth/logout", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Idempotency-Key": crypto.randomUUID(),
      },
      body: "{}",
    });
    if (!response.ok) throw Error("退出失败");
    location.replace("/");
    return;
  }
  sessionStorage.removeItem("companion-key");
  location.reload();
});
async function openPage(name) {
  page = name;
  document
    .querySelectorAll("section")
    .forEach((s) => (s.hidden = s.id !== name));
  document
    .querySelectorAll("nav button")
    .forEach((b) =>
      b.setAttribute("aria-current", String(b.dataset.page === name)),
    );
  if (name === "chat") await chat();
  if (name === "inbox") await inbox();
  if (name === "memory") await memories();
  if (name === "plan") {
    $("card").replaceChildren();
    if (combined && values("goal").goal_id) {
      authorize.hidden = false;
      if (settings.teaching) {
        try {
          await loadCard();
        } catch (e) {
          if (e.code !== "SCOPE_REVOKED") {
            $("status").textContent = e.message;
            return;
          }
        }
      }
      if (!authorize.hidden)
        node(
          "p",
          "授权当前目标后，可以在这里查看学习进度和下一项任务。",
          $("card"),
        );
    }
  }
}
document
  .querySelectorAll("nav button")
  .forEach((b) => (b.onclick = () => run(() => openPage(b.dataset.page))));
async function chat() {
  const rows = await list("sessions");
  $("sessions").replaceChildren();
  if (!rows.some((s) => s.id === active)) active = rows.at(-1)?.id;
  rows.forEach((s, i) => {
    const o = node("option", "对话 " + (i + 1), $("sessions"));
    o.value = s.id;
  });
  $("thread").replaceChildren();
  if (!active) {
    node("p", "写下第一条消息，开始对话。", $("thread"));
    return;
  }
  $("sessions").value = active;
  for (const m of await list("sessions/" + active + "/messages")) {
    const box = node("div", "", $("thread"));
    box.className = "bubble " + (m.role === "user" ? "mine" : "");
    node(
      "small",
      m.role === "user"
        ? "我"
        : personas.find((p) => p.id === m.persona_id)?.name,
      box,
    );
    node("p", m.text, box);
    if (m.intent === "preference")
      action(box, "确认并保存偏好", async () => {
        const text = prompt("确认要保存的偏好");
        if (text) await api("memories", "POST", { source: m.source, text });
      });
  }
  $("thread").scrollTop = $("thread").scrollHeight;
}
$("sessions").onchange = () => {
  active = $("sessions").value;
  run(chat);
};
click("newSession", async () => {
  active = (await api("sessions", "POST", {})).id;
  await chat();
});
click("pause", () => prefs({ paused_chat: !settings.paused_chat }));
form("speak", async () => {
  if (!active) active = (await api("sessions", "POST", {})).id;
  await api("sessions/" + active + "/messages", "POST", values("speak"));
  $("speak").reset();
  await refresh();
});
async function loadCard() {
  const id = values("goal").goal_id,
    root = $("card");
  root.replaceChildren();
  if (combined) authorize.hidden = false;
  const c = await api("value-cards?goal_id=" + encodeURIComponent(id));
  if (combined) authorize.hidden = true;
  node("h2", c.goal, root);
  node("p", c.benefit, root);
  for (const e of c.evidence)
    action(root, e.text, async () => {
      const record = await api(
        "evidence/" +
          encodeURIComponent(e.id) +
          "?goal_id=" +
          encodeURIComponent(id),
      );
      node(
        "p",
        "证据 " +
          record.evidence_id +
          " · " +
          record.label +
          " · " +
          record.task_id +
          " · " +
          record.level +
          " · " +
          record.result +
          " · " +
          record.assistance,
        root,
      );
    });
  if (c.action)
    action(root, "选择这个任务", async () => {
      const intent = await api("teaching-intents", "POST", c.action);
      action(root, "确认进入教学端", async () => {
        const r = await api(
          "teaching-intents/" + intent.id + "/confirm",
          "POST",
          {},
        );
        if (r.path) location.assign(r.path);
        else $("status").textContent = "演示任务入口已确认。";
      });
    });
}
form("goal", loadCard);
form("persona", async () => {
  const p = await api("personas", "POST", values("persona"));
  const root = $("preview");
  root.replaceChildren();
  node(
    "p",
    [p.name, p.style, p.address, p.profile].filter(Boolean).join(" · "),
    root,
  );
  action(root, "使用这个角色", async () => {
    await api("personas/" + p.id, "PATCH", {
      expected_version: settings.version,
    });
    root.replaceChildren();
    await refresh();
  });
});
form("prefs", () => {
  const f = $("prefs").elements;
  return prefs({
    enabled: f.enabled.checked,
    teaching: f.teaching.checked,
    tzid: f.tzid.value,
    quiet_start: +f.quiet_start.value,
    quiet_end: +f.quiet_end.value,
    daily_cap: +f.daily_cap.value,
    weekly_cap: +f.weekly_cap.value,
    total_cap: +f.total_cap.value,
    cooldown_hours: +f.cooldown_hours.value,
  });
});
function renderReasons() {
  const root = $("reasons"),
    ch = $("channels").elements.channel.value;
  root.replaceChildren();
  Object.entries(reasons).forEach(([v, label]) => {
    const l = node("label", label, root),
      box = document.createElement("input");
    box.type = "checkbox";
    box.value = v;
    box.checked = settings.consents[ch]?.includes(v) || false;
    l.prepend(box);
  });
}
$("channels").elements.channel.onchange = renderReasons;
form("channels", async () => {
  await api("consents", "POST", {
    channel: values("channels").channel,
    reasons: Array.from(
      $("reasons").querySelectorAll(":checked"),
      (b) => b.value,
    ),
    expected_version: settings.version,
  });
  await refresh();
});
click("unpause", () => prefs({ pause_until: null }));
form("book", async () => {
  const d = values("book");
  d.fold = d.fold === "" ? null : +d.fold;
  await api("reminders", "POST", d);
  await inbox();
});
let inboxVersion = "";
async function inbox(onlyChanges = false) {
  const root = $("notices"),
    book = $("bookings");
  const [notices, bookings] = await Promise.all([
    list("inbox"),
    list("reminders"),
  ]);
  const version = JSON.stringify(
    [...notices, ...bookings].map((row) => [row.id, row.version]),
  );
  if (onlyChanges && version === inboxVersion) return;
  inboxVersion = version;
  root.replaceChildren();
  book.replaceChildren();
  if (!notices.length) node("p", "暂无提醒消息。", root);
  for (const m of notices.reverse()) {
    const box = node("article", "", root);
    node(
      "small",
      reasons[m.reason] +
        " · " +
        new Date(m.sent_at).toLocaleString() +
        " · " +
        (states[m.status] || m.status),
      box,
    );
    node("p", m.text, box);
    action(box, "选择学习任务", () => openPage("plan"));
    action(box, "稍后提醒", () => {
      $("book").elements.local_datetime.focus();
    });
    for (const [k, label] of [
      ["rest_today", "今天休息"],
      ["helpful", "有帮助"],
      ["too_frequent", "太频繁"],
      ["stop", "停止提醒"],
    ])
      action(box, label, async () => {
        const f = await api("messages/" + m.id + "/feedback", "POST", {
          kind: k,
        });
        settings = await api("settings");
        $("status").textContent = "反馈已保存";
        if (k !== "helpful")
          action(box, "撤销反馈", async () => {
            await api("messages/" + m.id + "/feedback", "POST", {
              kind: "undo",
              feedback_id: f.id,
            });
            await refresh();
          });
      });
  }
  for (const r of bookings.reverse()) {
    const box = node("article", "", book);
    const state = r.suppressed_reason || r.status;
    node(
      "p",
      r.local_datetime + " · " + r.tzid + " · " + (states[state] || state),
      box,
    );
    if (r.status === "scheduled") {
      action(box, "取消", async () => {
        await api("reminders/" + r.id, "DELETE", {
          expected_version: r.version,
        });
        await inbox();
      });
      action(box, "改期", async () => {
        const local_datetime = prompt(
          "新的本地时间 YYYY-MM-DDTHH:mm",
          r.local_datetime,
        );
        if (local_datetime) {
          await api("reminders/" + r.id, "PATCH", {
            local_datetime,
            expected_version: r.version,
          });
          await inbox();
        }
      });
    }
  }
}
async function memories() {
  const root = $("memories");
  root.replaceChildren();
  const rows = await list("memories");
  if (!rows.length) node("p", "目前没有已确认的偏好。", root);
  for (const m of rows) {
    const box = node("article", "", root);
    node("p", m.text, box);
    node("small", "来源消息 " + m.source, box);
    action(box, "更正", async () => {
      const text = prompt("更正偏好", m.text);
      if (text) {
        await api("memories/" + m.id, "PATCH", {
          text,
          expected_version: m.version,
        });
        await memories();
      }
    });
    action(box, "删除", async () => {
      await api("memories/" + m.id, "DELETE", { expected_version: m.version });
      await memories();
    });
  }
}
click("export", async () => {
  const data = await api("export", "POST", {});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
  );
  a.download = "companion.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
});
click("clear", async () => {
  if (
    confirm("清除所有搭子对话、记忆、预约、消息与反馈？教学原始记录会保留。")
  ) {
    await api("history", "DELETE", { expected_version: settings.version });
    active = null;
    await refresh();
  }
});
const authorize = action($("goal"), "前往教学端授权", async () => {
  const goal_id = values("goal").goal_id;
  if (!goal_id) throw Error("请先输入要授权的目标 ID。");
  const r = await api("teaching-authorization", "POST", { goal_id });
  location.assign(r.url);
});
authorize.dataset.authorize = "true";
setInterval(() => {
  if ((combined || token) && settings && page === "inbox" && !document.hidden)
    inbox(true).catch((e) => {
      $("status").textContent = e.message;
    });
}, 10000);
if (combined) {
  $("login").hidden = true;
  $("studio").hidden = false;
}
if (combined || token) run(login);
