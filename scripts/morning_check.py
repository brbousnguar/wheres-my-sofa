#!/usr/bin/env python3
"""The morning check: which open orders will miss the delivery date promised to the customer, and
who should each store call today?

The same job, the same model and the same back-office MCP tools, run two ways:

  tools  Tool by tool (classic tool calling). The model calls the tools itself, and every result
         goes back through the model before the next call.
  code   Code Mode. The model writes a JavaScript program against the same tools. It runs in a Deno
         sandbox that can reach nothing but a local bridge, and the bridge holds the MCP key and
         makes the calls. Only what the program prints goes back to the model.

    BACKOFFICE_MCP_URL=https://<sofa-backoffice-mcp>/mcp BACKOFFICE_MCP_KEY=... OPENROUTER_API_KEY=... \\
      scripts/morning_check.py --mode code

Prints the counters (model calls, tool calls, tokens, cost, time, customer contacts the model read)
and the score against scripts/orderbook-answers.json. --question asks something else instead of the
morning check (not scored). --json writes the whole run. demo/morning.py runs both modes side by side.
"""
import argparse
import datetime as dt
import json
import os
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ANSWERS = HERE / "orderbook-answers.json"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "anthropic/claude-haiku-5.5"
PARALLEL_CALLS = 8          # MCP calls in flight at once, in both modes
SCRIPT_TIMEOUT = 180        # seconds for one sandboxed program
SCRIPT_OUTPUT_CAP = 20000   # characters of a program's output that go back to the model
MAX_MODEL_CALLS = {"tools": 80, "code": 14}
CONTEXT_LIMIT = 190000      # stop before the model's context window is full

# macOS's python.org builds ship without a CA bundle: use the system one unless SSL_CERT_FILE says otherwise.
TLS = ssl.create_default_context(cafile=None if os.environ.get("SSL_CERT_FILE") or not os.path.exists(
    "/etc/ssl/cert.pem") else "/etc/ssl/cert.pem")

# The invented customers' contacts, to count how many of them the model read.
CONTACT = re.compile(r"[\w.+-]+@example\.com|\+33 6 39 98 \d\d \d\d")

MODE_LABEL = {"tools": "Morning check, tool by tool", "code": "Morning check, Code Mode"}


# --------------------------------------------------------------------------------------------- MCP

class ToolError(Exception):
    pass


class Mcp:
    """A minimal MCP client over Streamable HTTP: one session, JSON-RPC posts, safe across threads."""

    def __init__(self, url, key):
        self.url, self.key, self.sid = url, key, None
        self._id, self._lock = 0, threading.Lock()
        self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "morning-check", "version": "1.0"}})
        self._rpc("notifications/initialized", notify=True)

    def _rpc(self, method, params=None, notify=False):
        body = {"jsonrpc": "2.0", "method": method}
        if not notify:
            with self._lock:
                self._id += 1
                body["id"] = self._id
        if params is not None:
            body["params"] = params
        headers = {"accept": "application/json, text/event-stream", "content-type": "application/json",
                   "x-api-key": self.key}
        if self.sid:
            headers["mcp-session-id"] = self.sid
        for attempt in range(3):
            req = urllib.request.Request(self.url, data=json.dumps(body).encode(), headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=60, context=TLS) as resp:
                    self.sid = resp.headers.get("mcp-session-id") or self.sid
                    if notify:
                        return None
                    ctype = resp.headers.get("content-type") or ""
                    raw = resp.read().decode()
                break
            except urllib.error.HTTPError as e:
                if e.code in (429, 502, 503, 504) and attempt < 2:
                    time.sleep(1 + attempt * 2)
                    continue
                raise ToolError(f"MCP server answered {e.code}") from None
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < 2:
                    time.sleep(1 + attempt * 2)
                    continue
                raise ToolError(f"MCP server unreachable: {e}") from None
        if "event-stream" in ctype:
            raw = next((line[5:] for line in raw.splitlines() if line.startswith("data:")), "{}")
        msg = json.loads(raw)
        if "error" in msg:
            raise ToolError(msg["error"].get("message", "MCP error"))
        return msg["result"]

    def tools(self):
        return self._rpc("tools/list", {})["tools"]

    def call(self, name, arguments):
        """Returns (text, is_error)."""
        result = self._rpc("tools/call", {"name": name, "arguments": arguments or {}})
        text = "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
        return text, bool(result.get("isError"))


