"""AI assistant: chats, the agent loop and its routes (/api/ai/...).

How a turn works:
  1. The browser sends the user's message, the chosen endpoint and the page it is on.
  2. The server sends the chat to the endpoint (OpenAI chat completions with tools, streamed) and
     passes the text on to the browser as Server-Sent Events.
  3. Tool calls run as the signed-in user (ai_tools.AppClient), their results go back to the
     model, and this repeats until the model answers without tools.
  4. A proposal (create or change something) or a question to the user ends the turn. Confirm on
     the card runs the proposal (still as the user) and continues the turn.
"""

import asyncio
import json
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import tls
from .ai_help import CHANGE_RULE, EXAMPLE_MESSAGES, FOLLOW_UP_PROMPT, ROLE_TEXT, SYSTEM_PROMPT
from .ai_tools import BY_NAME, PAGES, ROLE_RANK, AppClient, ToolError, as_result, error_text, tools_for
from .auth import effective_role, require
from .db import AiChat, AiMessage, CaCert, Endpoint, Run, SessionLocal, User, get_db, iso, now

router = APIRouter(prefix="/api/ai")

MAX_ROUNDS = 12  # model calls per turn, so a confused model cannot loop for ever
HISTORY_MAX = 60_000  # characters of history sent to the model (older turns are left out)
OLD_RESULT_MAX = 400  # older tool results are cut to this, the model can call the tool again
ANSWER_TOKENS_MAX = 8000  # longest answer (thinking included) per model call
TEXT_MAX = 20_000  # longest user message
# Added to the newest user message (not shown, not saved): small models forget the system prompt's
# rules after a few tool calls, a reminder next to the question keeps them.
REMINDER = (
    "\n\n[App reminder, not from the user: choices via ask_user; changes via propose_*; numbers only from tool "
    "results.]"
)
EMPTY_NUDGE = "[App note: your last reply had no text for the user. Write your answer to the user now.]"
TOOL_HINT = (
    "This endpoint did not accept tool calls. vLLM needs --enable-auto-tool-choice and --tool-call-parser "
    "(for example hermes for Qwen); llama.cpp needs --jinja."
)

ACTIVE: set[int] = set()  # chats that are answering right now (one turn at a time per chat)


# ------------------------------------------------------------------ request bodies


class AiEndpointIn(BaseModel):
    """A saved endpoint (endpoint_id), or a custom one that is not saved (its key stays in the browser tab)."""

    endpoint_id: int | None = None
    base_url: str = Field("", max_length=2048)
    model: str = Field("", max_length=300)
    api_key: str = Field("", max_length=2000)
    tls_verify: bool = True


class AiTurnIn(BaseModel):
    endpoint: AiEndpointIn
    page: dict = {}  # where the user is: {"path", "title", "time_zone", "form"}
    thinking: bool | None = None  # None = the server's default; True/False = chat_template_kwargs


class AiMessageIn(AiTurnIn):
    text: str = Field(min_length=1, max_length=TEXT_MAX)


class ConfirmIn(AiTurnIn):
    name: str | None = Field(None, max_length=200)  # the name typed on the card
    api_key: str | None = Field(None, max_length=2000)  # the API key typed on an endpoint card


# ------------------------------------------------------------------ the endpoint


class Target:
    """Where the chat goes: URL, model, headers and TLS setting."""

    def __init__(self, base_url: str, model: str, api_key: str, verify):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.verify = verify


def resolve_target(db: Session, chosen: AiEndpointIn, user: User) -> Target:
    trusted = list(db.scalars(select(CaCert.pem)))
    if chosen.endpoint_id:
        endpoint = db.get(Endpoint, chosen.endpoint_id)
        if not endpoint:
            raise HTTPException(404, "Endpoint not found")
        return Target(
            endpoint.base_url, endpoint.model, endpoint.api_key, tls.verify_setting(endpoint.tls_verify, trusted)
        )
    # A custom address makes the server send requests there, so it needs the same role as saving an
    # endpoint: readers pick a saved one.
    if ROLE_RANK[effective_role(user)] < ROLE_RANK["tester"]:
        raise HTTPException(403, "Custom endpoints need the tester role: choose a saved endpoint")
    if not chosen.base_url.startswith(("http://", "https://")):
        raise HTTPException(400, "Choose an endpoint, or give a custom URL starting with http:// or https://")
    return Target(chosen.base_url, chosen.model, chosen.api_key, tls.verify_setting(chosen.tls_verify, trusted))


