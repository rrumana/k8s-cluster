"""Delegate tasks from a Codex session to the homelab model over stdio MCP."""
import asyncio
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sys
import tomllib
from typing import Literal
from uuid import uuid4

from mcp.server import MCPServer
from openai_codex import ApprovalMode, AsyncCodex, AsyncThread, AsyncTurnHandle, CodexConfig, Sandbox

SERVER = "homelab-deepseek"
WorkerSandbox = Literal["read-only", "workspace-write"]
GUIDANCE = (
    "Carry out the parent's assignment in the shared checkout. "
    "Keep edits within the assignment and preserve concurrent work. "
    "Use local tools to verify your findings. Return a useful final answer, citing files, "
    "commands or evidence where relevant, and identify anything you could not verify."
)


@dataclass
class Task:
    id: str = field(default_factory=lambda: uuid4().hex)
    state: str = "queued"
    sandbox: WorkerSandbox = "read-only"
    pending: list[str] = field(default_factory=list)
    thread: AsyncThread | None = None
    turn: AsyncTurnHandle | None = None
    job: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    answer: str | None = None
    error: str | None = None

    def snapshot(self):
        result = {"task_id": self.id, "state": self.state, "sandbox": self.sandbox}
        if self.answer is not None:
            result["answer"] = self.answer
        if self.error is not None:
            result["error"] = self.error
        return result


class Workers:
    def __init__(self, start_thread, limit):
        self.start_thread = start_thread
        self.slots = asyncio.Semaphore(limit)
        self.tasks = {}

    def enqueue(self, task, text):
        task.pending = [text]
        task.answer = task.error = None
        task.state = "queued"
        task.job = asyncio.create_task(self.run(task))

    async def run(self, task):
        try:
            async with self.slots:
                async with task.lock:
                    task.state = "starting"
                    sandbox = Sandbox(task.sandbox)
                    if task.thread is None:
                        task.thread = await self.start_thread(sandbox)
                    task.turn = await task.thread.turn("\n\n".join(task.pending), sandbox=sandbox)
                    task.pending.clear()
                    task.state = "running"
                result = await task.turn.run()
                if result.status.value == "completed":
                    task.state = "completed"
                    task.answer = result.final_response
                elif result.status.value == "interrupted":
                    task.state = "cancelled"
                else:
                    raise RuntimeError(f"Turn ended with status {result.status.value}")
        except Exception as exc:
            task.error = str(exc)
            task.state = "failed"
        finally:
            task.turn = None

    async def call(self, action, task_id, text, acceptance, wait_seconds, sandbox=None):
        if sandbox is not None and (
            sandbox not in ("read-only", "workspace-write") or action not in ("start", "message")
        ):
            raise ValueError("Choose read-only or workspace-write on start or message")
        if action in ("start", "message") and not (text and text.strip()):
            raise ValueError(f"{action} requires a nonempty task description")
        if action == "start":
            if task_id:
                raise ValueError("start creates a new task ID")
            task = Task(sandbox=sandbox or "read-only")
            self.tasks[task.id] = task
            if acceptance:
                text += "\n\nAcceptance criteria:\n" + acceptance
            self.enqueue(task, text)
            return task.snapshot()

        if task_id not in self.tasks:
            raise ValueError("Unknown task ID for this MCP session")
        task = self.tasks[task_id]
        if action == "wait":
            # Timing out or cancelling this MCP request leaves the child's turn running.
            await asyncio.wait({task.job}, timeout=wait_seconds)
        else:
            async with task.lock:
                if action == "message":
                    if sandbox is not None and sandbox != task.sandbox:
                        if task.state in ("running", "cancelling"):
                            raise ValueError("Wait for this turn to finish before changing its sandbox")
                        task.sandbox = sandbox
                    if task.state == "queued":
                        task.pending.append(text)
                    elif task.state == "running":
                        await task.turn.steer(text)
                    elif task.state == "cancelling":
                        raise ValueError("Wait for cancellation before sending a follow-up")
                    else:
                        self.enqueue(task, text)
                elif action == "cancel":
                    if task.state == "queued":
                        task.job.cancel()
                        task.state = "cancelled"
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
        self.config = None

    async def worker_config(self):
        async with self.lock:
            if self.config is not None:
                return self.config
            with (self.codex_home / "homelab.config.toml").open("rb") as stream:
                profile = tomllib.load(stream)
            if profile.get("model_provider") != "homelab" or not profile.get("model_providers", {}).get("homelab"):
                raise ValueError("homelab.config.toml must define and select the homelab provider")

            # Named MCP servers can run outside the shell sandbox. Disable the effective
            # project/user servers (including this bridge) before starting any child.
            proc = await asyncio.create_subprocess_exec(
                self.codex, "mcp", "list", "--json", cwd=self.workspace,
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
            self.config = profile | {
                "features": features, "agents": {"enabled": False}, "web_search": "disabled",
                "mcp_servers": {name: {"enabled": False} for name in names},
            }
            return self.config

    async def start_thread(self, sandbox):
        config = await self.worker_config()
        return await self.client.thread_start(
            model=config["model"], model_provider="homelab", config=config, cwd=str(self.workspace),
            ephemeral=True, sandbox=sandbox, approval_mode=ApprovalMode.deny_all,
            developer_instructions=GUIDANCE,
        )


async def serve(codex, codex_home, limit):
    runtime = Runtime(codex, codex_home, Path.cwd())
    pool = Workers(runtime.start_thread, limit)
    server = MCPServer(SERVER, log_level="WARNING")

    @server.tool()
    async def deepseek_task(
        action: Literal["start", "wait", "message", "cancel"],
        task: str | None = None, task_id: str | None = None,
        acceptance: str | None = None, wait_seconds: int = 20, sandbox: WorkerSandbox | None = None,
    ) -> dict:
        """Delegate general work in this checkout to a local DeepSeek Codex worker.
        start: write a self-contained task and optional acceptance criteria; returns a task_id immediately.
        Select sandbox="workspace-write" for edits or commands that write files authorized by the parent.
        Starts default to read-only. Follow-ups inherit the selection unless changed between turns.
        Parallel workers share the checkout; give writers distinct files.
        wait: supply task_id; wait_seconds is 0 (poll) through 30; repeat until terminal.
        message: supply task_id and task to steer a running worker or continue its completed thread.
        cancel: supply task_id to remove queued work or interrupt a running turn.
        Check the final state and answer or error before reporting completion to the user.
        """
        if not 0 <= wait_seconds <= 30:
            raise ValueError("wait_seconds must be between 0 and 30")
        return await pool.call(action, task_id, task, acceptance, wait_seconds, sandbox)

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
