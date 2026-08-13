"""MCP transport: unwrapping responses, and backing off without hammering the store.

Nothing here opens a socket — urlopen is patched throughout.
"""

import email.message
import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from mothership import (
    AGENT_PROFILE,
    UCP_ENDPOINT,
    MothershipError,
    _extract_payload,
    mcp_call,
)


def envelope(document):
    """The JSON-RPC + MCP wrapping the store puts around a tool's payload."""
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"content": [{"type": "text", "text": json.dumps(document)}]},
        }
    )


class FakeResponse:
    def __init__(self, body):
        self._body = body.encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class HTTPErrorTestCase(unittest.TestCase):
    def http_error(self, code, retry_after=None):
        headers = email.message.Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        exc = urllib.error.HTTPError(UCP_ENDPOINT, code, "boom", headers, io.BytesIO(b""))
        # HTTPError opens a tempfile of its own no matter what fp you hand it;
        # close it or the collector warns.
        self.addCleanup(exc.close)
        return exc


class TestExtractPayload(unittest.TestCase):
    def test_unwraps_a_plain_json_response(self):
        self.assertEqual(_extract_payload(envelope({"products": [1, 2]})), {"products": [1, 2]})

    def test_unwraps_an_sse_frame(self):
        # We send Accept: text/event-stream, so tolerate getting one back.
        raw = f"event: message\ndata: {envelope({'ok': True})}\n\n"
        self.assertEqual(_extract_payload(raw), {"ok": True})

    def test_unwraps_an_sse_frame_with_no_event_line(self):
        raw = f"data: {envelope({'ok': True})}\n"
        self.assertEqual(_extract_payload(raw), {"ok": True})

    def test_a_jsonrpc_error_becomes_a_mothership_error(self):
        raw = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "error": {
                "code": -32001,
                "message": "Invalid profile",
                "data": {"code": "invalid_profile_url", "content": "Missing profile uri"},
            },
        })
        with self.assertRaises(MothershipError) as caught:
            _extract_payload(raw)
        self.assertIn("Invalid profile", str(caught.exception))
        self.assertIn("invalid_profile_url", str(caught.exception))
        self.assertIn("Missing profile uri", str(caught.exception))

    def test_empty_content_is_an_error_not_an_index_crash(self):
        raw = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": []}})
        with self.assertRaises(MothershipError):
            _extract_payload(raw)

    def test_missing_result_is_an_error(self):
        with self.assertRaises(MothershipError):
            _extract_payload(json.dumps({"jsonrpc": "2.0", "id": 1}))

    def test_null_result_is_an_error(self):
        with self.assertRaises(MothershipError):
            _extract_payload(json.dumps({"jsonrpc": "2.0", "id": 1, "result": None}))

    def test_a_content_block_with_no_text_is_an_error_not_a_key_crash(self):
        raw = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"content": [{"type": "image", "data": "…"}]},
        })
        with self.assertRaises(MothershipError):
            _extract_payload(raw)

    def test_a_non_dict_content_block_is_an_error(self):
        raw = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": ["nope"]}})
        with self.assertRaises(MothershipError):
            _extract_payload(raw)

    def test_a_non_object_envelope_is_an_error(self):
        with self.assertRaises(MothershipError):
            _extract_payload("[1, 2, 3]")

    def test_a_truncated_body_raises_json_error_so_the_caller_can_retry(self):
        # Deliberately not a MothershipError: mcp_call retries these.
        with self.assertRaises(json.JSONDecodeError):
            _extract_payload('{"jsonrpc": "2.0", "resu')


class TestRequestShape(unittest.TestCase):
    def test_injects_the_agent_profile_and_jsonrpc_envelope(self):
        with patch("urllib.request.urlopen", return_value=FakeResponse(envelope({}))) as urlopen:
            mcp_call("search_catalog", {"catalog": {"query": "Sol Ring"}})
        request = urlopen.call_args[0][0]
        body = json.loads(request.data)
        self.assertEqual(body["jsonrpc"], "2.0")
        self.assertEqual(body["method"], "tools/call")
        self.assertEqual(body["params"]["name"], "search_catalog")
        arguments = body["params"]["arguments"]
        self.assertEqual(arguments["meta"]["ucp-agent"]["profile"], AGENT_PROFILE)
        self.assertEqual(arguments["catalog"], {"query": "Sol Ring"})

    def test_sends_the_headers_the_endpoint_expects(self):
        with patch("urllib.request.urlopen", return_value=FakeResponse(envelope({}))) as urlopen:
            mcp_call("get_cart", {"id": "x"})
        request = urlopen.call_args[0][0]
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(request.get_header("Accept"), "application/json, text/event-stream")
        self.assertEqual(request.full_url, UCP_ENDPOINT)

    def test_a_caller_supplied_meta_does_not_clobber_the_profile(self):
        # meta is applied first, so an explicit one wins — assert the behavior
        # so a change to it is deliberate.
        with patch("urllib.request.urlopen", return_value=FakeResponse(envelope({}))) as urlopen:
            mcp_call("search_catalog", {"meta": {"ucp-agent": {"profile": "https://x/p.json"}}})
        arguments = json.loads(urlopen.call_args[0][0].data)["params"]["arguments"]
        self.assertEqual(arguments["meta"]["ucp-agent"]["profile"], "https://x/p.json")

    def test_returns_the_decoded_tool_payload(self):
        document = {"products": [{"title": "Sol Ring"}]}
        with patch("urllib.request.urlopen", return_value=FakeResponse(envelope(document))):
            self.assertEqual(mcp_call("search_catalog", {}), document)


