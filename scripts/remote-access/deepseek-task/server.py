"""Delegate tasks from a Codex session to the homelab model over stdio MCP."""
import asyncio
from contextlib import aclosing
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sys
from time import monotonic
import tomllib
from typing import Literal
from uuid import uuid4

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from openai_codex import ApprovalMode, AsyncCodex, AsyncThread, AsyncTurnHandle, CodexConfig, Sandbox
from openai_codex.generated.v2_all import (
    ItemCompletedNotification, ItemStartedNotification, MessagePhase,
    ThreadTokenUsageUpdatedNotification, TurnCompletedNotification, TurnStatus,
)

SERVER = "homelab-deepseek"
TERMINAL = {"completed", "cancelled", "failed"}
REPORT_INTERVAL = 5
# Codex reports usage, but not the effective limit on each Responses request.
# This comparison uses the default from the homelab LiteLLM budget policy.
DEFAULT_OUTPUT_TOKENS = 65536
WorkerSandbox = Literal["read-only", "workspace-write"]
GUIDANCE = (
    "Carry out the parent's assignment in your assigned working directory. "
    "Keep edits within the assignment and preserve concurrent work. "
    "Use local tools to verify your findings. Return a useful final answer, citing files, "
    "commands or evidence where relevant, and identify anything you could not verify."
)


class TaskInputError(ValueError):
    """A caller error whose message can be returned to the MCP client."""


def task_directory(value, name):
    """Resolve once at start so an alias cannot retarget a queued task."""
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise TaskInputError(f"{name} must be an absolute directory path")
    try:
        path = Path(value).resolve(strict=True)
    except (OSError, ValueError, RuntimeError) as exc:
        raise TaskInputError(f"{name} must be an existing directory") from exc
    if not path.is_dir():
        raise TaskInputError(f"{name} must be an existing directory")
    if (path.parent == path or Path.home().resolve().is_relative_to(path)
            or ".git" in path.parts or path.name in (".codex", ".agents")):
        raise TaskInputError(f"{name} must name a specific working directory outside project metadata")
    return path


def tool_activity(item):
    # Only publish fixed labels. Even parsed command arguments can contain secrets.
    if item.type == "commandExecution":
        labels = {"read": "reading files", "listFiles": "listing files", "search": "searching files"}
        actions = {a.root.type for a in item.command_actions}
        action = actions.pop() if len(actions) == 1 else None
        return labels.get(action, "running a command")
    return {
        "fileChange": "editing files", "imageView": "viewing an image",
        "dynamicToolCall": "using a tool", "mcpToolCall": "using a tool",
        "webSearch": "searching the web",
    }.get(item.type)


@dataclass
class Progress:
    queued_at: float = field(default_factory=lambda: monotonic())
    started_at: float | None = None
    finished_at: float | None = None
    last_event_at: float | None = None
    active: dict[str, str] = field(default_factory=dict)
    completed_calls: int = 0
    last_tool: str | None = None
    writing: bool = False
    last_usage: dict | None = None

    def record_usage(self, usage):
        # A tool continuation starts a new generation with a fresh budget.
        # Thread totals include previous requests and previous turns.
        last = usage.last
        self.last_usage = {
            "input_tokens": last.input_tokens,
            "cached_input_tokens": last.cached_input_tokens,
            "output_tokens": last.output_tokens,
            "reasoning_output_tokens": last.reasoning_output_tokens,
            "model_context_window": usage.model_context_window,
            "default_output_tokens": DEFAULT_OUTPUT_TOKENS,
            "remaining_at_default": max(0, DEFAULT_OUTPUT_TOKENS - last.output_tokens),
        }

    def observe(self, item, completed):
        if item.type == "agentMessage":
            self.writing = not completed
        label = tool_activity(item)
        if label:
            self.last_tool = label
            if completed:
                self.active.pop(item.id, None)
                self.completed_calls += 1
            else:
                self.active[item.id] = label

    def snapshot(self, state):
        now = self.finished_at if self.finished_at is not None else monotonic()
        started = self.started_at if self.started_at is not None else now
        activity = state
        if state == "running":
            if self.active:
                activity = next(reversed(self.active.values()))
            else:
                activity = "writing a response" if self.writing else "working"
        result = {
            "elapsed_seconds": round(now - self.queued_at, 1),
            "queued_seconds": round(started - self.queued_at, 1),
            "last_event_seconds_ago": (
                None if self.last_event_at is None else round(now - self.last_event_at, 1)
            ),
            "activity": activity,
            "tool_calls": self.completed_calls + len(self.active),
            "active_tools": len(self.active) if state not in TERMINAL else 0,
            "last_tool": self.last_tool,
        }
        if self.last_usage is not None:
            result["last_usage"] = self.last_usage
        return result


