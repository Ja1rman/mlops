import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from app import Card, Filters, Portal, Settings, app
from rag import CircuitBreaker, Trace, check_answer, provider_failure, select_fragments


def card(visibility="cloud_ok", status="active"):
    return {
        "doc_id": "M-05", "version": "2.0", "status": status, "visibility": visibility,
        "title": "Ограничения каналов", "path": "Инженерия / Каналы",
        "anchor": "s01", "excerpt": "До 5 000 активных подписчиков.",
        "chunks": [{"anchor": "s01", "heading": "Лимит", "text": "До 5 000 активных подписчиков."}],
    }


def response(content="До 5 000 активных подписчиков [1]"):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


class PortalTests(unittest.IsolatedAsyncioTestCase):
    async def test_optional_proxy_routes_only_openai(self):
        client_type = httpx.AsyncClient
        for proxy_url in ("", "socks5://127.0.0.1:1080"):
            with self.subTest(proxy=bool(proxy_url)):
                direct = httpx.MockTransport(lambda _request: httpx.Response(200, text="direct"))
                proxied = httpx.MockTransport(lambda _request: httpx.Response(200, text="proxied"))

                def client(**kwargs):
                    self.assertIs(kwargs["trust_env"], False)
                    return client_type(transport=direct, **kwargs)

                environment = {"CLOUD_PROXY_URL": proxy_url, "MCP_TOKEN": "", "OPENAI_API_KEY": ""}
                with patch.dict("os.environ", environment), \
                        patch("app.httpx.AsyncHTTPTransport", return_value=proxied) as transport, \
                        patch("app.httpx.AsyncClient", side_effect=client):
                    async with app.router.lifespan_context(app):
                        portal = app.state.portal
                        cloud = await portal.model_http.get("https://api.openai.com/v1/models")
                        self.assertEqual(cloud.text, "proxied" if proxy_url else "direct")
                        for url in ("http://llm-local:11434/v1/models", "http://cloud-mock:8000/v1/models"):
                            self.assertEqual((await portal.model_http.get(url)).text, "direct")
                        mcp = await portal.mcp_http.get("http://kb-mcp:8000/mcp")
                        self.assertEqual(mcp.text, "direct")
                if proxy_url:
                    transport.assert_called_once_with(proxy=proxy_url, verify=True, trust_env=False)
                else:
                    transport.assert_not_called()

    async def request(self, cloud, local, hit=None, private=False, key="demo-only"):
        calls = []
        replies = {"mock": cloud, "local": local}

        def dispatch(request):
            payload = json.loads(request.content)
            calls.append((request.url.host, payload["messages"], request.headers.get("authorization"), payload))
            return replies[request.url.host]

        async with httpx.AsyncClient(transport=httpx.MockTransport(dispatch)) as http:
            config = Settings()
            config.cloud_url = "http://mock/v1"
            config.local_url = "http://local/v1"
            config.cloud_key = key
            portal = Portal(config, http, http)
            portal.tool = AsyncMock(return_value={"index_version": "v1", "cards": [hit] if hit else []})
            trace = Trace("request-id")
            result = await portal.answer(Filters(query="Лимит подписчиков", private=private), trace)
            self.assertEqual(portal.tool.await_count, 1)
            self.assertEqual(trace.mcp_calls, 1)
            return result, calls

    async def test_cloud_success_uses_server_citation(self):
        result, calls = await self.request(response(), response(), card())
        self.assertEqual(result["route"], "cloud")
        self.assertEqual(result["sources"][0]["url"], "/docs/M-05/2.0#s01")
        self.assertEqual([host for host, *_ in calls], ["mock"])
        payload = calls[0][3]
        self.assertEqual(payload["max_completion_tokens"], 160)
        self.assertEqual(payload["reasoning_effort"], "none")
        self.assertIs(payload["store"], False)
        self.assertNotIn("max_tokens", payload)

    async def test_rate_limit_falls_back_with_same_question_and_context(self):
        result, calls = await self.request(httpx.Response(429), response(), card())
        self.assertEqual(result["route"], "local")
        self.assertEqual(result["reason"], "cloud_rate_limit")
        self.assertEqual([host for host, *_ in calls], ["mock", "local"])
        self.assertEqual(calls[0][1][1]["content"].rsplit("\n", 1)[0], calls[1][1][1]["content"].rsplit("\n", 1)[0])
        self.assertIn("Верни только номера", calls[1][1][0]["content"])
        self.assertEqual(calls[0][2], "Bearer demo-only")
        self.assertIsNone(calls[1][2])
        payload = calls[1][3]
        self.assertEqual(payload["max_tokens"], 32)
        self.assertEqual(payload["temperature"], 0)
        self.assertNotIn("max_completion_tokens", payload)

    async def test_local_route_returns_document_text_instead_of_generated_claims(self):
        result, _ = await self.request(httpx.Response(429), response("Лимит 6 000 [1]"), card())
        self.assertEqual(result["route"], "local")
        self.assertNotIn("6 000", result["answer"])
        self.assertIn("5 000", result["answer"])
        self.assertEqual(result["sources"][0]["url"], "/docs/M-05/2.0#s01")

    async def test_cloud_privacy_controls(self):
        for hit, private, key, expected in [
            (card(), True, "demo-only", "private_mode"),
            (card("local_only"), False, "demo-only", "local_only_context"),
            (card(None), False, "demo-only", "local_only_context"),
            (card(), False, "", "cloud_not_configured"),
        ]:
            with self.subTest(reason=expected):
                result, calls = await self.request(response(), response(), hit, private, key)
                self.assertEqual(result["reason"], expected)
                self.assertEqual([host for host, *_ in calls], ["local"])

    async def test_rejects_unbound_answer_and_keeps_sources(self):
        output = response("Неподтверждённый результат [9]")
        result, _ = await self.request(output, output, card())
        self.assertEqual(result["route"], "search_only")
        self.assertEqual(result["sources"][0]["doc_id"], "M-05")
        self.assertIn("Недостаточно", result["answer"])

    async def test_unbound_cloud_answer_opens_cooldown(self):
        calls = []

        def dispatch(request):
            calls.append(request.url.host)
            return response("Неподтверждённый результат [9]" if request.url.host == "mock" else "[1]")

        config = Settings()
        config.cloud_url = "http://mock/v1"
        config.local_url = "http://local/v1"
        config.cloud_key = "demo-only"
        async with httpx.AsyncClient(transport=httpx.MockTransport(dispatch)) as http:
            portal = Portal(config, http, http)
            portal.tool = AsyncMock(return_value={"index_version": "v1", "cards": [card()]})
            filters = Filters(query="Лимит подписчиков")
            first = await portal.answer(filters, Trace("first"))
            second_trace = Trace("second")
            second = await portal.answer(filters, second_trace)

        self.assertEqual(first["route"], "local")
        self.assertEqual(first["reason"], "cloud_unsupported_answer")
        self.assertEqual(second["route"], "local")
        self.assertEqual(second["reason"], "cloud_cooldown")
        self.assertEqual(second_trace.cloud_calls, 0)
        self.assertEqual(calls, ["mock", "local", "local"])

    async def test_empty_search_avoids_models(self):
        result, calls = await self.request(response(), response())
        self.assertEqual(result["route"], "search_only")
        self.assertFalse(calls)

    async def test_circuit_breaker_allows_one_probe_and_recovers(self):
        breaker = CircuitBreaker()
        permit = await breaker.acquire()
        await breaker.finish(permit, 0)
        probe = await breaker.acquire()
        self.assertTrue(probe[1])
        self.assertIsNone(await breaker.acquire())
        await breaker.finish(probe, None)
        self.assertFalse((await breaker.acquire())[1])

    async def test_local_queue_limits_and_unblocks_after_cancellation(self):
        started = asyncio.Event()

        async def block(_request):
            started.set()
            await asyncio.Future()

        async with httpx.AsyncClient(transport=httpx.MockTransport(block)) as http:
            portal = Portal(Settings(), http, http)
            local = portal.local
            run = lambda: asyncio.create_task(local.complete(http, "http://local/v1", "model", [], 60))
            first = run()
            await started.wait()
            second = run()
            await asyncio.sleep(0)
            with self.assertRaisesRegex(Exception, "local_queue_full"):
                await local.complete(http, "http://local/v1", "model", [], 60)
            first.cancel()
            second.cancel()
            await asyncio.gather(first, second, return_exceptions=True)
            self.assertEqual(local.pending, 0)


