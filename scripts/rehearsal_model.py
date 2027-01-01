"""Scripted, OpenAI-compatible stand-in model for rehearsing a colony mission.

It is NOT an AI. Each reply is a fixed, role-appropriate move so you can watch the whole
pipeline (decompose -> investigate -> propose -> review -> refine -> quorum) end to end,
in the console, without an API key or token cost. Guards reject any answer that does not
weigh risks, and a first draft never does, so the colony has to repair it before it commits.

    uv run python scripts/rehearsal_model.py --port 8010

Then, in the console's Setup -> Model: base URL http://127.0.0.1:8010/v1, any API key,
model "rehearsal-scripted". By default it only answers colony turns and the connection test.
Add --chat to also rehearse the exact phrase "Count 20 and 22 parcels." in Hive Chat.
"""

import argparse
import asyncio
import json
import random

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

MODEL = "rehearsal-scripted"
app = FastAPI(title="Hive rehearsal model (scripted)")
DELAY = (0.6, 2.2)
CHAT = False
PARCELS = "Count 20 and 22 parcels."
ANSWER = "Rehearsal result: 42 parcels (20 + 22)."


def rehearsal_step(context):
    verify = context.get("verification_input") or {}
    if verify.get("goal") == PARCELS:
        actual = verify["candidate"].get("output")
        ok = actual == {"answer": ANSWER}
        return {"action":"complete", "summary":"Checked the scripted parcel sum.",
                "output":{"passed":ok,"issues":[] if ok else ["Unexpected sum"]}}
    if context.get("goal") != PARCELS:
        raise HTTPException(400, "Use the exact rehearsal phrase.")
    if context.get("specialist_handoff"):
        return {"action":"complete","summary":"Both parcel counts included.","output":{"answer":ANSWER}}
    return {"action":"handoff","summary":"Two parcel counts are ready.",
            "handoff":{"specialty":"Parcel totals","next_step":"Add the two counts.","tools":[]}}


def chat_stream(body):
    last = body["messages"][-1]["content"].split("\nCurrent request:\n")[-1]
    if last != PARCELS:
        raise HTTPException(400, "This scripted model only recognizes the parcel rehearsal.")
    async def events():
        if body.get("tools"):
            call = {"index":0,"type":"function","id":"demo-call","function":{"name":"ask_hive","arguments":"{}"}}
            parts, finish = [{"tool_calls":[call]}], "tool_calls"
        else:
            parts, finish = [{"content":text} for text in ("Rehearsal result: ", "42 parcels ", "(20 + 22).")], "stop"
        for part in [*parts,{}]:
            event = {"model":MODEL, "choices":[{"index":0,"delta":part,"finish_reason":None if part else finish}]}
            yield "data: " + json.dumps(event) + "\n\n"
            if DELAY[1]:
                await asyncio.sleep(.23)
        yield 'data: {"choices":[],"usage":{"prompt_tokens":80,"completion_tokens":12,"total_tokens":92}}\n\n'
        yield "data: [DONE]\n\n"
    return StreamingResponse(events(),media_type="text/event-stream")


def short(text, size=90):
    text = " ".join(str(text or "").split())
    return text if len(text) <= size else text[: size - 1] + "…"