@dataclass
class Task:
    id: str = field(default_factory=lambda: uuid4().hex)
    state: str = "queued"
    sandbox: WorkerSandbox = "read-only"
    working_directory: Path | None = None
    additional_writable_roots: tuple[Path, ...] = ()
    pending: list[str] = field(default_factory=list)
    thread: AsyncThread | None = None
    turn: AsyncTurnHandle | None = None
    job: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    answer: str | None = None
    error: str | None = None
    progress: Progress = field(default_factory=Progress)

    def snapshot(self):
        result = {
            "task_id": self.id, "state": self.state, "sandbox": self.sandbox,
            "progress": self.progress.snapshot(self.state),
        }
        if self.answer is not None:
            result["answer"] = self.answer
        if self.error is not None:
            result["error"] = self.error
            if "incomplete response" in self.error.lower() and "max_output_tokens" in self.error:
                result["error_code"] = "max_output_tokens"
        return result

    def describe(self):
        p = self.progress.snapshot(self.state)
        activity = p["activity"]
        if activity == "working" and p["last_tool"]:
            activity += f" after {p['last_tool']}"
        age = p["last_event_seconds_ago"]
        event = f", last event {age}s ago" if age is not None else ""
        calls = p["tool_calls"]
        unit = "call" if calls == 1 else "calls"
        usage = p.get("last_usage")
        tokens = f", last reported output {usage['output_tokens']} tokens" if usage else ""
        return f"{self.id[:8]} {activity} ({p['elapsed_seconds']}s, {calls} tool {unit}{event}{tokens})"

    async def consume_turn(self):
        # The SDK routes this stream to one turn. Keep only candidate answers,
        # matching run()'s preference for final_answer over unphased messages.
        final = fallback = None
        async with aclosing(self.turn.stream()) as stream:
            async for event in stream:
                self.progress.last_event_at = monotonic()
                payload = event.payload
                if isinstance(payload, ThreadTokenUsageUpdatedNotification):
                    self.progress.record_usage(payload.token_usage)
                elif isinstance(payload, (ItemStartedNotification, ItemCompletedNotification)):
                    item = payload.item.root
                    completed = isinstance(payload, ItemCompletedNotification)
                    self.progress.observe(item, completed)
                    if completed and item.type == "agentMessage":
                        if item.phase == MessagePhase.final_answer:
                            final = item.text
                        elif item.phase is None:
                            fallback = item.text
                elif isinstance(payload, TurnCompletedNotification):
                    turn = payload.turn
                    if turn.status == TurnStatus.completed:
                        self.answer = final if final is not None else fallback
                        self.state = "completed"
                    elif turn.status == TurnStatus.interrupted:
                        self.state = "cancelled"
                    else:
                        raise RuntimeError(
                            (turn.error and turn.error.message) or f"Turn ended with status {turn.status.value}"
                        )
                    return
        raise RuntimeError("Turn stream ended without a completion event")