class ContractTests(unittest.TestCase):
    def test_archive_is_labeled_in_answer(self):
        fragments = select_fragments([card(status="archived")], "Лимит")
        result = check_answer("До 1 000 подписчиков [1]", fragments)
        self.assertTrue(result[0].startswith("(Архив)"))
        self.assertIsNone(check_answer("Факт без ссылки.\nДругой факт [1]", fragments))
        self.assertIsNone(check_answer("Факт [1] https://example.org", fragments))

    def test_missing_marker_can_be_recovered_from_unique_exact_excerpt(self):
        fragment_text = "Сейчас в закрытый канал помещается до 5 000 активных подписчиков."
        hit = card()
        hit["chunks"][0]["text"] = fragment_text + " Непринятые приглашения место не занимают."
        fragments = select_fragments([hit], "Лимит")
        answer, sources = check_answer(fragment_text, fragments)
        self.assertEqual(answer, fragment_text + " [1]")
        self.assertEqual(sources[0]["url"], "/docs/M-05/2.0#s01")
        self.assertIsNone(check_answer(fragment_text.replace("5 000", "6 000"), fragments))
        self.assertIsNone(check_answer(fragment_text + " [9]", fragments))
        self.assertIsNone(check_answer("[1]", fragments))
        self.assertIsNone(check_answer("НЕДОСТАТОЧНО ДАННЫХ", fragments))
        ambiguous = select_fragments([hit, hit], "Лимит")
        self.assertIsNone(check_answer(fragment_text, ambiguous))

    def test_local_marker_and_abstention(self):
        fragments = select_fragments([card(status="archived")], "Лимит")
        answer, sources = check_answer("[1]", fragments, extractive=True)
        self.assertIn("(Архив) До 5 000 активных подписчиков.", answer)
        self.assertEqual(sources[0]["url"], "/docs/M-05/2.0#s01")
        self.assertIsNone(check_answer("Недостаточно данных. [1]", fragments, extractive=True))
        self.assertIsNone(check_answer("[9]", fragments, extractive=True))

    def test_quota_and_rate_limit_have_distinct_reasons(self):
        quota = provider_failure(httpx.Response(429, json={"error": {"code": "insufficient_quota"}}))
        frequency = provider_failure(httpx.Response(429, headers={"Retry-After": "7"}))
        region = provider_failure(httpx.Response(403, json={"error": {"code": "unsupported_country_region_territory"}}))
        self.assertEqual((quota.reason, quota.cooldown), ("cloud_quota", 1800))
        self.assertEqual((frequency.reason, frequency.cooldown), ("cloud_rate_limit", 7))
        self.assertEqual((region.reason, region.cooldown), ("cloud_region_unsupported", 1800))

    def test_portal_serves_interface_and_sanitizes_input_errors(self):
        with TestClient(app) as client:
            self.assertIn("Найти документы", client.get("/").text)
            invalid = client.post("/api/ask", json={"query": "x", "secret-text": "do-not-echo"})
            self.assertEqual(invalid.status_code, 422)
            self.assertNotIn("do-not-echo", invalid.text)
            self.assertEqual(client.get("/readyz").json(), {"status": "ready"})


if __name__ == "__main__":
    unittest.main()