async def model_name(target: Target) -> str:
    """The endpoint's model, or the first one the server lists."""
    if target.model:
        return target.model
    async with httpx.AsyncClient(verify=target.verify, timeout=15) as client:
        response = await client.get(target.base_url + "/models", headers=target.headers)
        response.raise_for_status()
        models = response.json().get("data") or []
    if not models:
        raise LlmError("The endpoint lists no models: set a model name")
    return models[0]["id"]


# ------------------------------------------------------------------ talking to the model


class LlmError(Exception):
    pass


THINK_BLOCK = re.compile(r"<think>(.*?)</think>", re.S)
TEXT_TOOL_CALL = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


def split_thinking(content: str, reasoning: str) -> tuple[str, str]:
    """Servers without a reasoning parser send the thinking inside the text: move it out."""
    if "</think>" in content:
        before, _, after = content.partition("</think>")
        reasoning = (reasoning + before.replace("<think>", "")).strip()
        content = after
    found = THINK_BLOCK.findall(content)
    if found:
        reasoning = (reasoning + "\n".join(found)).strip()
        content = THINK_BLOCK.sub("", content)
    return content.strip(), reasoning


def calls_from_text(content: str) -> tuple[str, list[dict]]:
    """Servers without a tool-call parser send Hermes-style <tool_call>{...}</tool_call> text: read it."""
    calls = []
    for raw in TEXT_TOOL_CALL.findall(content):
        try:
            parsed = json.loads(raw)
        except ValueError:
            continue
        arguments = parsed.get("arguments", {})
        calls.append(
            {
                "id": f"call_{uuid.uuid4().hex[:12]}",
                "type": "function",
                "function": {
                    "name": parsed.get("name", ""),
                    "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments),
                },
            }
        )
    return (TEXT_TOOL_CALL.sub("", content).strip() if calls else content), calls


async def stream_completion(
    target: Target, model: str, messages: list[dict], tools: list[dict], thinking: bool | None
) -> AsyncIterator[dict]:
    """Stream one model answer. Yields {"type": "text"|"thinking", "delta"} and at the end
    {"type": "answer", "content", "reasoning", "tool_calls"}."""
    body: dict[str, Any] = {"model": model, "messages": messages, "stream": True, "max_tokens": ANSWER_TOKENS_MAX}
    if tools:
        body["tools"] = tools
    if thinking is not None:
        body["chat_template_kwargs"] = {"enable_thinking": thinking}
    content, reasoning, calls = "", "", {}
    timeout = httpx.Timeout(300, connect=10)
    async with httpx.AsyncClient(verify=target.verify, timeout=timeout) as client:
        async with client.stream(
            "POST", target.base_url + "/chat/completions", json=body, headers=target.headers
        ) as response:
            if response.status_code != 200:
                text = (await response.aread()).decode(errors="replace")[:500]
                hint = f" {TOOL_HINT}" if response.status_code == 400 and "tool" in text.lower() else ""
                raise LlmError(f"The endpoint answered HTTP {response.status_code}: {text}{hint}")
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                if chunk.get("error"):
                    raise LlmError(f"The endpoint reported an error: {str(chunk['error'])[:500]}")
                delta = ((chunk.get("choices") or [{}])[0]).get("delta") or {}
                thought = delta.get("reasoning_content") or delta.get("reasoning")
                if thought:
                    reasoning += thought
                    yield {"type": "thinking", "delta": thought}
                if delta.get("content"):
                    content += delta["content"]
                    yield {"type": "text", "delta": delta["content"]}
                for part in delta.get("tool_calls") or []:
                    call = calls.setdefault(part.get("index", 0), {"id": "", "name": "", "arguments": ""})
                    call["id"] = part.get("id") or call["id"]
                    function = part.get("function") or {}
                    call["name"] += function.get("name") or ""
                    call["arguments"] += function.get("arguments") or ""
    content, reasoning = split_thinking(content, reasoning)
    tool_calls = [
        {
            "id": call["id"] or f"call_{uuid.uuid4().hex[:12]}",
            "type": "function",
            "function": {"name": call["name"], "arguments": call["arguments"] or "{}"},
        }
        for _, call in sorted(calls.items())
    ]
    if not tool_calls:
        content, tool_calls = calls_from_text(content)
    yield {"type": "answer", "content": content, "reasoning": reasoning, "tool_calls": tool_calls}