class Workers:
    def __init__(self, start_thread, limit):
        self.start_thread = start_thread
        self.limit = limit
        self.slots = asyncio.Semaphore(limit)
        self.tasks = {}

    def enqueue(self, task, text):
        task.pending = [text]
        if task.job is not None:
            task.progress = Progress()
        task.answer = task.error = None
        task.state = "queued"
        task.job = asyncio.create_task(self.run(task))

    async def run(self, task):
        try:
            async with self.slots:
                async with task.lock:
                    task.state = "starting"
                    task.progress.started_at = monotonic()
                    sandbox = Sandbox(task.sandbox)
                    # A worktree may have been removed or replaced between turns.
                    for path in (task.working_directory, *task.additional_writable_roots):
                        if path is not None and (not path.is_dir() or path.resolve(strict=True) != path):
                            raise TaskInputError("A task directory changed or disappeared. Start a new task.")
                    if task.thread is None:
                        task.thread = await self.start_thread(
                            sandbox, task.working_directory, task.additional_writable_roots
                        )
                    task.turn = await task.thread.turn("\n\n".join(task.pending), sandbox=sandbox)
                    task.pending.clear()
                    task.state = "running"
                await task.consume_turn()
        except Exception as exc:
            task.error = str(exc)
            task.state = "failed"
        finally:
            # A cancelled queued job can be replaced before its cleanup runs.
            if task.job is asyncio.current_task() and task.progress.finished_at is None:
                task.progress.finished_at = monotonic()
                task.turn = None

    def lookup(self, task_id):
        if task_id not in self.tasks:
            raise TaskInputError("Unknown task ID for this MCP session")
        return self.tasks[task_id]

    async def wait(self, tasks, seconds, report):
        # One deadline for the entire batch. A disconnected or timed-out waiter
        # must never cancel the worker jobs.
        jobs = {task.job for task in tasks}
        start = monotonic()
        while seconds and all(task.state not in TERMINAL for task in tasks):
            elapsed = monotonic() - start
            if elapsed >= seconds:
                break
            if report:
                await report(elapsed, message=" | ".join(task.describe() for task in tasks))
            remaining = seconds - (monotonic() - start)
            done, _ = await asyncio.wait(
                jobs, timeout=min(REPORT_INTERVAL, remaining) if report else remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if done:
                break

    async def call(self, action, task_id, text, acceptance, wait_seconds, sandbox=None,
                   *, task_ids=None, working_directory=None, additional_writable_roots=None, report=None):
        if not 0 <= wait_seconds <= 30:
            raise TaskInputError("wait_seconds must be between 0 and 30")
        if task_ids is not None and (action != "wait" or task_id is not None):
            raise TaskInputError("Use task_ids only for wait and omit task_id")
        if action != "start" and (working_directory is not None or additional_writable_roots is not None):
            raise TaskInputError("Set working_directory and additional_writable_roots only on start")
        if sandbox is not None and (
            sandbox not in ("read-only", "workspace-write") or action not in ("start", "message")
        ):
            raise TaskInputError("Choose read-only or workspace-write on start or message")
        if action in ("start", "message") and not (text and text.strip()):
            raise TaskInputError(f"{action} requires a nonempty task description")
        if action == "start":
            if task_id:
                raise TaskInputError("start creates a new task ID")
            if additional_writable_roots and sandbox != "workspace-write":
                raise TaskInputError("additional_writable_roots requires sandbox=workspace-write")
            cwd = None if working_directory is None else task_directory(working_directory, "working_directory")
            roots = dict.fromkeys(task_directory(p, "additional_writable_roots")
                                  for p in additional_writable_roots or ())
            roots.pop(cwd, None)
            task = Task(sandbox=sandbox or "read-only", working_directory=cwd,
                        additional_writable_roots=tuple(roots))
            self.tasks[task.id] = task
            if acceptance:
                text += "\n\nAcceptance criteria:\n" + acceptance
            self.enqueue(task, text)
            return task.snapshot()

        if action == "status":
            if task_id is not None:
                raise TaskInputError("status lists active tasks. Use wait with a task_id to poll one task")
            return {
                "max_parallel": self.limit,
                "tasks": [t.snapshot() for t in self.tasks.values() if t.state not in TERMINAL],
            }
        if action == "wait":
            if task_ids is None:
                if not task_id:
                    raise TaskInputError("wait requires task_id or task_ids")
                task = self.lookup(task_id)
                await self.wait([task], wait_seconds, report)
                return task.snapshot()
            if not task_ids or len(set(task_ids)) != len(task_ids):
                raise TaskInputError("task_ids must contain one or more distinct task IDs")
            tasks = [self.lookup(key) for key in task_ids]
            await self.wait(tasks, wait_seconds, report)
            return {
                "tasks": [t.snapshot() for t in tasks],
                "pending_ids": [t.id for t in tasks if t.state not in TERMINAL],
            }

        task = self.lookup(task_id)
        async with task.lock:
            if action == "message":
                if sandbox is not None and sandbox != task.sandbox:
                    if task.state in ("running", "cancelling"):
                        raise TaskInputError("Wait for this turn to finish before changing its sandbox")
                    task.sandbox = sandbox
                if task.state == "queued":
                    task.pending.append(text)
                elif task.state == "running":
                    await task.turn.steer(text)
                elif task.state == "cancelling":
                    raise TaskInputError("Wait for cancellation before sending a follow-up")
                else:
                    self.enqueue(task, text)
            elif action == "cancel":
                if task.state == "queued":
                    task.job.cancel()
                    task.state = "cancelled"
                    task.progress.finished_at = monotonic()
                elif task.state == "running":
                    await task.turn.interrupt()
                    # Completion may arrive before the interrupt acknowledgement.
                    if task.state == "running":
                        task.state = "cancelling"
        return task.snapshot()

    async def close(self):
        jobs = [task.job for task in self.tasks.values() if not task.job.done()]
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)


