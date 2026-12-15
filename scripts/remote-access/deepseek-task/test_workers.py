import asyncio
from types import SimpleNamespace
import unittest

from server import Workers


class Turn:
    def __init__(self, text):
        self.messages = [text]
        self.result = asyncio.get_running_loop().create_future()
        self.interrupted = False

    async def run(self):
        return await self.result

    async def steer(self, text):
        self.messages.append(text)

    async def interrupt(self):
        self.interrupted = True

    def finish(self, state="completed"):
        self.result.set_result(SimpleNamespace(status=SimpleNamespace(value=state), final_response="done"))


class Thread:
    def __init__(self):
        self.turns = []

    async def turn(self, text):
        turn = Turn(text)
        self.turns.append(turn)
        return turn


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.threads = []

        async def start_thread():
            thread = Thread()
            self.threads.append(thread)
            return thread

        self.pool = Workers(start_thread, 4)
        self.addAsyncCleanup(self.pool.close)

    async def call(self, action, task_id=None, text=None, seconds=0):
        return await self.pool.call(action, task_id, text, None, seconds)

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

    async def test_failure_releases_slot_and_is_visible(self):
        ids = [(await self.call("start", text="task"))["task_id"] for _ in range(5)]
        await asyncio.sleep(0)
        self.threads[1].turns[0].result.set_exception(RuntimeError("provider unavailable"))
        result = await self.call("wait", ids[1], seconds=1)
        self.assertEqual((result["state"], result["error"]), ("failed", "provider unavailable"))
        self.assertEqual((await self.call("wait", ids[4]))["state"], "running")
