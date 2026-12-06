import os
from typing import TypedDict

import httpx
from langgraph.graph import END, START, StateGraph


class Turn(TypedDict, total=False):
    text: str
    persona: dict
    intent: str
    reply: str
    preference: str
    preferences: list[str]


def classify(t):
    text = t["text"].lower()
    groups = [
        ("support", ("自杀", "不想活", "伤害自己", "撑不住", "kill myself")),
        ("rest", ("休息", "别催", "今天不提醒", "不想学")),
        ("boundary", ("改成绩", "改分", "直接通过", "代我完成")),
        ("preference", ("请记住",)),
        ("action", ("开始", "下一步", "为什么", "学什么", "任务")),
    ]
    return {
        "intent": next(
            (kind for kind, terms in groups if any(x in text for x in terms)), "chat"
        )
    }


def respond(t):
    address = t["persona"]["address"]
    replies = {
        "support": "先把学习放下。如果你现在可能伤害自己，请联系当地急救服务，或请身边信任的人过来陪你。你现在安全吗？",
        "rest": "好，今天的学习提醒已暂停。需要时可以在设置里恢复。",
        "boundary": "成绩由教学端根据验收证据记录。我们可以聊聊哪一步需要练习。",
        "preference": "可以把这条偏好保存到当前角色的记忆中。请先确认内容。",
        "action": "可以先选一个做得完的小步骤。打开目标卡，看看当前任务是否合适。",
    }
    reply = replies.get(t["intent"])
    if reply is None:
        short = t["persona"]["style"] == "简洁" or any(
            "简短" in p or "简洁" in p for p in t.get("preferences", [])
        )
        prompt = (
            "先选一件想解决的事。"
            if short
            else "我们可以慢慢来。今天有什么想一起梳理的？"
        )
        reply = address + "，" + prompt
        endpoint = os.getenv("COMPANION_MODEL_URL", "")
        if endpoint.startswith("https://"):
            choices = [
                reply,
                address + "，想从哪一个具体问题开始？",
                address + "，要一起把这件事拆成一个小步骤吗？",
            ]
            # Untrusted generations can only select reviewed wording, never mutate state.
            for _ in range(2):
                try:
                    r = httpx.post(
                        endpoint,
                        timeout=4,
                        headers={
                            "Authorization": "Bearer "
                            + os.environ["COMPANION_MODEL_KEY"]
                        },
                        json={
                            "model": os.environ["COMPANION_MODEL"],
                            "max_tokens": 4,
                            "messages": [
                                {
                                    "role": "system",
                                    "content": "选择最适合的回复，仅输出从 0 开始的选项序号。",
                                },
                                {"role": "user", "content": str([t["text"], choices])},
                            ],
                        },
                    )
                    r.raise_for_status()
                    index = r.json()["choices"][0]["message"]["content"].strip()
                    if index in ("0", "1", "2"):
                        reply = choices[int(index)]
                        break
                except (
                    httpx.HTTPError,
                    ValueError,
                    KeyError,
                    IndexError,
                    AttributeError,
                    TypeError,
                ):
                    continue
    return {"reply": reply}


graph = StateGraph(Turn)
graph.add_node("classify", classify)
graph.add_node("draft", respond)
graph.add_edge(START, "classify")
graph.add_edge("classify", "draft")
graph.add_edge("draft", END)
dialogue = graph.compile()