class Runtime:
    def __init__(self, codex, codex_home, workspace):
        self.codex = codex
        self.codex_home = codex_home
        self.workspace = workspace
        self.client = AsyncCodex(CodexConfig(codex_bin=codex, cwd=str(workspace),
                                             env={"CODEX_HOME": str(codex_home)}))
        self.lock = asyncio.Lock()
        self.configs = {}

    async def worker_config(self, workspace):
        async with self.lock:
            if workspace in self.configs:
                return self.configs[workspace]
            with (self.codex_home / "homelab.config.toml").open("rb") as stream:
                profile = tomllib.load(stream)
            if profile.get("model_provider") != "homelab" or not profile.get("model_providers", {}).get("homelab"):
                raise ValueError("homelab.config.toml must define and select the homelab provider")

            # Named MCP servers can run outside the shell sandbox. Disable the effective
            # project/user servers (including this bridge) before starting any child.
            proc = await asyncio.create_subprocess_exec(
                self.codex, "mcp", "list", "--json", cwd=workspace,
                env=os.environ | {"CODEX_HOME": str(self.codex_home)},
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            output, _ = await proc.communicate()
            if proc.returncode:
                raise RuntimeError("codex mcp list failed in the worker checkout")
            names = {s["name"] for s in json.loads(output)} | {SERVER} | set(profile.get("mcp_servers", {}))
            features = profile.get("features", {}) | dict(
                plugins=False, apps=False, hooks=False, multi_agent=False, multi_agent_v2=False,
            )
            self.configs[workspace] = profile | {
                "features": features, "agents": {"enabled": False}, "web_search": "disabled",
                "mcp_servers": {name: {"enabled": False} for name in names},
            }
            return self.configs[workspace]

    async def start_thread(self, sandbox, working_directory=None, additional_writable_roots=()):
        workspace = working_directory or self.workspace
        config = await self.worker_config(workspace)
        # Roots belong to this thread alone, even for parallel jobs in one checkout.
        policy = config.get("sandbox_workspace_write", {}) | {
            "writable_roots": [str(p) for p in additional_writable_roots],
        }
        return await self.client.thread_start(
            model=config["model"], model_provider="homelab", cwd=str(workspace),
            config=config | {"sandbox_workspace_write": policy},
            ephemeral=True, sandbox=sandbox, approval_mode=ApprovalMode.deny_all,
            developer_instructions=GUIDANCE,
        )


def make_server(pool):
    server = MCPServer(SERVER, log_level="WARNING")

    @server.tool()
    async def deepseek_task(
        ctx: Context,
        action: Literal["start", "wait", "status", "message", "cancel"],
        task: str | None = None, task_id: str | None = None,
        acceptance: str | None = None, wait_seconds: int = 20, sandbox: WorkerSandbox | None = None,
        task_ids: list[str] | None = None,
        working_directory: str | None = None, additional_writable_roots: list[str] | None = None,
    ) -> dict:
        """Delegate general work to a local DeepSeek Codex worker.
        start: write a self-contained task and optional acceptance criteria; returns a task_id immediately.
        Select sandbox="workspace-write" for edits or commands that write files authorized by the parent.
        Starts default to read-only. Follow-ups inherit the selection unless changed between turns.
        On start, working_directory selects an existing absolute checkout or worktree (default here).
        With workspace-write, additional_writable_roots lists other authorized absolute directories.
        Paths stay fixed for follow-ups. Give parallel writers separate worktrees or distinct files.
        status: list active and queued tasks with elapsed time, event age, activity and tool counts.
        wait: pass task_id for one snapshot or task_ids for a batch. wait_seconds is 0 (poll) through 30.
        Batches return tasks in input order when any finishes or the timeout expires.
        For the next wait, pass the returned pending_ids as task_ids until none remain.
        progress.last_usage is the latest SDK report. remaining_at_default assumes the gateway default.
        On error_code=max_output_tokens check for partial edits before retrying smaller steps.
        message: supply task_id and task to steer a running worker or continue its completed thread.
        cancel: supply task_id to remove queued work or interrupt a running turn.
        Check the final state and answer or error before reporting completion to the user.
        """
        try:
            return await pool.call(action, task_id, task, acceptance, wait_seconds, sandbox,
                                   task_ids=task_ids, working_directory=working_directory,
                                   additional_writable_roots=additional_writable_roots, report=ctx.report_progress)
        except TaskInputError as exc:
            raise ToolError(str(exc)) from exc

    return server


async def serve(codex, codex_home, limit):
    runtime = Runtime(codex, codex_home, Path.cwd())
    pool = Workers(runtime.start_thread, limit)
    server = make_server(pool)
    try:
        await server.run_stdio_async()
    finally:
        try:
            await pool.close()
        finally:
            await runtime.client.close()


if __name__ == "__main__":
    settings = tomllib.loads(Path(__file__).with_name("settings.toml").read_text())
    limit = settings["max_parallel"]
    if type(limit) is not int or limit < 1:
        raise ValueError("max_parallel must be a positive integer")
    asyncio.run(serve(settings["codex"], Path(sys.argv[1]), limit))