class TestBackoff(HTTPErrorTestCase):
    def test_retries_a_429_and_then_succeeds(self):
        responses = [self.http_error(429), FakeResponse(envelope({"ok": True}))]

        def urlopen(*args, **kwargs):
            result = responses.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        with patch("urllib.request.urlopen", side_effect=urlopen), \
             patch("mothership.time.sleep") as sleep:
            self.assertEqual(mcp_call("search_catalog", {}), {"ok": True})
        sleep.assert_called_once_with(2.0)

    def test_backoff_doubles_across_attempts(self):
        with patch("urllib.request.urlopen", side_effect=self.http_error(429)), \
             patch("mothership.time.sleep") as sleep, \
             self.assertRaises(MothershipError):
            mcp_call("search_catalog", {})
        self.assertEqual([c[0][0] for c in sleep.call_args_list], [2.0, 4.0, 8.0, 16.0, 32.0])

    def test_honors_a_longer_retry_after(self):
        with patch("urllib.request.urlopen", side_effect=self.http_error(429, "30")), \
             patch("mothership.time.sleep") as sleep, \
             self.assertRaises(MothershipError):
            mcp_call("search_catalog", {})
        self.assertEqual(sleep.call_args_list[0][0][0], 30.0)

    def test_ignores_a_retry_after_shorter_than_our_own_backoff(self):
        with patch("urllib.request.urlopen", side_effect=self.http_error(429, "1")), \
             patch("mothership.time.sleep") as sleep, \
             self.assertRaises(MothershipError):
            mcp_call("search_catalog", {})
        self.assertEqual(sleep.call_args_list[0][0][0], 2.0)

    def test_a_retry_after_http_date_does_not_crash(self):
        with patch("urllib.request.urlopen",
                   side_effect=self.http_error(429, "Wed, 21 Oct 2026 07:28:00 GMT")), \
             patch("mothership.time.sleep") as sleep, \
             self.assertRaises(MothershipError):
            mcp_call("search_catalog", {})
        self.assertEqual(sleep.call_args_list[0][0][0], 2.0)

    def test_retries_a_server_error(self):
        with patch("urllib.request.urlopen", side_effect=self.http_error(503)), \
             patch("mothership.time.sleep") as sleep, \
             self.assertRaises(MothershipError):
            mcp_call("search_catalog", {})
        self.assertEqual(sleep.call_count, 5)

    def test_does_not_retry_a_client_error(self):
        with patch("urllib.request.urlopen", side_effect=self.http_error(400)) as urlopen, \
             patch("mothership.time.sleep") as sleep, \
             self.assertRaises(MothershipError) as caught:
            mcp_call("search_catalog", {})
        self.assertEqual(urlopen.call_count, 1)
        sleep.assert_not_called()
        self.assertIn("HTTP 400", str(caught.exception))

    def test_retries_a_network_error(self):
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")), \
             patch("mothership.time.sleep") as sleep, \
             self.assertRaises(MothershipError):
            mcp_call("search_catalog", {})
        self.assertEqual(sleep.call_count, 5)

    def test_retries_a_truncated_body(self):
        responses = [FakeResponse('{"jsonrpc": "2.0", "resu'), FakeResponse(envelope({"ok": True}))]
        with patch("urllib.request.urlopen", side_effect=responses), \
             patch("mothership.time.sleep"):
            self.assertEqual(mcp_call("search_catalog", {}), {"ok": True})

    def test_a_protocol_error_is_not_retried(self):
        # A JSON-RPC error is the store's considered answer; asking again is rude.
        raw = json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"message": "nope"}})
        with patch("urllib.request.urlopen", return_value=FakeResponse(raw)) as urlopen, \
             patch("mothership.time.sleep") as sleep, \
             self.assertRaises(MothershipError):
            mcp_call("search_catalog", {})
        self.assertEqual(urlopen.call_count, 1)
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