# ------------------------------------------------------------------ chat history


def save_message(chat_id: int, role: str, content: str = "", data: dict | None = None) -> int:
    with SessionLocal() as db:
        message = AiMessage(chat_id=chat_id, role=role, content=content, data=data or {})
        db.add(message)
        chat = db.get(AiChat, chat_id)
        chat.updated_at = now()
        if role == "user" and chat.title == "New chat":
            chat.title = " ".join(content.split())[:60] or "New chat"
        db.commit()
        return message.id


def update_message(message_id: int, content: str, data: dict):
    with SessionLocal() as db:
        message = db.get(AiMessage, message_id)
        message.content = content
        message.data = data
        db.commit()


def load_rows(chat_id: int) -> list[AiMessage]:
    with SessionLocal() as db:
        return list(db.scalars(select(AiMessage).where(AiMessage.chat_id == chat_id).order_by(AiMessage.id)))


def resolve_pending(chat_id: int, answer: str):
    """Questions and proposals still open when the user writes: a question gets the message as its
    answer, a proposal counts as not confirmed."""
    for row in load_rows(chat_id):
        if row.role == "tool" and row.data.get("state") == "pending":
            answered = "question" in row.data
            update_message(
                row.id,
                f"The user answered: {answer[:2000]}"
                if answered
                else "Not confirmed: the user wrote a new message instead.",
                {**row.data, "state": "answered" if answered else "skipped"},
            )


def llm_history(rows: list[AiMessage]) -> list[dict]:
    """The chat in the OpenAI format, every tool call answered. When it is longer than HISTORY_MAX:
    first the oldest tool results are cut (the model can call the tool again), then the oldest turns
    are left out."""
    out: list[dict] = []
    open_calls: list[str] = []

    def close_open_calls():
        for call_id in open_calls:
            out.append({"role": "tool", "tool_call_id": call_id, "content": "(not run: the chat was stopped)"})
        open_calls.clear()

    for row in rows:
        if row.role == "tool":
            call_id = row.data.get("tool_call_id", "")
            if call_id not in open_calls:
                continue
            open_calls.remove(call_id)
            content = row.content or "Waiting for the user."
            out.append({"role": "tool", "tool_call_id": call_id, "content": content})
            continue
        close_open_calls()
        if row.role == "user":
            out.append({"role": "user", "content": row.content})
        elif row.role == "assistant":
            message: dict[str, Any] = {"role": "assistant", "content": row.content or ""}
            if row.data.get("tool_calls"):
                message["tool_calls"] = row.data["tool_calls"]
                open_calls.extend(call["id"] for call in row.data["tool_calls"])
            out.append(message)
    close_open_calls()
    last_user = next((m for m in reversed(out) if m["role"] == "user"), None)
    if last_user:
        last_user["content"] += REMINDER
    size = lambda: sum(len(json.dumps(m, ensure_ascii=False)) for m in out)  # noqa: E731
    # 1. Cut the oldest long tool results (all but the newest turn's) until it fits.
    newest_user = max((i for i, m in enumerate(out) if m["role"] == "user"), default=0)
    for message in out[:newest_user]:
        if size() <= HISTORY_MAX:
            break
        if message["role"] == "tool" and len(message["content"]) > OLD_RESULT_MAX:
            message["content"] = message["content"][:OLD_RESULT_MAX] + "… (older result, cut: call the tool again)"
    # 2. Still too long: leave out the oldest turns (from one user message to the next).
    while size() > HISTORY_MAX:
        next_user = next((i for i, m in enumerate(out) if i > 0 and m["role"] == "user"), None)
        if next_user is None:
            break
        out = out[next_user:]
    return out


def page_text(page: dict) -> str:
    """The 'Now' part of the system prompt: time, the page and an unsaved form on it."""
    lines = [f"- Time: {datetime.now(timezone.utc).isoformat(timespec='minutes')} (UTC)"]
    if page.get("time_zone"):
        lines.append(f"- The user's time zone: {str(page['time_zone'])[:60]}")
    if page.get("title") or page.get("path"):
        lines.append(
            f"- The user is on the page: {str(page.get('title', ''))[:200]} ({str(page.get('path', ''))[:200]})"
        )
    if page.get("form"):
        form = json.dumps(page["form"], ensure_ascii=False)[:4000]
        lines.append(f"- An unsaved form is open on the page with these values: {form}")
    return "\n".join(lines)