# --------------------------------------------------------------------------------------------- LLM

def chat(model, messages, tools, key):
    # cache_control: Anthropic's automatic prompt caching, so a long conversation re-reads its
    # earlier turns at the cache price, as any production agent would.
    body = {"model": model, "messages": messages, "tools": tools, "max_tokens": 12000,
            "usage": {"include": True}, "cache_control": {"type": "ephemeral"}}
    # Haiku 5.5 thinks unless told not to, and its thinking eats max_tokens; the larger models
    # refuse thinking off and take a low effort instead.
    body["reasoning"] = {"enabled": False} if "haiku" in model else {"effort": "low"}
    data = json.dumps(body).encode()
    for attempt in range(4):
        req = urllib.request.Request(OPENROUTER_URL, data=data, method="POST", headers={
            "authorization": f"Bearer {key}", "content-type": "application/json",
            "x-title": "Where's my sofa? morning check"})
        try:
            with urllib.request.urlopen(req, timeout=300, context=TLS) as resp:
                out = json.load(resp)
            if out.get("error"):
                raise RuntimeError(out["error"].get("message", "LLM error"))
            return out
        except urllib.error.HTTPError as e:
            detail = e.read().decode()[:400]
            if e.code in (429, 500, 502, 503) and attempt < 3:
                time.sleep(2 + attempt * 4)
                continue
            raise RuntimeError(f"OpenRouter answered {e.code}: {detail}") from None


def usage_cost(usage):
    """What the call cost: the provider's own bill when the key is BYOK, OpenRouter's otherwise."""
    details = usage.get("cost_details") or {}
    if usage.get("is_byok") and details.get("upstream_inference_cost") is not None:
        return float(details["upstream_inference_cost"])
    return float(usage.get("cost") or 0)


# --------------------------------------------------------------------------------------------- prompts

RULES = """The shop's rules:
- A made-to-order piece reaches the customer 7 days after it leaves the workshop (its supplier order's estimatedReadyOn). A piece whose supplier order is at stage DONE is already in our warehouse and is never late.
- An open order is late when, for any made-to-order piece not yet in the warehouse, estimatedReadyOn + 7 days falls after promisedDeliveryOn, the date promised to the customer at the sale. newDeliveryOn is the latest such piece's estimatedReadyOn + 7 days, and daysLate is newDeliveryOn minus promisedDeliveryOn.
- moveDelivery: the order has a BOOKED delivery whose date falls before newDeliveryOn.
- alreadyKnows: the order has an OPEN case in the DELAY category. A CLOSED case, or a case in another category, doesn't count."""

MORNING_JOB = """Your job, in this order:
1. Check every open order and find every late one.
2. Create one call task per late order with create_call_task: priority HIGH when the customer doesn't know yet or the delivery must move, NORMAL otherwise; reason: one line for the advisor (what is late, by how many days, why); message: two or three warm, plain sentences the advisor can say or send, with the new date and the workshop's reason. Write dates in words, like 8 January 2027. Set createdBy to "{label}".
3. Call submit_report once, with every late order. Its summary is words only, without numbers.
Nobody will answer questions: work until the report is submitted."""

QUESTION_JOB = """A store manager asks: "{question}"
Answer it from the shop's data, then call submit_answer once with your answer: short, concrete, with order numbers. Don't create call tasks unless the question asks for them. Nobody will answer questions: work until the answer is submitted."""

CODE_MODE = """You work in Code Mode. You don't call the shop's tools yourself: you write JavaScript (ES2022, top-level await) and run it with run_script. In the program, every tool is an async function on the `tools` object:

{api}

Each returns the tool's answer, parsed from JSON, and throws an Error with the tool's message when the tool fails. The program runs in a sandbox with no files and no network except these tools, for up to {timeout} seconds. Only what it prints with console.log comes back to you, cut at {cap} characters.

Do the fetching, joining and checking inside the program and print only what you need. Run calls in parallel with Promise.all. Don't print whole records, and don't print customers' emails or phone numbers: you don't need them, the call task carries the phone. If you don't know a record's shape, print one first.

Variables don't survive from one program to the next: each run starts from nothing. To reuse data in a later program without fetching it again, save it with `await keep("name", value)` and read it back with `await kept("name")` (null if nothing was kept). What you keep stays in the sandbox and never comes back to you."""


