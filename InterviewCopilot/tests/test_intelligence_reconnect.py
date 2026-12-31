"""Offline checks for reconnecting before a DeepSeek answer request is sent."""
import asyncio
import unittest
from unittest.mock import patch

import httpx

from interview_copilot import intelligence as ai


SECRETS = {"deepseek_key": "offline-placeholder-not-for-logs"}
MESSAGES = [{"role": "user", "content": "测试问题"}]
HEADERS = {"content-type": "text/event-stream"}
FIRST = b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'
LAST = b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


class ReconnectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requests = []
        self.results = []

        async def handle(request):
            self.requests.append(request)
            result = self.results.pop(0)
            if isinstance(result, Exception):
                raise result
            if callable(result):
                return await result(request)
            return result

        client = httpx.AsyncClient
        self.enterContext(patch.object(ai.httpx, "AsyncClient", side_effect=lambda **kw:
                          client(transport=httpx.MockTransport(handle), **kw)))

    async def collect(self):
        return [s async for s in ai.stream_answer({}, SECRETS, MESSAGES)]

    async def test_pre_send_connect_failure_retries_once_with_identical_payload(self):
        for failure in (httpx.ConnectError, httpx.ConnectTimeout):
            with self.subTest(failure=failure):
                self.requests.clear()
                self.results = [failure("unreachable"), httpx.Response(200, headers=HEADERS, content=FIRST + LAST)]
                self.assertEqual(await self.collect(), ["OK"])
                first, second = self.requests
                self.assertEqual(first.content, second.content)
                self.assertEqual(str(second.url), ai.DEEPSEEK_URL)
                self.assertEqual(second.headers["Authorization"], "Bearer " + SECRETS["deepseek_key"])

    async def test_second_failure_is_sanitized_and_final(self):
        self.results = [httpx.ConnectError(SECRETS["deepseek_key"]) for _ in range(2)]
        with self.assertRaisesRegex(ai.IntelligenceError, "无法连接") as caught:
            await self.collect()
        self.assertNotIn(SECRETS["deepseek_key"], str(caught.exception))
        self.assertEqual(len(self.requests), 2)

    async def test_connection_button_never_retries(self):
        self.results = [httpx.ConnectTimeout("timeout")]
        with self.assertRaisesRegex(ai.IntelligenceError, "超时"):
            await ai.test_connection({}, SECRETS)
        self.assertEqual(len(self.requests), 1)

    async def test_http_and_non_connect_errors_are_final(self):
        for failure in (httpx.Response(503), httpx.Response(429), httpx.WriteError("broken"),
                        httpx.WriteTimeout("timeout"), httpx.ReadTimeout("timeout"),
                        httpx.ReadError("broken"), httpx.RemoteProtocolError("bad response")):
            with self.subTest(failure=failure):
                self.requests.clear()
                self.results = [failure]
                with self.assertRaises(ai.IntelligenceError):
                    await self.collect()
                self.assertEqual(len(self.requests), 1)

    async def test_connect_error_after_write_cannot_replay_post(self):
        async def fail(request):
            await request.extensions["trace"]("http11.send_request_headers.started", {})
            raise httpx.ConnectError("failure after write")

        self.results = [fail]
        with self.assertRaises(ai.IntelligenceError):
            await self.collect()
        self.assertEqual(len(self.requests), 1)

    async def test_stream_failure_never_retries_even_before_first_token(self):
        class Interrupted(httpx.AsyncByteStream):
            async def __aiter__(self):
                if show_first:
                    yield FIRST
                raise httpx.ConnectError("broken stream")

            async def aclose(self):
                self.closed = True

        for show_first in (False, True):
            with self.subTest(show_first=show_first):
                self.requests.clear()
                stream = Interrupted()
                self.results = [httpx.Response(200, headers=HEADERS, stream=stream)]
                answers = ai.stream_answer({}, SECRETS, MESSAGES)
                if show_first:
                    self.assertEqual(await anext(answers), "OK")
                with self.assertRaises(ai.IntelligenceError):
                    await anext(answers)
                self.assertTrue(stream.closed)
                self.assertEqual(len(self.requests), 1)

    async def test_deadline_and_cancellation_cover_reconnect_delay(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                self.requests.clear()
                self.results = [httpx.ConnectError("unreachable")]
                waiting = asyncio.Event()

                async def block(_delay):
                    waiting.set()
                    await asyncio.Event().wait()

                with patch.object(ai.asyncio, "sleep", block), \
                     patch.object(ai, "REQUEST_DEADLINE_SECONDS", 1 if cancel else 0.05):
                    task = asyncio.create_task(self.collect())
                    await asyncio.wait_for(waiting.wait(), 1)
                    if cancel:
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                    else:
                        with self.assertRaisesRegex(ai.IntelligenceError, "超时"):
                            await asyncio.wait_for(task, 1)
                self.assertEqual(len(self.requests), 1)