def system_message(user: User, page: dict) -> dict:
    role = effective_role(user)
    text = SYSTEM_PROMPT.format(
        username=user.display_name or user.username,
        role_text=ROLE_TEXT.get(role, role),
        change_rule=CHANGE_RULE["reader" if role == "reader" else "other"],
        page_text=page_text(page),
    )
    return {"role": "system", "content": text}


# ------------------------------------------------------------------ one turn


def busy_endpoint_warning(target: Target) -> str | None:
    """A run in progress on the same server: the chat would change its results."""
    with SessionLocal() as db:
        running = db.scalars(select(Run).where(Run.status == "running")).all()
    for run in running:
        if (run.endpoint_url or "").rstrip("/") == target.base_url:
            return f"Run #{run.id} is benchmarking this endpoint right now: the chat changes that run's results."
    return None


async def run_tool(app: AppClient, chat_id: int, call: dict, role: str) -> tuple[list[dict], bool]:
    """Run one tool call and save its result. Returns the events for the browser and whether the turn
    stops here (a proposal, a question, a new chat)."""
    name = call["function"]["name"]
    data = {"tool_call_id": call["id"], "name": name, "state": "done"}
    tool = BY_NAME.get(name)
    try:
        args = json.loads(call["function"]["arguments"] or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
    except ValueError as exc:
        args, error = {}, f"Error: the arguments are not valid JSON ({exc})"
    else:
        error = None
    data["args"] = args
    if tool and ROLE_RANK[tool.role] > ROLE_RANK.get(role, -1):
        error = f"Error: this needs the '{tool.role}' role; the user is a {role}"
    elif not tool:
        error = f"Error: there is no tool '{name}'"
    if error:
        save_message(chat_id, "tool", error, {**data, "state": "error"})
        return [{"type": "tool", "id": call["id"], "name": name, "state": "error", "summary": error}], False

    if tool.kind == "read":
        try:
            content = as_result(await tool.run(app, args))
        except ToolError as exc:
            content, data["state"] = f"Error: {exc}", "error"
        except (KeyError, ValueError, TypeError) as exc:
            content, data["state"] = f"Error: missing or wrong argument ({exc})", "error"
        save_message(chat_id, "tool", content, data)
        return [
            {"type": "tool", "id": call["id"], "name": name, "state": data["state"], "summary": content[:300]}
        ], False

    if tool.kind == "propose":
        try:
            proposal = await tool.run(app, args)
        except ToolError as exc:
            content = f"Error: {exc}"
            save_message(chat_id, "tool", content, {**data, "state": "error"})
            return [{"type": "tool", "id": call["id"], "name": name, "state": "error", "summary": content}], False
        except (KeyError, ValueError, TypeError) as exc:
            content = f"Error: missing or wrong argument ({exc})"
            save_message(chat_id, "tool", content, {**data, "state": "error"})
            return [{"type": "tool", "id": call["id"], "name": name, "state": "error", "summary": content}], False
        save_message(chat_id, "tool", "", {**data, "state": "pending", "proposal": proposal.as_dict()})
        return [{"type": "card"}], True

    # ui tools
    if name == "ask_user":
        options = [o for o in args.get("options") or [] if isinstance(o, dict) and o.get("label")][:6]
        if not args.get("question") or not options:
            content = "Error: give a question and at least one option with a label"
            save_message(chat_id, "tool", content, {**data, "state": "error"})
            return [{"type": "tool", "id": call["id"], "name": name, "state": "error", "summary": content}], False
        question = {"question": str(args["question"])[:500], "options": options, "multiple": bool(args.get("multiple"))}
        save_message(chat_id, "tool", "", {**data, "state": "pending", "question": question})
        return [{"type": "card"}], True
    if name == "open_page":
        path = str(args.get("path", ""))
        if not PAGES.match(path):
            content = "Error: not a page of the app. Pages: /runs, /runs/<id>, /compare?ids=1,2, /planned, /suites, /endpoints"
            save_message(chat_id, "tool", content, {**data, "state": "error"})
            return [{"type": "tool", "id": call["id"], "name": name, "state": "error", "summary": content}], False
        save_message(chat_id, "tool", f"Opened {path} for the user.", data)
        return [{"type": "navigate", "path": path}], False
    # start_new_chat
    save_message(chat_id, "tool", "A new chat was started.", data)
    return [{"type": "new_chat"}], True


async def run_turn(request: Request, user: User, chat_id: int, body: AiTurnIn, target: Target) -> AsyncIterator[dict]:
    """Model calls and tool calls until the model answers without tools or the turn has to wait."""
    role = effective_role(user)
    headers = {k: v for k, v in request.headers.items() if k.lower() in ("cookie", "authorization")}
    app = AppClient(request.app, headers)
    try:
        warning = await asyncio.to_thread(busy_endpoint_warning, target)
        if warning:
            yield {"type": "warning", "text": warning}
        model = await model_name(target)
        tools = tools_for(role)
        nudged = False
        for _ in range(MAX_ROUNDS):
            rows = await asyncio.to_thread(load_rows, chat_id)
            # The example messages go before the history: a shown tool call taught the model to use option
            # cards better than examples written into the prompt.
            messages = [system_message(user, body.page), *EXAMPLE_MESSAGES, *llm_history(rows)]
            if nudged:
                messages.append({"role": "user", "content": EMPTY_NUDGE})
            answer = None
            async for event in stream_completion(target, model, messages, tools, body.thinking):
                if event["type"] == "answer":
                    answer = event
                else:
                    yield event
            if not answer["content"].strip() and not answer["tool_calls"] and not nudged:
                # Small models sometimes stop after thinking: ask once more for the written answer.
                nudged = True
                continue
            data = {"tool_calls": answer["tool_calls"], "thinking": answer["reasoning"], "model": model}
            await asyncio.to_thread(save_message, chat_id, "assistant", answer["content"], data)
            yield {"type": "step"}  # the browser reloads the chat here
            if not answer["tool_calls"]:
                return
            stop = False
            for call in answer["tool_calls"]:
                yield {"type": "tool", "id": call["id"], "name": call["function"]["name"], "state": "running"}
                events, stops = await run_tool(app, chat_id, call, role)
                stop = stop or stops
                for event in events:
                    yield event
            if stop:
                return
        yield {"type": "warning", "text": f"Stopped after {MAX_ROUNDS} steps. Ask again to go on."}
    except (LlmError, httpx.HTTPError) as exc:
        text = str(exc) or type(exc).__name__
        if isinstance(exc, httpx.HTTPError) and not isinstance(exc, httpx.HTTPStatusError):
            text = f"Could not reach the endpoint ({type(exc).__name__}: {exc})"
        yield {"type": "error", "text": text[:800]}
    finally:
        await app.close()


def sse(events: AsyncIterator[dict], chat_id: int) -> StreamingResponse:
    """The turn as Server-Sent Events; one turn at a time per chat."""

    async def stream():
        try:
            async for event in events:
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        finally:
            ACTIVE.discard(chat_id)
        yield 'data: {"type": "done"}\n\n'

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@contextmanager
def one_turn(chat_id: int):
    """Mark the chat as answering until its stream ends (sse); unmark it if starting fails."""
    if chat_id in ACTIVE:
        raise HTTPException(409, "This chat is still answering")
    ACTIVE.add(chat_id)
    try:
        yield
    except BaseException:
        ACTIVE.discard(chat_id)
        raise


# ------------------------------------------------------------------ routes


def own_chat(db: Session, chat_id: int, user: User) -> AiChat:
    chat = db.get(AiChat, chat_id)
    if not chat or chat.user_id != user.id:
        raise HTTPException(404, "Chat not found")
    return chat


def message_out(row: AiMessage) -> dict:
    """A message for the panel."""
    out = {"id": row.id, "role": row.role, "content": row.content, "created_at": iso(row.created_at)}
    if row.role == "assistant":
        out["thinking"] = row.data.get("thinking") or ""
        out["tool_calls"] = [{"id": c["id"], "name": c["function"]["name"]} for c in row.data.get("tool_calls") or []]
        out["follow_ups"] = row.data.get("follow_ups") or []
    if row.role == "tool":
        keys = ("tool_call_id", "name", "args", "state", "proposal", "question", "result", "link")
        out.update({k: row.data[k] for k in keys if k in row.data})
        out["content"] = row.content[:3000]
    return out


def chat_out(chat: AiChat) -> dict:
    return {"id": chat.id, "title": chat.title, "created_at": iso(chat.created_at), "updated_at": iso(chat.updated_at)}


@router.get("/chats")
def list_chats(db: Session = Depends(get_db), user: User = Depends(require("reader"))):
    chats = db.scalars(select(AiChat).where(AiChat.user_id == user.id).order_by(AiChat.updated_at.desc()))
    return [chat_out(chat) for chat in chats]


@router.post("/chats")
def new_chat(db: Session = Depends(get_db), user: User = Depends(require("reader"))):
    chat = AiChat(user_id=user.id)
    db.add(chat)
    db.commit()
    return chat_out(chat)


@router.get("/chats/{chat_id}")
def get_chat(chat_id: int, db: Session = Depends(get_db), user: User = Depends(require("reader"))):
    chat = own_chat(db, chat_id, user)
    return {**chat_out(chat), "answering": chat_id in ACTIVE, "messages": [message_out(m) for m in chat.messages]}


@router.delete("/chats/{chat_id}")
def delete_chat(chat_id: int, db: Session = Depends(get_db), user: User = Depends(require("reader"))):
    if chat_id in ACTIVE:
        raise HTTPException(409, "This chat is still answering")
    db.delete(own_chat(db, chat_id, user))
    db.commit()
    return {"ok": True}


@router.post("/chats/{chat_id}/messages")
def send_message(
    chat_id: int,
    body: AiMessageIn,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("reader")),
):
    own_chat(db, chat_id, user)
    if len(json.dumps(body.page)) > 20_000:
        raise HTTPException(400, "The page data is too large")
    target = resolve_target(db, body.endpoint, user)
    with one_turn(chat_id):
        resolve_pending(chat_id, body.text)
        save_message(chat_id, "user", body.text, {"page": str(body.page.get("title", ""))[:200]})
        return sse(run_turn(request, user, chat_id, body, target), chat_id)