def system_prompt(mode, question, api):
    today = dt.date.today()
    head = (f"You are the morning check for a furniture shop that makes most of its pieces to order in partner "
            f"workshops and sells them through its stores. Today is {today:%A %d %B %Y} ({today.isoformat()}).\n\n{RULES}\n\n")
    job = QUESTION_JOB.format(question=question) if question else MORNING_JOB.format(label=MODE_LABEL[mode])
    if mode == "code":
        return head + CODE_MODE.format(api=api, timeout=SCRIPT_TIMEOUT, cap=SCRIPT_OUTPUT_CAP) + "\n\n" + job
    return head + job


REPORT_TOOL = {"type": "function", "function": {
    "name": "submit_report",
    "description": "Submit the morning check once every open order is checked and every call task created.",
    "parameters": {"type": "object", "properties": {
        "lateOrders": {"type": "array", "items": {"type": "object", "properties": {
            "orderId": {"type": "string"},
            "store": {"type": "string"},
            "advisor": {"type": "string"},
            "daysLate": {"type": "integer"},
            "newDeliveryOn": {"type": "string", "description": "ISO date"},
            "alreadyKnows": {"type": "boolean"},
            "moveDelivery": {"type": "boolean"},
            "reason": {"type": "string", "description": "The workshop's reason, short."}},
            "required": ["orderId", "daysLate", "newDeliveryOn", "alreadyKnows", "moveDelivery"]}},
        "summary": {"type": "string", "description": "Two or three sentences for the store managers: the main causes and what to do first. Write no number at all, no count and no order number: the page counts from lateOrders, and a number written here is often wrong."}},
        "required": ["lateOrders", "summary"]}}}

ANSWER_TOOL = {"type": "function", "function": {
    "name": "submit_answer",
    "description": "Submit the answer to the store manager's question.",
    "parameters": {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}}}

SCRIPT_TOOL = {"type": "function", "function": {
    "name": "run_script",
    "description": "Run a JavaScript program in the sandbox. Its console.log output comes back as the result.",
    "parameters": {"type": "object", "properties": {
        "code": {"type": "string", "description": "The program. Top-level await works."}},
        "required": ["code"]}}}


def js_api(tools):
    """The MCP tools as a JavaScript API, from their own names, descriptions and schemas."""
    lines = []
    for t in tools:
        props = (t.get("inputSchema") or {}).get("properties") or {}
        required = set((t.get("inputSchema") or {}).get("required") or [])
        args = ", ".join(f"{k}{'' if k in required else '?'}: {v.get('type', 'any')}"
                         + (f" ({'|'.join(v['enum'])})" if v.get("enum") else "") for k, v in props.items())
        lines.append(f"await tools.{t['name']}({{ {args} }})\n  {t.get('description', '').strip()}")
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------- the sandbox

PRELUDE = """const __bridge = %s, __run = %s;
async function __call(name, args) {
  const r = await fetch(__bridge, { method: "POST", headers: { "content-type": "application/json", "x-run": __run },
                                    body: JSON.stringify({ name, arguments: args ?? {} }) });
  const j = await r.json();
  if (j.error !== undefined) throw new Error(name + ": " + j.error);
  return j.result;
}
const tools = Object.freeze({ %s });
async function __kept(body) {
  const r = await fetch(__bridge + "kept", { method: "POST", headers: { "content-type": "application/json", "x-run": __run },
                                            body: JSON.stringify(body) });
  return (await r.json()).value;
}
const keep = (name, value) => __kept({ name, value: value === undefined ? null : value }).then(() => undefined);
const kept = (name) => __kept({ name });
"""


