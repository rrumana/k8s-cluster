import asyncio
import hashlib
import io
import json
from pathlib import Path
import runpy
import tempfile
import tomllib
import unittest
from unittest.mock import AsyncMock, patch

from mcp.client import Client
from openai_codex import ApprovalMode, Sandbox
from openai_codex.models import (
    ItemCompletedNotification, ItemStartedNotification, Notification,
    ReasoningTextDeltaNotification, ThreadTokenUsageUpdatedNotification, TurnCompletedNotification,
)

from install import install_profile
from server import DEFAULT_OUTPUT_TOKENS, Runtime, TaskInputError, Workers, make_server


class ProfileTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(directory)
        self.profile = self.home / "homelab.config.toml"
        self.catalog = self.home / "homelab.models.json"
        self.fetch = self.enterContext(patch("install.urllib.request.urlopen"))
        self.fetch.return_value = io.BytesIO(b"fixture")
        self.enterContext(patch("install.PROMPT_SHA256", hashlib.sha256(b"fixture").hexdigest()))

    def test_install_and_repeat(self):
        install_profile(self.home)
        install_profile(self.home)
        self.fetch.assert_called_once()
        profile = tomllib.loads(self.profile.read_text())
        self.assertEqual(Path(profile["model_catalog_json"]), self.catalog)
        model, = json.loads(self.catalog.read_text())["models"]
        self.assertEqual(model["slug"], profile["model"])
        self.assertEqual(model["base_instructions"], "fixture")
        self.assertEqual(model["context_window"], profile["model_context_window"])
        self.assertEqual(model["max_context_window"], 600000)
        self.assertEqual(model["context_window"] * model["effective_context_window_percent"] // 100, 570000)
        self.assertEqual(model["auto_compact_token_limit"], 400000)
        self.assertEqual(profile["model_auto_compact_token_limit"], 400000)
        self.assertFalse((self.home / "config.toml").exists())

    def test_stock_upgrade_preserves_project_trust(self):
        source = Path(__file__).resolve().parents[1] / self.profile.name
        previous = source.read_text().replace(
            'model_context_window = 600000\nmodel_auto_compact_token_limit = 400000\n'
            'model_catalog_json = "homelab.models.json"', 'model_context_window = 1048576'
        )
        self.profile.write_text(previous + '\n[projects."/example"]\ntrust_level = "trusted"\n')
        install_profile(self.home)
        settings = tomllib.loads(self.profile.read_text())
        self.assertEqual(settings["projects"]["/example"]["trust_level"], "trusted")
        self.assertEqual(settings["model_auto_compact_token_limit"], 400000)

    def test_preserve_custom_profile(self):
        custom = 'model_provider = "homelab"\nmodel_context_window = 200000\n'
        self.profile.write_text(custom)
        install_profile(self.home)
        self.fetch.assert_not_called()
        self.assertEqual(self.profile.read_text(), custom)
        self.assertFalse(self.catalog.exists())

    def test_reject_unverified_instructions(self):
        self.fetch.return_value = io.BytesIO(b"wrong")
        with self.assertRaisesRegex(ValueError, "checksum"):
            install_profile(self.home)
        self.assertFalse(self.profile.exists())
        self.assertFalse(self.catalog.exists())


COMMAND = {
    "type": "commandExecution", "id": "command", "status": "inProgress",
    "command": "private command", "cwd": "/private/path",
    "commandActions": [{"type": "search", "command": "private command", "query": "private query"}],
}


class Turn:
    def __init__(self, text):
        self.messages = [text]
        self.events = asyncio.Queue()
        self.closed = False
        self.interrupted = False

    async def stream(self):
        try:
            while (event := await self.events.get()) is not None:
                if isinstance(event, Exception):
                    raise event
                yield event
        finally:
            self.closed = True

    def item(self, item, completed=False):
        fields = dict(thread_id="thread", turn_id="turn", item=item)
        if completed:
            event = Notification("item/completed", ItemCompletedNotification(**fields, completed_at_ms=1))
        else:
            event = Notification("item/started", ItemStartedNotification(**fields, started_at_ms=0))
        self.events.put_nowait(event)

    def message(self, text, phase=None):
        self.item(dict(type="agentMessage", id="message", text=text, phase=phase), completed=True)

    def usage(self, output):
        last = dict(inputTokens=150, cachedInputTokens=80, outputTokens=output,
                    reasoningOutputTokens=10, totalTokens=150 + output)
        self.events.put_nowait(Notification("thread/tokenUsage/updated", ThreadTokenUsageUpdatedNotification(
            thread_id="thread", turn_id="turn", token_usage=dict(
                last=last, total=dict(last, outputTokens=200000, totalTokens=200150),
                modelContextWindow=570000,
            ),
        )))

    async def steer(self, text):
        self.messages.append(text)

    async def interrupt(self):
        self.interrupted = True

    def finish(self, state="completed", answer="done", error=None):
        if state == "completed" and answer is not None:
            self.message(answer, "final_answer")
        self.events.put_nowait(Notification("turn/completed", TurnCompletedNotification(
            thread_id="thread", turn=dict(id="turn", items=[], status=state, error=error),
        )))


class Thread:
    def __init__(self):
        self.turns = []

    async def turn(self, text, *, sandbox):
        turn = Turn(text)
        turn.sandbox = sandbox
        self.turns.append(turn)
        return turn


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def test_estimate_matches_gateway_responses_default(self):
        root = Path(__file__).resolve().parents[3]
        policy = runpy.run_path(str(root / 'cluster/apps/ai/llm-gateway/budget_rules.py'))
        request = policy["apply_budget"]({"model": policy["MODEL"]}, call_type="aresponses")
        self.assertEqual(DEFAULT_OUTPUT_TOKENS, request["max_output_tokens"])

    async def asyncSetUp(self):
        self.threads = []

        async def start_thread(sandbox, working_directory, additional_writable_roots):
            thread = Thread()
            thread.initial_sandbox = sandbox
            thread.cwd = working_directory
            thread.roots = additional_writable_roots
            self.threads.append(thread)
            return thread

        self.pool = Workers(start_thread, 4)
        self.addAsyncCleanup(self.pool.close)

    async def call(self, action, task_id=None, text=None, seconds=0, sandbox=None, **kwargs):
        return await self.pool.call(action, task_id, text, None, seconds, sandbox, **kwargs)

    async def test_four_active_fifo_overflow_and_cancellation(self):
        ids = [(await self.call("start", text=f"task {i}"))["task_id"] for i in range(7)]
        await asyncio.sleep(0)
        self.assertEqual(len(self.threads), 4)
        self.assertEqual((await self.call("wait", ids[4]))["state"], "queued")
        await self.call("message", ids[4], "extra context")
        await self.call("cancel", ids[5])
        self.assertEqual((await self.call("wait", ids[5]))["state"], "cancelled")
        self.assertEqual((await self.call("cancel", ids[0]))["state"], "cancelling")
        self.assertTrue(self.threads[0].turns[0].interrupted)
        self.assertEqual(len(self.threads), 4)
        self.threads[0].turns[0].finish("interrupted")
        self.assertEqual((await self.call("wait", ids[0], seconds=1))["state"], "cancelled")
        self.assertEqual(self.threads[4].turns[0].messages, ["task 4\n\nextra context"])
        self.assertEqual((await self.call("wait", ids[6]))["state"], "queued")

    async def test_steer_and_followup_share_thread(self):
        key = (await self.call("start", text="initial"))["task_id"]
        await asyncio.sleep(0)
        await self.call("message", key, "look here too")
        self.assertEqual(self.threads[0].turns[0].messages, ["initial", "look here too"])
        self.threads[0].turns[0].finish()
        self.assertEqual((await self.call("wait", key, seconds=1))["answer"], "done")
        await self.call("message", key, "follow up")
        await asyncio.sleep(0)
        self.assertEqual(len(self.threads), 1)
        self.assertEqual(self.threads[0].turns[1].messages, ["follow up"])

    async def test_parent_selects_sandbox_for_each_worker_and_followup(self):
        first = (await self.call("start", text="inspect"))["task_id"]
        second = (await self.call("start", text="edit", sandbox="workspace-write"))["task_id"]
        await asyncio.sleep(0)
        reader, writer = self.threads
        self.assertEqual(reader.initial_sandbox, Sandbox.read_only)
        self.assertEqual(writer.initial_sandbox, Sandbox.workspace_write)
        self.assertEqual(reader.turns[0].sandbox, Sandbox.read_only)
        self.assertEqual(writer.turns[0].sandbox, Sandbox.workspace_write)
        with self.assertRaisesRegex(ValueError, "finish"):
            await self.call("message", first, "now edit", sandbox="workspace-write")
        for thread in self.threads:
            thread.turns[0].finish()
        for key in (first, second):
            await self.call("wait", key, seconds=1)
        await self.call("message", first, "implement", sandbox="workspace-write")
        await self.call("message", second, "continue")
        await asyncio.sleep(0)
        self.assertEqual(reader.turns[1].sandbox, Sandbox.workspace_write)
        self.assertEqual(writer.turns[1].sandbox, Sandbox.workspace_write)
        with self.assertRaises(ValueError):
            await self.call("start", text="invalid", sandbox="full-access")

    async def test_mcp_worktree_scope_is_fixed_across_turns(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        checkout, extra, alias = base / "worktree", base / "extra dir", base / "alias"
        checkout.mkdir()
        extra.mkdir()
        alias.symlink_to(extra, target_is_directory=True)
        async with Client(make_server(self.pool)) as client:
            result = await client.call_tool("deepseek_task", {
                "action": "start", "task": "edit", "sandbox": "workspace-write",
                "working_directory": str(checkout),
                "additional_writable_roots": [str(alias), str(extra), str(checkout)],
            })
            self.assertFalse(result.is_error)
            key = json.loads(result.content[0].text)["task_id"]
            await asyncio.sleep(0)
            thread, = self.threads
            self.assertEqual((thread.cwd, thread.roots), (checkout, (extra,)))
            thread.turns[0].finish()
            await self.call("wait", key, seconds=1)
            for change in ({"working_directory": str(base)}, {"additional_writable_roots": [str(base)]}):
                result = await client.call_tool("deepseek_task", {
                    "action": "message", "task_id": key, "task": "redirect", **change,
                })
                self.assertTrue(result.is_error)
                self.assertIn("only on start", result.content[0].text)
            await self.call("message", key, "review", sandbox="read-only")
            await asyncio.sleep(0)
            self.assertEqual(thread.turns[-1].sandbox, Sandbox.read_only)
            self.assertEqual(len(self.threads), 1)

    async def test_invalid_directories_fail_before_enqueue(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (base / ".git").mkdir()
        (base / "file").touch()
        (base / "link").symlink_to("/", target_is_directory=True)
        for bad in ("", ".", "relative", "/", str(Path.home()), str(base / "link"), str(base / ".git"),
                    str(base / "missing"), str(base / "file"), "/bad\x00path"):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(TaskInputError, "working_directory"):
                    await self.call("start", text="task", working_directory=bad)
                with self.assertRaisesRegex(TaskInputError, "additional_writable_roots"):
                    await self.call("start", text="task", sandbox="workspace-write",
                                    additional_writable_roots=[str(base), bad])
        with self.assertRaisesRegex(TaskInputError, "workspace-write"):
            await self.call("start", text="task", additional_writable_roots=[str(base)])
        self.assertFalse(self.pool.tasks)

    async def test_queued_directory_replaced_with_symlink_fails_closed(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        checkout = base / "worktree"
        checkout.mkdir()
        key = (await self.call("start", text="edit", sandbox="workspace-write",
                               working_directory=str(checkout)))["task_id"]
        checkout.rmdir()
        checkout.symlink_to(base, target_is_directory=True)
        result = await self.call("wait", key, seconds=1)
        self.assertEqual(result["state"], "failed")
        self.assertIn("directory changed", result["error"])
        self.assertFalse(self.threads)

    async def test_runtime_isolates_roots_and_discovers_servers_in_each_checkout(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        primary, worktree, extra = home / "primary", home / "worktree", home / "extra"
        for path in (primary, worktree, extra):
            path.mkdir()
        (home / "homelab.config.toml").write_text(
            'model = "test"\nmodel_provider = "homelab"\n[model_providers.homelab]\nname = "test"\n'
        )
        with patch("server.AsyncCodex") as codex, patch("server.asyncio.create_subprocess_exec") as discover:
            start = codex.return_value.thread_start = AsyncMock()
            discover.return_value.returncode = 0
            discover.return_value.communicate = AsyncMock(return_value=(b'[{"name":"local"}]', None))
            runtime = Runtime("codex", home, primary)
            await asyncio.gather(
                runtime.start_thread(Sandbox.workspace_write, worktree, (extra,)),
                runtime.start_thread(Sandbox.workspace_write, worktree),
                runtime.start_thread(Sandbox.read_only),
            )
            self.assertEqual({c.kwargs["cwd"] for c in discover.await_args_list}, {primary, worktree})
            calls = [c.kwargs for c in start.await_args_list]
            self.assertEqual([c["cwd"] for c in calls], [str(worktree), str(worktree), str(primary)])
            self.assertEqual([c["config"]["sandbox_workspace_write"]["writable_roots"] for c in calls],
                             [[str(extra)], [], []])
            for call in calls:
                self.assertFalse(call["config"]["mcp_servers"]["local"]["enabled"])
                self.assertEqual(call["approval_mode"], ApprovalMode.deny_all)

    async def test_failure_releases_slot_and_is_visible(self):
        ids = [(await self.call("start", text="task"))["task_id"] for _ in range(5)]
        await asyncio.sleep(0)
        self.threads[1].turns[0].events.put_nowait(RuntimeError("provider unavailable"))
        result = await self.call("wait", ids[1], seconds=1)
        self.assertEqual((result["state"], result["error"]), ("failed", "provider unavailable"))
        self.assertEqual((await self.call("wait", ids[4]))["state"], "running")

    async def test_live_progress_is_private_and_resets_on_followup(self):
        with patch("server.monotonic", return_value=10) as now:
            key = (await self.call("start", text="private task"))["task_id"]
            now.return_value = 12
            await asyncio.sleep(0)
            turn = self.threads[0].turns[0]
            turn.item(COMMAND)
            await asyncio.sleep(0)
            now.return_value = 15
            snapshot = await self.call("wait", key)
            self.assertEqual(snapshot["progress"], {
                "elapsed_seconds": 5, "queued_seconds": 2, "last_event_seconds_ago": 3,
                "tool_calls": 1, "active_tools": 1, "activity": "searching files",
                "last_tool": "searching files",
            })
            turn.item(dict(type="fileChange", id="patch", changes=[], status="inProgress"))
            turn.item(dict(COMMAND, status="completed", aggregatedOutput="private output"), completed=True)
            turn.message("private commentary", "commentary")
            turn.events.put_nowait(Notification("item/reasoning/textDelta", ReasoningTextDeltaNotification(
                thread_id="thread", turn_id="turn", item_id="reasoning", content_index=0, delta="private delta",
            )))
            await asyncio.sleep(0)
            now.return_value = 16
            status = await self.call("status")
            self.assertNotIn("private", json.dumps([snapshot, status]))
            progress = status["tasks"][0]["progress"]
            self.assertEqual(progress["activity"], "editing files")
            self.assertEqual((progress["tool_calls"], progress["active_tools"]), (2, 1))
            self.assertEqual(progress["last_event_seconds_ago"], 1)
            turn.item(dict(type="fileChange", id="patch", changes=[], status="completed"), completed=True)
            turn.finish()
            result = await self.call("wait", key, seconds=1)
            self.assertTrue(turn.closed)
            self.assertEqual(result["progress"]["tool_calls"], 2)
            self.assertEqual(result["progress"]["active_tools"], 0)
            now.return_value = 40
            self.assertEqual(await self.call("wait", key), result)
            self.assertEqual((await self.call("status"))["tasks"], [])
            followup = await self.call("message", key, "next")
            self.assertNotIn("answer", followup)
            self.assertEqual(followup["progress"]["tool_calls"], 0)
            self.assertEqual(followup["progress"]["elapsed_seconds"], 0)
            self.assertIsNone(followup["progress"]["last_event_seconds_ago"])

    async def test_usage_tracks_last_generation_and_resets_for_new_turn(self):
        key = (await self.call("start", text="task"))["task_id"]
        await asyncio.sleep(0)
        turn = self.threads[0].turns[0]
        turn.usage(33000)
        await asyncio.sleep(0)
        p = (await self.call("wait", key))["progress"]
        self.assertEqual(p["last_usage"], {
            "input_tokens": 150, "cached_input_tokens": 80, "output_tokens": 33000,
            "reasoning_output_tokens": 10, "model_context_window": 570000,
            "default_output_tokens": 65536, "remaining_at_default": 32536,
        })
        self.assertIn("33000 tokens", self.pool.tasks[key].describe())
        turn.usage(42)
        turn.finish()
        result = await self.call("wait", key, seconds=1)
        self.assertEqual(result["progress"]["last_usage"]["remaining_at_default"], 65494)
        self.assertNotIn("last_usage", (await self.call("message", key, "continue"))["progress"])

    async def test_incomplete_output_is_distinct_from_a_rejected_parameter(self):
        for message, expected in [
            ("Incomplete response returned, reason: max_output_tokens", "max_output_tokens"),
            ("Invalid parameter max_output_tokens", None),
        ]:
            key = (await self.call("start", text="task"))["task_id"]
            await asyncio.sleep(0)
            turn = self.threads[-1].turns[0]
            turn.message("partial")
            turn.finish("failed", error={"message": message})
            result = await self.call("wait", key, seconds=1)
            self.assertEqual(result["state"], "failed")
            self.assertEqual(result.get("error_code"), expected)
            self.assertNotIn("answer", result)

    async def test_answer_selection_failures_and_truncated_stream(self):
        for messages, expected in [
            ([("first", None), ("second", None)], "second"),
            ([("final", "final_answer"), ("fallback", None)], "final"),
            ([("comment", "commentary"), ("partial", "partial_answer")], None),
        ]:
            key = (await self.call("start", text="task"))["task_id"]
            await asyncio.sleep(0)
            turn = self.threads[-1].turns[0]
            for message in messages:
                turn.message(*message)
            turn.finish(answer=None)
            result = await self.call("wait", key, seconds=1)
            self.assertEqual(result["state"], "completed")
            self.assertEqual(result.get("answer"), expected)
        for error in ("service unavailable", "without a completion"):
            key = (await self.call("start", text="task"))["task_id"]
            await asyncio.sleep(0)
            turn = self.threads[-1].turns[0]
            turn.message("unconfirmed answer")
            if error == "service unavailable":
                turn.finish("failed", error={"message": error})
            else:
                turn.events.put_nowait(None)
            result = await self.call("wait", key, seconds=1)
            self.assertEqual(result["state"], "failed")
            self.assertIn(error, result["error"])
            self.assertNotIn("answer", result)

    async def test_batch_returns_on_first_completion_and_keeps_input_order(self):
        ids = [(await self.call("start", text="task"))["task_id"] for _ in range(5)]
        await asyncio.sleep(0)
        status = await self.call("status")
        self.assertEqual(status["max_parallel"], 4)
        self.assertEqual(status["tasks"][-1]["state"], "queued")
        order = ids[::-1]
        self.assertEqual((await self.call("wait", task_ids=order))["pending_ids"], order)
        wait = asyncio.create_task(self.call("wait", seconds=30, task_ids=order))
        await asyncio.sleep(0)
        self.threads[1].turns[0].finish()
        batch = await asyncio.wait_for(wait, 1)
        self.assertEqual([t["task_id"] for t in batch["tasks"]], order)
        self.assertEqual(batch["tasks"][3]["answer"], "done")
        self.assertEqual(batch["pending_ids"], [key for key in order if key != ids[1]])
        self.assertEqual((await self.call("wait", ids[4]))["state"], "running")
        await asyncio.wait_for(self.call("wait", task_ids=order, seconds=30), 1)

    async def test_batch_timeout_and_waiter_cancellation_do_not_cancel_workers(self):
        ids = [(await self.call("start", text="task"))["task_id"] for _ in range(2)]
        batch = await self.call("wait", task_ids=ids, seconds=0.01)
        self.assertEqual(batch["pending_ids"], ids)
        wait = asyncio.create_task(self.call("wait", task_ids=ids, seconds=30))
        await asyncio.sleep(0)
        wait.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await wait
        await self.call("cancel", ids[0])
        self.threads[0].turns[0].finish("interrupted")
        self.threads[1].turns[0].finish("failed", error={"message": "failed"})
        await asyncio.sleep(0)
        batch = await self.call("wait", task_ids=ids)
        self.assertEqual([t["state"] for t in batch["tasks"]], ["cancelled", "failed"])
        self.assertEqual(batch["pending_ids"], [])

    async def test_invalid_wait_arguments(self):
        key = (await self.call("start", text="task"))["task_id"]
        for args in (dict(task_ids=[]), dict(task_ids=[key, key]), dict(task_ids=[key, "bad"]),
                     dict(task_ids=[key], task_id=key), dict(task_id=key, seconds=31)):
            with self.assertRaises(ValueError):
                await self.call("wait", **args)
        with self.assertRaises(ValueError):
            await self.call("cancel", task_ids=[key])

    async def test_mcp_explains_invalid_batches(self):
        async with Client(make_server(self.pool)) as client:
            result = await client.call_tool("deepseek_task", {"action": "wait", "task_ids": []})
            self.assertTrue(result.is_error)
            self.assertIn("one or more distinct task IDs", result.content[0].text)

    async def test_cancelled_queue_timer_does_not_affect_immediate_followup(self):
        with patch("server.monotonic", return_value=10) as now:
            ids = [(await self.call("start", text="task"))["task_id"] for _ in range(5)]
            await asyncio.sleep(0)
            now.return_value = 12
            cancelled = await self.call("cancel", ids[4])
            self.assertEqual(cancelled["progress"]["queued_seconds"], 2)
            await self.call("message", ids[4], "next")
            await asyncio.sleep(0)
            now.return_value = 15
            snapshot = await self.call("wait", ids[4])
            self.assertEqual(snapshot["state"], "queued")
            self.assertEqual(snapshot["progress"]["queued_seconds"], 3)

    async def test_mcp_progress_notifications_and_batch_result(self):
        updates = []

        async def progress(value, total, message):
            updates.append((value, message))
            if len(updates) == 2:
                self.threads[0].turns[0].finish()

        async with Client(make_server(self.pool)) as client:
            result = await client.call_tool("deepseek_task", {"action": "start", "task": "private task"})
            key = json.loads(result.content[0].text)["task_id"]
            await asyncio.sleep(0)
            self.threads[0].turns[0].item(COMMAND)
            with patch("server.REPORT_INTERVAL", 0.01):
                result = await client.call_tool("deepseek_task", {
                    "action": "wait", "task_ids": [key], "wait_seconds": 1,
                }, progress_callback=progress)
            self.assertGreaterEqual(len(updates), 2)
            self.assertGreater(updates[1][0], updates[0][0])
            self.assertIn("searching files", updates[1][1])
            self.assertNotIn("private", str(updates))
            batch = json.loads(result.content[0].text)
            self.assertEqual(batch["pending_ids"], [])
            self.assertEqual(batch["tasks"][0]["answer"], "done")