FOLLOW_UPS_MAX = 3
FOLLOW_UP_LENGTH_MAX = 120


def last_plain_answer(rows: list[AiMessage]) -> AiMessage | None:
    """The chat's last message when it is a finished answer: no tool call, no question or card waiting."""
    if not rows or rows[-1].role != "assistant" or rows[-1].data.get("tool_calls") or not rows[-1].content.strip():
        return None
    return rows[-1]


def follow_up_request(rows: list[AiMessage], answer: AiMessage, page: dict) -> list[dict]:
    asked = next((r.content for r in reversed(rows) if r.role == "user"), "")
    talk = f"Page: {page.get('title') or 'unknown'}\nUser: {asked[:1500]}\nAssistant: {answer.content[:3000]}"
    return [{"role": "system", "content": FOLLOW_UP_PROMPT}, {"role": "user", "content": talk}]


def parse_follow_ups(text: str) -> list[str]:
    """The JSON list from the model's reply; anything else gives no follow-ups."""
    found = re.search(r"\[.*\]", split_thinking(text, "")[0], re.S)
    try:
        items = json.loads(found.group(0)) if found else []
    except ValueError:
        return []
    clean = [" ".join(str(i).split()) for i in items if isinstance(i, str)]
    return [i for i in clean if 0 < len(i) <= FOLLOW_UP_LENGTH_MAX][:FOLLOW_UPS_MAX]