class Bridge:
    """The sandbox's only way out: a loopback HTTP server that holds the MCP session (and its key),
    forwards each tool call and counts it. A per-run token keeps other local processes out."""

    def __init__(self, mcp, tool_names, on_call):
        self.mcp, self.names, self.on_call = mcp, set(tool_names), on_call
        self.token = secrets.token_hex(16)
        self.gate = threading.Semaphore(PARALLEL_CALLS)
        self.kept = {}  # what programs keep for the next one, held here and never shown to the model
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                if self.headers.get("x-run") != bridge.token:
                    return self._send(403, {"error": "forbidden"})
                req = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or "{}")
                if self.path == "/kept":
                    if "value" in req:
                        bridge.kept[str(req.get("name"))] = req["value"]
                        return self._send(200, {"value": None})
                    return self._send(200, {"value": bridge.kept.get(str(req.get("name")))})
                name, args = req.get("name"), req.get("arguments") or {}
                if name not in bridge.names:
                    return self._send(200, {"error": f"no tool named {name}"})
                with bridge.gate:
                    try:
                        text, is_error = bridge.mcp.call(name, args)
                    except ToolError as e:
                        text, is_error = str(e), True
                bridge.on_call(name, args, text, is_error)
                if is_error:
                    return self._send(200, {"error": text})
                try:
                    result = json.loads(text)
                except ValueError:
                    result = text
                self._send(200, {"result": result})

            def _send(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        class Server(ThreadingHTTPServer):
            request_queue_size = 512  # a program can open 150 connections at once; the default backlog is 5

        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def run_in_sandbox(code, bridge):
    """Runs one program under Deno with no permission but the bridge's port. Returns (output, ok, seconds)."""
    entries = ", ".join(f'{n}: (a) => __call("{n}", a)' for n in sorted(bridge.names))
    source = PRELUDE % (json.dumps(f"http://127.0.0.1:{bridge.port}/"), json.dumps(bridge.token), entries) + "\n" + code
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="morning-check-") as tmp:
        path = Path(tmp) / "program.mjs"
        path.write_text(source)
        cmd = ["deno", "run", "--quiet", "--no-prompt", "--no-config", "--no-remote", "--no-npm",
               f"--allow-net=127.0.0.1:{bridge.port}", "--v8-flags=--max-old-space-size=256", str(path)]
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": tmp, "DENO_DIR": str(Path(tmp) / ".deno"),
               "NO_COLOR": "1"}
        try:
            proc = subprocess.run(cmd, cwd=tmp, env=env, capture_output=True, text=True, timeout=SCRIPT_TIMEOUT)
            out, err, ok = proc.stdout, proc.stderr, proc.returncode == 0
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            err, ok = f"The program was stopped after {SCRIPT_TIMEOUT} seconds.", False
    seconds = time.monotonic() - started
    if len(out) > SCRIPT_OUTPUT_CAP:
        out = out[:SCRIPT_OUTPUT_CAP] + f"\n[output cut at {SCRIPT_OUTPUT_CAP} characters]"
    if not ok:
        out = (out + "\n" if out else "") + "ERROR: " + err.strip()[-3000:]
    return out or "(the program printed nothing)", ok, seconds


# --------------------------------------------------------------------------------------------- the run

