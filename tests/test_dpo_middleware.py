"""Offline tests for bounded, read-only middleware situation capture."""

from __future__ import annotations

import copy
import io
import json
import unittest
import zlib
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from dpo_workbench import middleware


BEFORE = "2026-12-04 10:00:00"
AFTER = "2026-12-04 10:00:02"
START = "2026-12-04 09:00:00"


def time_reply(current=BEFORE, start=START):
    return {"code": 0, "data": {"CurrentTime": current, "StartTime": start}}


class FakeSocket:
    def __init__(self, frames):
        self.frames = list(frames)
        self.closed = False
        self.receive_count = 0
        self.timeouts = []

    def recv(self):
        self.receive_count += 1
        value = self.frames.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    def settimeout(self, value):
        self.timeouts.append(value)

    def close(self):
        self.closed = True


class MiddlewareTests(unittest.TestCase):
    def setUp(self):
        self.state = {"side": [{"name": "玩家", "units": [{"id": "1", "custom": [1, 2, 3]}]}],
                      "ScenarioName": "商店测试", "ScenarioGuid": "scenario-1", "untouched": {"x": True}}

    def capture(self, frames, replies=None, *, initial=False):
        connection = FakeSocket(frames)
        self.connection = connection
        websocket = Mock()
        websocket.create_connection.return_value = connection
        self.websocket = websocket
        responses = list(replies if replies is not None else [time_reply(), time_reply(AFTER)])
        self.requests = []

        def open_request(request, timeout):
            self.requests.append((request, timeout))
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.full_url, middleware.DEFAULT_API_BASE + "/GetScenarioTime")
            self.assertIsNone(request.data)
            self.assertLessEqual(timeout, 20)
            value = responses.pop(0)
            if isinstance(value, Exception):
                raise value
            return io.BytesIO(json.dumps(value, ensure_ascii=False).encode("utf-8"))

        opener = Mock()
        opener.open.side_effect = open_request
        with patch.object(middleware, "websocket", websocket), \
                patch.object(middleware.urllib.request, "build_opener", return_value=opener):
            return (middleware.capture_initial_situation({}) if initial else middleware.capture_situation({}))

    def test_defaults_and_url_normalization_without_network(self):
        self.assertEqual(middleware.validate_config({}), {
            "ws_url": "ws://127.0.0.1:8050/ws", "api_base": "http://127.0.0.1:8050/ApiCtrl/api", "timeout": 15,
        })
        result = middleware.validate_config({"ws_url": "wss://example.test/ws/",
                                             "api_base": "https://example.test/api/", "timeout": 20})
        self.assertEqual(result["api_base"], "https://example.test/api")
        self.assertEqual(result["ws_url"], "wss://example.test/ws")

    def test_invalid_configuration_is_rejected(self):
        cases = [None, [], {"timeout": True}, {"timeout": 0}, {"timeout": 21}, {"timeout": float("nan")},
                 {"timeout": float("inf")}, {"ws_url": "http://localhost/ws"},
                 {"ws_url": "ws://name:secret@localhost/ws"}, {"ws_url": "ws://localhost/ws?"},
                 {"ws_url": "ws://localhost/ws#"}, {"ws_url": "ws://localhost/\nws"},
                 {"api_base": "file:///local/path"}, {"api_base": "http://localhost:0/api"},
                 {"api_base": "http://localhost:65536/api"}, {"api_base": "http://local host/api"},
                 {"api_base": "http://localhost/api?token=secret"}]
        for config in cases:
            with self.subTest(config=config), self.assertRaises(middleware.MiddlewareError):
                middleware.validate_config(config)

    def test_text_frame_is_preserved_and_own_time_preferred(self):
        state = copy.deepcopy(self.state)
        state["CurrentTime"] = "2026-12-04 10:00:01"
        result = self.capture([json.dumps(state, ensure_ascii=False)])
        self.assertEqual(result["situation"], state)
        self.assertEqual(result["scenario_time"], state["CurrentTime"])
        self.assertEqual(result["time_source"], "websocket.CurrentTime")
        self.assertEqual(result["time_before"], BEFORE)
        self.assertEqual(result["time_after"], AFTER)
        self.assertEqual(result["start_time"], START)
        self.assertEqual(result["source"], "middleware")
        self.assertEqual(result["scenario_name"], "商店测试")
        self.assertEqual(result["scenario_id"], "scenario-1")
        self.assertTrue(self.connection.closed)
        self.assertEqual(len(self.requests), 2)
        self.websocket.create_connection.assert_called_once_with(middleware.DEFAULT_WS_URL, timeout=15, redirect_limit=0)
        self.assertTrue(all(0 < timeout <= 15 for timeout in self.connection.timeouts))

    def test_after_time_fallback_is_explicit(self):
        state = copy.deepcopy(self.state)
        del state["ScenarioGuid"]
        state["ScenarioID"] = "alternate-id"
        result = self.capture([json.dumps(state)])
        self.assertEqual(result["scenario_time"], AFTER)
        self.assertEqual(result["time_source"], "rest.after.CurrentTime")
        self.assertEqual(result["scenario_id"], "alternate-id")

    def test_binary_plain_raw_deflate_and_zlib(self):
        data = json.dumps(self.state, ensure_ascii=False).encode("utf-8")
        compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        raw_deflate = compressor.compress(data) + compressor.flush()
        for frame in (data, raw_deflate, zlib.compress(data)):
            with self.subTest(size=len(frame)):
                result = self.capture([frame])
                self.assertEqual(result["situation"], self.state)
                self.assertTrue(self.connection.closed)

    def test_heartbeat_and_invalid_json_skip_up_to_three_frames(self):
        result = self.capture(['{"heartbeat":true}', "not json", json.dumps(self.state)])
        self.assertEqual(result["situation"], self.state)
        self.assertEqual(self.connection.receive_count, 3)

    def test_invalid_frames_stop_at_three_and_close(self):
        with self.assertRaisesRegex(middleware.MiddlewareError, "3 帧"):
            self.capture(["{}", "[]", '{"side":{}}', json.dumps(self.state)])
        self.assertEqual(self.connection.receive_count, 3)
        self.assertEqual(len(self.requests), 1)
        self.assertTrue(self.connection.closed)

    def test_frame_limit_includes_decompression_and_utf8_bytes(self):
        compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        raw_deflate = compressor.compress(b"x" * 129) + compressor.flush()
        with patch.object(middleware, "MAX_BYTES", 128):
            for frame in ("x" * 129, "中" * 43, b"x" * 129, zlib.compress(b"x" * 129), raw_deflate):
                with self.subTest(frame_type=type(frame).__name__), \
                        self.assertRaisesRegex(middleware.MiddlewareError, "4 MiB"):
                    middleware._decode_frame(frame)

    def test_incomplete_compressed_data_and_nonfinite_json_are_not_frames(self):
        data = json.dumps(self.state).encode()
        self.assertIsNone(middleware._decode_frame(zlib.compress(data)[:-2]))
        self.assertIsNone(middleware._decode_frame('{"side":[],"number":NaN}'))

    def test_missing_dependency_has_install_instruction_before_network(self):
        with patch.object(middleware, "websocket", None), patch.object(middleware, "_read_time") as read_time:
            with self.assertRaisesRegex(middleware.MiddlewareError, "python -m pip install websocket-client"):
                middleware.capture_situation({})
        read_time.assert_not_called()

    def test_redirect_is_rejected_without_response_details(self):
        secret = "PRIVATE_RESPONSE_BODY"
        error = HTTPError("http://localhost/private?secret=hidden", 302, secret, {}, io.BytesIO(secret.encode()))
        with self.assertRaises(middleware.MiddlewareError) as caught:
            self.capture([json.dumps(self.state)], [error])
        self.assertIn("重定向", str(caught.exception))
        self.assertNotIn(secret, str(caught.exception))
        self.assertNotIn("hidden", str(caught.exception))
        self.websocket.create_connection.assert_not_called()
        handler = middleware._NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, "", {}, "http://elsewhere.invalid"))

    def test_time_endpoint_failures_are_sanitized(self):
        replies = [URLError("PRIVATE_RESPONSE_BODY"), time_reply(current=""),
                   {"code": 1, "data": "PRIVATE_RESPONSE_BODY"}, {"code": 0, "data": []}]
        for reply in replies:
            with self.subTest(reply_type=type(reply).__name__), self.assertRaises(middleware.MiddlewareError) as caught:
                self.capture([json.dumps(self.state)], [reply])
            self.assertNotIn("PRIVATE_RESPONSE_BODY", str(caught.exception))
            self.websocket.create_connection.assert_not_called()

    def test_after_time_failure_does_not_leave_socket_open(self):
        with self.assertRaises(middleware.MiddlewareError):
            self.capture([json.dumps(self.state)], [time_reply(), URLError("private")])
        self.assertTrue(self.connection.closed)

    def test_websocket_failure_is_sanitized_and_connection_closed(self):
        with self.assertRaises(middleware.MiddlewareError) as caught:
            self.capture([RuntimeError("PRIVATE_RESPONSE_BODY")])
        self.assertNotIn("PRIVATE_RESPONSE_BODY", str(caught.exception))
        self.assertTrue(self.connection.closed)

    def test_scenario_switch_is_rejected(self):
        with self.assertRaisesRegex(middleware.MiddlewareError, "切换"):
            self.capture([json.dumps(self.state)], [time_reply(), time_reply(AFTER, "2026-12-04 08:00:00")])
        self.assertTrue(self.connection.closed)

    def test_scenario_time_reversal_is_rejected(self):
        with self.assertRaisesRegex(middleware.MiddlewareError, "回退"):
            self.capture([json.dumps(self.state)], [time_reply(AFTER), time_reply(BEFORE)])

    def test_equivalent_start_timestamp_formats_do_not_indicate_a_switch(self):
        result = self.capture([json.dumps(self.state)], [time_reply(), time_reply(AFTER, START.replace(" ", "T"))])
        self.assertEqual(result["scenario_time"], AFTER)

    def initial_capture(self, state=None, replies=None):
        if state is None:
            state = dict(self.state, ScenarioSimStartOrStop=0)
        if replies is None:
            replies = [time_reply(START), time_reply(START)]
        return self.capture([json.dumps(state)], replies, initial=True)

    def test_initial_capture_requires_all_observations_at_start(self):
        for flag in (0, False):
            with self.subTest(flag=flag):
                state = dict(self.state, ScenarioSimStartOrStop=flag, CurrentTime=START)
                result = self.initial_capture(state)
                self.assertEqual(result["source"], "middleware.initial")
                self.assertEqual(result["situation"], state)
                self.assertEqual(result["scenario_time"], START)
                self.assertEqual(result["time_source"], "websocket.CurrentTime")
                self.assertEqual(result["time_before"], START)
                self.assertEqual(result["time_after"], START)
                self.assertEqual(len(self.requests), 2)
                self.assertEqual(self.connection.receive_count, 1)
                self.assertTrue(self.connection.closed)

    def test_initial_capture_without_frame_time_preserves_rest_source(self):
        result = self.initial_capture()
        self.assertEqual(result["source"], "middleware.initial")
        self.assertEqual(result["time_source"], "rest.after.CurrentTime")
        self.assertEqual(result["scenario_time"], START)
        self.assertTrue(middleware.is_initial_situation(result))
        later = dict(result, scenario_time=BEFORE, time_before=BEFORE, time_after=BEFORE)
        self.assertFalse(middleware.is_initial_situation(later))
        running = dict(result, situation=dict(result["situation"], ScenarioSimStartOrStop=1))
        self.assertFalse(middleware.is_initial_situation(running))

    def test_initial_capture_accepts_equivalent_iso_or_equal_opaque_times(self):
        iso_start = "2026-12-04T09:00:00+00:00"
        state = dict(self.state, ScenarioSimStartOrStop=0, CurrentTime="2026-12-04T10:00:00+01:00")
        result = self.initial_capture(state, [time_reply("2026-12-04T09:00:00Z", iso_start), time_reply(iso_start, iso_start)])
        self.assertEqual(result["source"], "middleware.initial")
        result = self.initial_capture(replies=[time_reply("opaque-time", "opaque-time")] * 2)
        self.assertEqual(result["scenario_time"], "opaque-time")

    def test_initial_capture_rejects_paused_but_progressed_scenario(self):
        for replies in ([time_reply(BEFORE), time_reply(BEFORE)],
                        [time_reply(START), time_reply(BEFORE)]):
            with self.subTest(replies=replies), self.assertRaisesRegex(middleware.MiddlewareError, "已开始推演"):
                self.initial_capture(replies=replies)

    def test_initial_capture_rejects_running_even_if_time_is_start(self):
        for flag in (1, True):
            with self.subTest(flag=flag), self.assertRaisesRegex(middleware.MiddlewareError, "保持未运行"):
                self.initial_capture(dict(self.state, ScenarioSimStartOrStop=flag))

    def test_initial_capture_rejects_unknown_or_missing_run_state(self):
        for state in (self.state, dict(self.state, ScenarioSimStartOrStop=None),
                      dict(self.state, ScenarioSimStartOrStop="0"), dict(self.state, ScenarioSimStartOrStop=0.0)):
            with self.subTest(state=state), self.assertRaisesRegex(middleware.MiddlewareError, "无法确认初始态势"):
                self.initial_capture(state)

    def test_initial_capture_requires_loaded_named_scenario(self):
        for changes in ({"ScenarioName": ""}, {"ScenarioName": None}, {"side": []}):
            state = dict(self.state, ScenarioSimStartOrStop=0)
            state.update(changes)
            with self.subTest(changes=changes), self.assertRaisesRegex(middleware.MiddlewareError, "加载完成"):
                self.initial_capture(state)

    def test_initial_capture_rejects_missing_time_fields(self):
        for reply in (time_reply(START, ""), time_reply("", START),
                      {"code": 0, "data": {"CurrentTime": START}}):
            with self.subTest(reply=reply), self.assertRaisesRegex(middleware.MiddlewareError, "无法确认初始态势"):
                self.initial_capture(replies=[reply, reply])

    def test_initial_capture_rejects_frame_time_not_at_start(self):
        for frame_time in (BEFORE, "", None):
            with self.subTest(frame_time=frame_time), self.assertRaisesRegex(middleware.MiddlewareError, "时间不一致"):
                self.initial_capture(dict(self.state, ScenarioSimStartOrStop=0, CurrentTime=frame_time))

    def test_initial_capture_rejects_switch_between_two_start_times(self):
        with self.assertRaisesRegex(middleware.MiddlewareError, "重新加载想定"):
            self.initial_capture(replies=[time_reply(START, START), time_reply(BEFORE, BEFORE)])


if __name__ == "__main__":
    unittest.main()