async def complete_once(target: Target, messages: list[dict]) -> str:
    """One short answer without streaming and without thinking."""
    body = {
        "model": await model_name(target),
        "messages": messages,
        "max_tokens": 300,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    async with httpx.AsyncClient(verify=target.verify, timeout=httpx.Timeout(60, connect=10)) as client:
        response = await client.post(target.base_url + "/chat/completions", json=body, headers=target.headers)
    response.raise_for_status()
    return ((response.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""


@router.post("/chats/{chat_id}/follow-ups")
async def follow_ups(
    chat_id: int, body: AiTurnIn, db: Session = Depends(get_db), user: User = Depends(require("reader"))
):
    """Short next requests for the last answer, kept on that message. None while the chat is answering,
    after a question or card, or while a benchmark runs on the same server (the call would change its results)."""
    own_chat(db, chat_id, user)
    target = resolve_target(db, body.endpoint, user)
    rows = await asyncio.to_thread(load_rows, chat_id)
    answer = last_plain_answer(rows)
    if chat_id in ACTIVE or not answer:
        return {"message_id": None, "questions": []}
    if "follow_ups" in answer.data:
        return {"message_id": answer.id, "questions": answer.data["follow_ups"]}
    if await asyncio.to_thread(busy_endpoint_warning, target):
        return {"message_id": answer.id, "questions": []}
    try:
        questions = parse_follow_ups(await complete_once(target, follow_up_request(rows, answer, body.page)))
    except (LlmError, httpx.HTTPError, ValueError):
        return {"message_id": answer.id, "questions": []}
    await asyncio.to_thread(update_message, answer.id, answer.content, {**answer.data, "follow_ups": questions})
    return {"message_id": answer.id, "questions": questions}


def pending_tool(db: Session, chat_id: int, message_id: int, user: User) -> AiMessage:
    own_chat(db, chat_id, user)
    row = db.get(AiMessage, message_id)
    if not row or row.chat_id != chat_id or row.role != "tool" or "proposal" not in row.data:
        raise HTTPException(404, "Proposal not found")
    if row.data.get("state") != "pending":
        raise HTTPException(409, "This proposal was already answered")
    return row


def result_link(proposal: dict, result: Any) -> str | None:
    """Where the card's Open button goes after a Confirm."""
    path, method = proposal["path"], proposal["method"]
    first = result[0] if isinstance(result, list) and result else result
    if path == "/runs" or path.endswith("/run-again") or path.endswith("/start"):
        return f"/runs/{first['id']}" if isinstance(first, dict) and "id" in first else "/runs"
    if path.startswith("/runs/") and method != "DELETE":
        return path.split("/cancel")[0].split("/continue")[0]
    if path.startswith("/schedules"):
        return "/planned"
    for prefix, page in (("/suites", "/suites"), ("/prompt-sets", "/suites"), ("/endpoints", "/endpoints")):
        if path.startswith(prefix):
            return page
    return None


@router.post("/chats/{chat_id}/proposals/{message_id}/confirm")
async def confirm_proposal(
    chat_id: int,
    message_id: int,
    body: ConfirmIn,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require("reader")),
):
    """Run a proposal as the user (the API checks their role), then let the model go on."""
    row = pending_tool(db, chat_id, message_id, user)
    target = resolve_target(db, body.endpoint, user)
    with one_turn(chat_id):
        return await run_proposal(request, user, chat_id, row, body, target)


async def run_proposal(request: Request, user: User, chat_id: int, row: AiMessage, body: ConfirmIn, target: Target):
    proposal = row.data["proposal"]
    request_body = proposal.get("body")
    if isinstance(request_body, dict):
        request_body = dict(request_body)
        if proposal.get("name_field") and body.name:
            request_body[proposal["name_field"]] = body.name
        if proposal.get("api_key_field") and body.api_key:
            request_body["api_key"] = body.api_key
    headers = {k: v for k, v in request.headers.items() if k.lower() in ("cookie", "authorization")}
    app = AppClient(request.app, headers)
    try:
        response = await app.call(proposal["method"], proposal["path"], request_body)
    finally:
        await app.close()
    data = dict(row.data)
    if isinstance(request_body, dict):  # what was sent, with the typed name; the API key is never kept
        data["proposal"] = {**proposal, "body": {k: v for k, v in request_body.items() if k != "api_key"}}
    if response.status_code < 400:
        try:
            result = response.json()
        except ValueError:
            result = {}
        data.update({"state": "done", "result": "ok", "link": result_link(proposal, result)})
        content = (
            f"Done (HTTP {response.status_code}). Result: {as_result(result)[:2000]}\n"
            "Lists read before this change are now out of date: read them again before using them."
        )
    else:
        data.update({"state": "failed", "result": f"HTTP {response.status_code}: {error_text(response)}"})
        content = f"Failed: {data['result']}"
    await asyncio.to_thread(update_message, row.id, content, data)
    # Go on only when no other card of this turn still waits.
    rows = await asyncio.to_thread(load_rows, chat_id)
    waiting = any(r.role == "tool" and r.data.get("state") == "pending" for r in rows)
    if waiting:

        async def nothing():
            yield {"type": "step"}

        return sse(nothing(), chat_id)
    return sse(run_turn(request, user, chat_id, body, target), chat_id)


@router.post("/chats/{chat_id}/proposals/{message_id}/cancel")
def cancel_proposal(
    chat_id: int, message_id: int, db: Session = Depends(get_db), user: User = Depends(require("reader"))
):
    row = pending_tool(db, chat_id, message_id, user)
    update_message(row.id, "The user pressed Cancel.", {**row.data, "state": "cancelled"})
    return {"ok": True}