def run(mode, mcp_url, mcp_key, llm_key, model=DEFAULT_MODEL, question=None, emit=None):
    """Runs the job once. emit(event: dict) is called as it goes; the last event has type "done"."""
    emit = emit or (lambda e: None)
    started = time.monotonic()
    stats = {"mode": mode, "model": model, "modelCalls": 0, "toolCalls": 0, "toolCallsByName": {},
             "scriptRuns": 0, "promptTokens": 0, "cachedTokens": 0, "completionTokens": 0, "cost": 0.0, "seconds": 0.0,
             "largestPrompt": 0, "contactsSeen": 0}
    seen_contacts = set()
    tasks = {}
    lock = threading.Lock()

    def tick():
        stats["seconds"] = round(time.monotonic() - started, 1)
        return dict(stats, toolCallsByName=dict(stats["toolCallsByName"]))

    def saw(text):  # everything that goes into the model's context passes here
        found = set(CONTACT.findall(text))
        with lock:
            seen_contacts.update(found)
            stats["contactsSeen"] = len(seen_contacts)

    def on_tool(name, args, text, is_error):
        with lock:
            stats["toolCalls"] += 1
            stats["toolCallsByName"][name] = stats["toolCallsByName"].get(name, 0) + 1
            if name == "create_call_task" and not is_error:
                try:
                    t = json.loads(text)
                    tasks[t["orderId"]] = t
                except (ValueError, KeyError):
                    pass
        emit({"type": "tool", "name": name, "args": args, "ok": not is_error,
              "error": text[:200] if is_error else None, "stats": tick()})

    mcp = Mcp(mcp_url, mcp_key)
    mcp_tools = mcp.tools()
    names = [t["name"] for t in mcp_tools]
    final_tool = ANSWER_TOOL if question else REPORT_TOOL
    final_name = final_tool["function"]["name"]
    bridge = None
    if mode == "code":
        bridge = Bridge(mcp, names, on_tool)
        llm_tools = [SCRIPT_TOOL, final_tool]
    else:
        llm_tools = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                       "parameters": t.get("inputSchema") or {"type": "object"}}}
                     for t in mcp_tools] + [final_tool]

    messages = [{"role": "system", "content": system_prompt(mode, question, js_api(mcp_tools))},
                {"role": "user", "content": question or "Run this morning's check."}]
    emit({"type": "start", "mode": mode, "model": model, "question": question, "stats": tick()})
    result, error, nudges = None, None, 0
    pool = ThreadPoolExecutor(PARALLEL_CALLS)
    try:
        while result is None:
            if stats["modelCalls"] >= MAX_MODEL_CALLS[mode]:
                error = f"Stopped after {stats['modelCalls']} model calls without a final answer."
                break
            t0 = time.monotonic()
            resp = chat(model, messages, llm_tools, llm_key)
            usage = resp.get("usage") or {}
            msg = resp["choices"][0]["message"]
            with lock:
                stats["modelCalls"] += 1
                stats["promptTokens"] += usage.get("prompt_tokens", 0)
                stats["completionTokens"] += usage.get("completion_tokens", 0)
                stats["cachedTokens"] += (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
                stats["largestPrompt"] = max(stats["largestPrompt"], usage.get("prompt_tokens", 0))
                stats["cost"] = round(stats["cost"] + usage_cost(usage), 6)
            emit({"type": "model", "n": stats["modelCalls"], "promptTokens": usage.get("prompt_tokens", 0),
                  "completionTokens": usage.get("completion_tokens", 0), "seconds": round(time.monotonic() - t0, 1),
                  "text": (msg.get("content") or "")[:600], "stats": tick()})
            calls = msg.get("tool_calls") or []
            messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls} if calls
                            else {"role": "assistant", "content": msg.get("content") or "…"})
            if not calls:
                nudges += 1
                if nudges > 2:
                    error = "The model stopped without a final answer."
                    break
                messages.append({"role": "user", "content": f"Keep going until you call {final_name}."})
                continue

            def execute(call):
                name = call["function"]["name"]
                try:
                    args = json.loads(call["function"].get("arguments") or "{}")
                except ValueError:
                    return "The arguments were not valid JSON."
                if name == final_name:
                    return None
                if mode == "code" and name == "run_script":
                    code = args.get("code", "")
                    with lock:
                        stats["scriptRuns"] += 1
                        n = stats["scriptRuns"]
                    emit({"type": "script", "n": n, "code": code, "stats": tick()})
                    out, ok, secs = run_in_sandbox(code, bridge)
                    emit({"type": "script-done", "n": n, "ok": ok, "seconds": round(secs, 1),
                          "output": out[:4000], "stats": tick()})
                    return out
                if mode == "tools" and name in names:
                    try:
                        text, is_error = mcp.call(name, args)
                    except ToolError as e:
                        text, is_error = str(e), True
                    on_tool(name, args, text, is_error)
                    return ("ERROR: " + text) if is_error else text
                return f"No tool named {name}."

            outputs = list(pool.map(execute, calls))
            for call, out in zip(calls, outputs):
                if call["function"]["name"] == final_name:
                    try:
                        result = json.loads(call["function"].get("arguments") or "{}")
                    except ValueError:
                        out = "The arguments were not valid JSON. Submit again."
                    else:
                        out = "Received."
                saw(out)
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": out})
            if stats["largestPrompt"] > CONTEXT_LIMIT:
                error = f"Stopped: the model's context passed {CONTEXT_LIMIT:,} tokens."
                break
    except (RuntimeError, ToolError) as e:
        error = str(e)
    finally:
        pool.shutdown(wait=False)
        if bridge:
            bridge.close()

    final = tick()
    score = None if question or result is None else score_report(result, tasks)
    done = {"type": "done", "mode": mode, "stats": final, "result": result, "tasks": list(tasks.values()),
            "score": score, "error": error}
    emit(done)
    return done