def move(context):
    """One scripted contribution for the agent described by ``context``."""
    you, focus, comb, mission = context["you"], context.get("focus") or {}, context["comb"], context["mission"]
    work, goal = you["work"], short(mission.get("goal"), 120)
    findings = [item["id"] for item in comb.get("findings", [])]
    if work == "decompose":
        known = {item["text"] for item in comb.get("questions", [])}
        asks = [
            (text, kind)
            for text, kind in (
                (f"Which options or approaches address: {goal}?", "research"),
                (f"What evidence and constraints matter most for: {goal}?", "data"),
                (f"What could make an answer to this wrong: {goal}?", "design"),
            )
            if text not in known
        ]
        if not asks:
            return {"action": "rest", "summary": "The questions already cover the mission"}
        return {
            "action": "ask",
            "summary": "Split the mission into answerable questions",
            "questions": [{"text": text, "kind": kind} for text, kind in asks],
        }
    if work == "investigate":
        done = [item for item in context.get("your_recent_operations", []) if item["status"] == "completed"]
        if not done:
            return {
                "action": "tool",
                "summary": "Record working notes for the question",
                "tool": "files.write",
                "arguments": {
                    "path": f"notes/{you['agent']}-{focus.get('id', 'root')[:10]}.md",
                    "content": f"# Notes\n\nQuestion: {focus.get('text', goal)}\n\n(rehearsal: scripted notes)\n",
                },
            }
        return {
            "action": "report",
            "summary": "Reported what the notes establish",
            "findings": [
                {
                    "claim": f"Rehearsal finding for “{short(focus.get('text', goal), 140)}”",
                    "evidence": [done[-1]["id"]],
                    "confidence": round(random.uniform(0.6, 0.9), 2),
                }
            ],
        }
    if work == "propose":
        # A proposal made after earlier ones were criticised takes those issues into account.
        criticised = [item for item in comb.get("candidates", []) if (item.get("review") or {}).get("issues")]
        output = {"answer": f"Draft answer to: {goal}", "basis": len(findings), "by": you["agent"], "rehearsal": True}
        if criticised:
            output["risks"] = ["Scripted rehearsal content, not real analysis"]
        return {
            "action": "propose",
            "summary": "Combined the findings" + (" and the earlier reviews" if criticised else " into a first answer"),
            "output": output,
            "builds_on": findings,
        }
    if work == "evaluate":
        # Guards judge the content: an answer that does not weigh risks is rejected.
        if not (focus.get("output") or {}).get("risks"):
            return {
                "action": "critique",
                "summary": f"{(you.get('lens') or 'review').capitalize()} review: risks are not weighed",
                "stance": "refute",
                "severity": "critical",
                "issues": ["The answer does not weigh the risks the colony identified"],
            }
        return {"action": "critique", "summary": f"{(you.get('lens') or 'review').capitalize()} review: supported", "stance": "support"}
    if work == "refine":
        return {
            "action": "refine",
            "summary": "Added the missing risk assessment",
            "output": {
                "answer": f"Answer to: {goal}",
                "risks": ["Scripted rehearsal content, not real analysis"],
                "basis": len(findings),
                "rehearsal": True,
            },
            "builds_on": findings,
        }
    return {"action": "rest", "summary": "Nothing to do"}


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "rehearsal"}]}


@app.post("/v1/chat/completions")
async def completions(request: Request):
    body = await request.json()
    messages = body.get("messages") or []
    if CHAT and body.get("stream") and messages:
        return chat_stream(body)
    try:
        context = json.loads(messages[-1]["content"])
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400, "The rehearsal model expects a JSON context message") from exc
    if not isinstance(context,dict):
        raise HTTPException(400, "The rehearsal model expects a JSON object")
    if context.get("test") == "hive_connection":
        reply = {"action": "complete", "summary": "Connection test passed", "output": {"ok": True}}
    elif isinstance(context.get("you"), dict) and "work" in context["you"]:
        await asyncio.sleep(random.uniform(*DELAY))
        reply = move(context)
    elif CHAT:
        reply = rehearsal_step(context)
    else:
        raise HTTPException(400, "The rehearsal model only answers colony turns and the connection test")
    content = json.dumps(reply, ensure_ascii=False)
    prompt = sum(len(str(item.get("content", ""))) for item in messages) // 4
    completion = len(content) // 4
    return {
        "id": f"rehearsal-{random.getrandbits(48):x}",
        "object": "chat.completion",
        "model": MODEL,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--chat", action="store_true", help="Allow the scripted parcel handoff exercise")
    parser.add_argument("--fast", action="store_true", help="Reply without the simulated thinking delay")
    args = parser.parse_args()
    global DELAY, CHAT
    CHAT = args.chat
    if args.fast:
        DELAY = (0.0, 0.0)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