def score_report(report, tasks):
    """Compares a report with the answer key: late orders found, missed, wrongly flagged."""
    key = json.loads(ANSWERS.read_text())
    expected = {a["orderId"]: a for a in key["lateOrders"]}
    found = {str(o.get("orderId", "")).upper(): o for o in report.get("lateOrders", [])}
    hits = sorted(set(found) & set(expected))
    wrong = []
    for oid in hits:
        f, e = found[oid], expected[oid]
        bad = [k for k in ("alreadyKnows", "moveDelivery") if bool(f.get(k)) != e[k]]
        if f.get("daysLate") != e["daysLate"]:
            bad.append("daysLate")
        if bad:
            wrong.append({"orderId": oid, "fields": bad})
    return {"openOrders": key["openOrders"], "expected": len(expected), "found": len(hits),
            "missed": sorted(set(expected) - set(found)), "extra": sorted(set(found) - set(expected)),
            "wrongFields": wrong, "tasksForLateOrders": len(set(tasks) & set(expected))}


# --------------------------------------------------------------------------------------------- CLI

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--mode", choices=["tools", "code"], required=True)
    ap.add_argument("--model", default=os.environ.get("MORNING_MODEL", DEFAULT_MODEL))
    ap.add_argument("--question", help="ask this instead of running the morning check (not scored)")
    ap.add_argument("--json", help="write the whole run to this file")
    ap.add_argument("--quiet", action="store_true", help="only the summary")
    a = ap.parse_args()
    for var in ("BACKOFFICE_MCP_URL", "BACKOFFICE_MCP_KEY", "OPENROUTER_API_KEY"):
        if not os.environ.get(var):
            sys.exit(f"{var} is not set")
    events = []

    def emit(e):
        events.append(e)
        if a.quiet:
            return
        s = e.get("stats", {})
        if e["type"] == "model":
            print(f"  model call {e['n']}: {e['promptTokens']:,} tokens in, {e['completionTokens']:,} out, {e['seconds']} s"
                  f" (tool calls so far {s['toolCalls']})", flush=True)
        elif e["type"] == "script":
            print(f"  program {e['n']}: {len(e['code'])} characters", flush=True)
        elif e["type"] == "script-done":
            print(f"  program {e['n']} {'ran' if e['ok'] else 'FAILED'} in {e['seconds']} s, {s['toolCalls']} tool calls so far", flush=True)

    url = os.environ["BACKOFFICE_MCP_URL"].rstrip("/")
    url = url if url.endswith("/mcp") else url + "/mcp"
    print(f"{MODE_LABEL[a.mode]} with {a.model}", flush=True)
    done = run(a.mode, url, os.environ["BACKOFFICE_MCP_KEY"], os.environ["OPENROUTER_API_KEY"], a.model, a.question, emit)
    s = done["stats"]
    print(f"\nmodel calls {s['modelCalls']}, tool calls {s['toolCalls']} {s['toolCallsByName']}, programs {s['scriptRuns']}")
    print(f"tokens {s['promptTokens']:,} in ({s['cachedTokens']:,} from cache) + {s['completionTokens']:,} out "
          f"(largest prompt {s['largestPrompt']:,}), "
          f"cost ${s['cost']:.4f}, {s['seconds']} s, customer contacts read by the model {s['contactsSeen']}")
    if done["error"]:
        print("ERROR:", done["error"])
    if done["score"]:
        sc = done["score"]
        print(f"late orders found {sc['found']} of {sc['expected']}, missed {sc['missed']}, extra {sc['extra']}, "
              f"wrong fields {sc['wrongFields']}, call tasks for late orders {sc['tasksForLateOrders']}")
    elif done["result"]:
        print("\n" + done["result"].get("answer", json.dumps(done["result"], ensure_ascii=False)))
    if a.json:
        Path(a.json).write_text(json.dumps({"run": done, "events": events}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
