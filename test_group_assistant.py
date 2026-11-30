import io
import json
import os
import unittest
from concurrent.futures import Future
from http.client import RemoteDisconnected
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request

import chat_backend as backend
import test_xiaoq as watcher
from reply_policy import TRUNCATION_NOTICE, group_answer, group_prompt


def message(text):
    return SimpleNamespace(kind="message", name=text)


class WatchClock:
    def __init__(self, limit, interval=1):
        self.limit = limit
        self.interval = interval
        self.now = 0

    def is_set(self):
        return self.now >= self.limit

    def wait(self, _seconds):
        self.now += self.interval
        return self.is_set()


class ReplyPolicyTests(unittest.TestCase):
    def test_scroll_back_and_recall_do_not_replay_or_block_new_questions(self):
        cursor = watcher.MessageCursor()
        def advance(*texts):
            return [row.name for row in cursor.advance([message(text) for text in texts])]
        self.assertEqual(advance("a", "b", "@示例助手 旧问题"), [])
        self.assertEqual(advance("早期", "a", "b", "旧消息"), [])
        self.assertEqual(advance("a", "b", "@示例助手 旧问题", "@示例助手 新问题"), ["@示例助手 新问题"])
        self.assertEqual(advance("a", "b", "@示例助手 旧问题"), [])
        self.assertEqual(advance("a", "b", "@示例助手 旧问题", "@示例助手 撤回后的问题"), ["@示例助手 撤回后的问题"])

    def test_stale_window_does_not_hide_valid_group_and_duplicate_windows_suspend(self):
        ui = Mock()
        root = Mock()
        ui.ControlFromHandle.side_effect = [RuntimeError("stale window"), root]
        windows = lambda: [(1, "", ""), (2, "", "")]
        with patch.object(watcher, "group_is_open", return_value=True):
            self.assertEqual(watcher.group_snapshot(ui, windows, lambda _: [], "测试群"), (2, []))
            ui.ControlFromHandle.side_effect = [root, root]
            with self.assertRaises(watcher.AmbiguousGroup):
                watcher.group_snapshot(ui, windows, lambda _: [], "测试群")

    def test_mentions_require_a_complete_prefix(self):
        for text in ("@示例助手子 在吗", "刚问过@示例助手 这事", "@示例助手", "@示例助手 /bot-ping 其他"):
            self.assertEqual(group_prompt(text, "示例助手", allow_questions=True), "")
        self.assertEqual(group_prompt("@示例助手\u2005这事", "示例助手", allow_questions=True), "这事")
        self.assertEqual(group_prompt("@示例助手\u2005这事", None, allow_questions=True), "")

    def test_reply_length_and_plain_text(self):
        out = group_answer("@示例助手 问题", "## 标题\n- **步骤**\n[资料](https://example.test)\n@同事 " + "长" * 600)
        self.assertLessEqual(len(out), 420)
        self.assertNotIn("@", out)
        self.assertNotIn("**", out)
        self.assertNotIn("https://", out)
        self.assertIn("• 步骤", out)

    def test_reply_preserves_literal_at_and_prints_table_and_code(self):
        out = group_answer("怎么写", "| 项目 | 内容 |\n| --- | ---: |\n| 邮箱 | user@example.com |\n"
                           "`a @ b`\n```python\n@decorator\ndef f(): pass\n```\n@其他人 请看")
        self.assertIn("项目 · 内容", out)
        self.assertIn("邮箱 · user@example.com", out)
        self.assertIn("a @ b", out)
        self.assertIn("@decorator\ndef f(): pass", out)
        self.assertIn("＠其他人", out)
        self.assertNotIn("```", out)

    def test_old_questions_and_own_reply_are_not_new(self):
        old, new = message("@示例助手 旧题"), message("@示例助手 新题")
        cursor = watcher.MessageCursor()
        self.assertEqual(cursor.advance([old]), [])
        self.assertEqual(cursor.advance([message(old.name), message("AI 助手 · 关于旧题")]), [])
        self.assertEqual(cursor.advance([message(old.name), new]), [new])
        self.assertEqual(cursor.advance([message(old.name), message(new.name)]), [])

    def test_visible_reply_comparison(self):
        text = group_answer("怎样查看串口是否占用", "运行 lsof 查看打开文件的进程。")
        rendered = " ".join(text.split())
        self.assertEqual(watcher.count_replies([message(rendered)], text), 1)
        self.assertEqual(watcher.count_replies([message(rendered[:29] + "…更多")], text), 1)
        self.assertEqual(watcher.count_replies([message("AI 助手 ·…更多")], text), 1)
        self.assertEqual(watcher.count_replies([message("AI 助手 · 无关回复…更多")], text), 0)


class BackendTests(unittest.TestCase):
    def http_error(self, status, body, headers=None):
        return HTTPError("https://relay.example", status, "diagnostic", headers or {},
                         io.BytesIO(json.dumps(body).encode()))

    def test_temporary_rate_limit_retries_with_backoff(self):
        error = self.http_error(429, {"error": {"code": "rate_limit_exceeded"}}, {"Retry-After": "3"})
        response = io.BytesIO(b'{"choices":[{"message":{"content":"reply"}}]}')
        opener = Mock()
        opener.open.side_effect = [error, response]
        with patch.dict(os.environ, {}, clear=True), patch.object(backend, "build_opener", return_value=opener), patch.object(backend, "sleep") as sleep:
            answer = backend.create_answerer("https://relay.example/v1", "m", "dummy")
            self.assertEqual(answer("q"), "reply")
            sleep.assert_called_once_with(3)
        self.assertEqual(opener.open.call_count, 2)

    def test_gateway_token_field_fallback_and_balance_guard(self):
        error = self.http_error(400, {"error": {"message": "Unknown parameter max_tokens"}})
        response = io.BytesIO(b'{"choices":[{"message":{"content":"reply"}}]}')
        opener = Mock()
        opener.open.side_effect = [error, response]
        with patch.dict(os.environ, {"WECHAT_BOT_API_BASE_URL": "https://relay.example/v1"}, clear=True), patch.object(backend, "build_opener", return_value=opener):
            with self.assertRaisesRegex(backend.ModelError, "中转站"):
                backend.check_deepseek_balance()
            answer = backend.create_answerer("https://relay.example/v1", "m", "dummy")
            self.assertEqual(answer("q"), "reply")
        bodies = [json.loads(call.args[0].data) for call in opener.open.call_args_list]
        self.assertEqual(bodies[0]["max_tokens"], 500)
        self.assertEqual(bodies[1]["max_completion_tokens"], 500)

    def test_provider_url_normalization_and_validation(self):
        routes = {
            "https://api.deepseek.com/anthropic": "https://api.deepseek.com/chat/completions",
            "https://api.openai.com/v1": "https://api.openai.com/v1/chat/completions",
            "https://relay.example/team/v2/chat/completions/": "https://relay.example/team/v2/chat/completions",
            "http://127.0.0.1:11434": "http://127.0.0.1:11434/v1/chat/completions",
            "http://[::1]:11434/v1": "http://[::1]:11434/v1/chat/completions",
        }
        for address, endpoint in routes.items():
            self.assertEqual(backend.completion_url(address), endpoint)
        for address in ("http://remote.example", "https://key@relay.example", "https://relay.example?key=value",
                        "https://relay.example/v1/messages", "https://relay.example/v1/responses"):
            with self.assertRaises(backend.ModelError):
                backend.completion_url(address)

    def test_model_discovery_keeps_case_and_uses_matching_api_prefix(self):
        routes = (
            ("https://api.deepseek.com/anthropic", "sk-fixture", "https://api.deepseek.com/models"),
            ("https://relay.example/team/v2/chat/completions", "relay-key", "https://relay.example/team/v2/models"),
            ("http://localhost:11434", "", "http://localhost:11434/v1/models"),
        )
        rows = [{"id": "Org/Model-A"}, {"id": "org/model-a"}, {"id": "Org/Model-A"},
                {"id": " model with whitespace "}, {"id": "bad\nrow"}, {}, None]
        for address, key, expected_url in routes:
            opener = Mock()
            opener.open.return_value = io.BytesIO(json.dumps({"data": rows}).encode())
            with patch.object(backend, "build_opener", return_value=opener):
                self.assertEqual(backend.list_models(address, key), ["Org/Model-A", "org/model-a"])
            request = opener.open.call_args.args[0]
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.full_url, expected_url)
            self.assertEqual(request.get_header("Authorization"), ("Bearer " + key) if key else None)

    def test_clipboard_key_is_normalized_and_provider_validates_prefix(self):
        opener = Mock()
        opener.open.return_value = io.BytesIO(b'{"data":[{"id":"fixture-model"}]}')
        raw = '\ufeff “Authorization: Bearer "Fixture-Key_123"”\u200b'
        with patch.object(backend, "build_opener", return_value=opener):
            self.assertEqual(backend.list_models("https://api.deepseek.com", raw), ["fixture-model"])
        self.assertEqual(opener.open.call_args.args[0].get_header("Authorization"), "Bearer Fixture-Key_123")
        with self.assertRaisesRegex(backend.ModelError, "API Key 为空"):
            backend.validated_key("Bearer ")
        with self.assertRaisesRegex(backend.ModelError, "不可见字符"):
            backend.validated_key("Fixture\u200bKey")

    def test_model_discovery_explains_unsupported_listing_without_hiding_auth_errors(self):
        opener = Mock()
        with patch.object(backend, "build_opener", return_value=opener):
            opener.open.side_effect = self.http_error(404, {"error": {"message": "unknown path"}})
            with self.assertRaisesRegex(backend.ModelError, "可以手动填写"):
                backend.list_models("https://relay.example/v1", "fixture")
            opener.open.side_effect = self.http_error(401, {"error": {"code": "invalid_api_key"}})
            with self.assertRaisesRegex(backend.ModelError, "HTTP 401"):
                backend.list_models("https://relay.example/v1", "fixture")
            opener.open.side_effect = None
            opener.open.return_value = io.BytesIO(b'{"data":[]}')
            self.assertEqual(backend.list_models("https://relay.example/v1", "fixture"), [])
            opener.open.return_value = io.BytesIO(b'{"unexpected":[]}')
            with self.assertRaisesRegex(backend.ModelError, "可以手动填写"):
                backend.list_models("https://relay.example/v1", "fixture")

    def test_group_entrypoint_uses_custom_url_model_and_key(self):
        opener = Mock()
        opener.open.return_value = io.BytesIO(b'{"choices":[{"message":{"content":"answer"}}]}')
        def run(group, nickname, factory, **kwargs):
            self.assertTrue(kwargs["send"])
            self.assertEqual(factory(Event())("question"), "answer")
            return 0
        config = {
            "WECHAT_BOT_API_BASE_URL": "https://relay.example/team/v1",
            "WECHAT_BOT_MODEL": "family/model-name",
            "WECHAT_BOT_API_KEY": "example_credential-without-sk-prefix",
        }
        with patch.dict(os.environ, config, clear=True), patch("sys.argv", ["test_xiaoq.py", "--answer"]), \
                patch.object(watcher, "run_visible_group", side_effect=run), \
                patch.object(backend, "build_opener", return_value=opener):
            self.assertEqual(watcher.main(), 0)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://relay.example/team/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + config["WECHAT_BOT_API_KEY"])
        body = json.loads(request.data)
        self.assertEqual(body["model"], config["WECHAT_BOT_MODEL"])
        self.assertNotIn("thinking", body)

    def test_loopback_key_is_optional_and_openai_uses_completion_limit(self):
        for url, key, limit in (("http://localhost:11434/v1", "", "max_tokens"),
                                ("https://api.openai.com/v1", "sample-token", "max_completion_tokens")):
            opener = Mock()
            opener.open.return_value = io.BytesIO(b'{"choices":[{"message":{"content":"answer"}}]}')
            with patch.dict(os.environ, {}, clear=True), patch.object(backend, "build_opener", return_value=opener):
                self.assertEqual(backend.create_answerer(url, "text-model", key)("test"), "answer")
            request = opener.open.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), ("Bearer " + key) if key else None)
            self.assertIn(limit, json.loads(request.data))
        with self.assertRaises(backend.ModelError):
            backend.create_answerer("https://relay.example", "text-model", "")

    def test_terminal_error_sanitizes_server_text_and_remote_disconnect(self):
        opener = Mock()
        opener.open.side_effect = self.http_error(402, {"error": {
            "type": "insufficient_quota", "message": "sensitive provider text",
        }})
        with self.assertRaises(backend.ModelError) as returned:
            backend.request_json(opener, Request("https://relay.example"), "模型生成")
        self.assertIn("insufficient_quota", str(returned.exception))
        self.assertNotIn("sensitive", str(returned.exception))
        opener.open.side_effect = RemoteDisconnected("unexpected private data")
        with self.assertRaisesRegex(backend.ModelError, "RemoteDisconnected"):
            backend.request_json(opener, Request("https://relay.example"), "模型生成")

    def test_finish_reason_length_survives_group_clipping(self):
        opener = Mock()
        payload = {"choices": [{"finish_reason": "length", "message": {"content": "长" * 500}}]}
        opener.open.return_value = io.BytesIO(json.dumps(payload).encode())
        with patch.dict(os.environ, {}, clear=True), patch.object(backend, "build_opener", return_value=opener):
            response = backend.create_answerer("https://relay.example/v1", "m", "dummy")("q")
        printed = group_answer("q", response)
        self.assertTrue(printed.endswith(TRUNCATION_NOTICE))
        self.assertLessEqual(len(printed), 420)
        self.assertEqual(opener.open.call_count, 1)


class WatcherTests(unittest.TestCase):
    def test_model_to_chat_round_trip_is_verified_once(self):
        clock = WatchClock(18)
        ui, value, invoke = self.mock_desktop()
        question = "@模拟助手 如何联系？"
        history = [message("既有消息")]
        sent = []
        logger = Mock()
        result = {"choices": [{"finish_reason": "stop", "message": {"content": "**邮箱** a@example.com"}}]}
        opener = Mock()
        opener.open.return_value = io.BytesIO(json.dumps(result).encode())
        def invoke_send(**kwargs):
            sent.append(message(value.Value))
            value.Value = ""
        invoke.Invoke.side_effect = invoke_send
        with patch.dict(os.environ, {}, clear=True), patch.object(backend, "build_opener", return_value=opener):
            answer = backend.create_answerer("https://fixture.invalid/v1", "offline", "fixture")
            # The real worker finishes the in-memory HTTP exchange before the fake clock advances.
            create_job = watcher.generate
            def generate(fn, text):
                future = create_job(fn, text)
                future.result(timeout=2)
                return future
            with patch.object(watcher, "generate", side_effect=generate), patch.object(watcher.ctypes, "windll", create=True), patch.object(watcher, "group_is_open", return_value=True), patch.object(watcher, "monotonic", side_effect=lambda: clock.now), patch.object(watcher, "group_snapshot", side_effect=lambda *_: (9, history + ([message(question)] if clock.now else []) + sent)):
                watcher.watch_group("测试群", "模拟助手", ui, None, None, logger, clock, answer, True, False, True)
        self.assertEqual(opener.open.call_count, 1)
        self.assertEqual([row.name for row in sent], [group_answer("如何联系？", "邮箱 a@example.com")])
        self.assertTrue(any("核对到新增回复" in call.args[0] for call in logger.info.call_args_list))

    def mock_desktop(self):
        value = Mock(IsReadOnly=False, Value="")
        value.SetValue.side_effect = lambda text: setattr(value, "Value", text)
        edit = Mock()
        edit.GetPattern.return_value = value
        button = Mock(IsEnabled=True)
        invoke = Mock()
        button.GetPattern.return_value = invoke
        root = Mock()
        root.Control.return_value = edit
        root.ButtonControl.return_value = button
        ui = Mock()
        ui.ControlFromHandle.return_value = root
        ui.GetForegroundWindow.return_value = 90
        return ui, value, invoke

    def test_background_invoke_failure_clears_own_draft_and_answers_next(self):
        clock = WatchClock(25)
        ui, value, invoke = self.mock_desktop()
        invoke.Invoke.side_effect = [RuntimeError("click failed"), None]
        base = [message("旧消息")]
        incoming = base + [message("@示例助手 第一题"), message("@示例助手 第二题")]
        future = Future()
        future.set_result("正文")

        with patch.object(watcher.ctypes, "windll", create=True), patch.object(watcher, "group_is_open", return_value=True), patch.object(watcher, "monotonic", side_effect=lambda: clock.now), patch.object(watcher, "group_snapshot", side_effect=lambda *_: (9, base if clock.now == 0 else incoming)), patch.object(watcher, "generate", return_value=future):
            watcher.watch_group("示例群", "示例助手", ui, None, None, Mock(), clock, Mock(), True, False, True)

        changed = [call.args[0] for call in value.SetValue.call_args_list]
        self.assertEqual(len(changed), 4)
        self.assertIn("第一题", changed[0])
        self.assertEqual(changed[1], "")
        self.assertIn("第二题", changed[2])
        self.assertEqual(changed[3], "")
        self.assertEqual(invoke.Invoke.call_count, 2)
        ui.Click.assert_not_called()

    def test_timeout_and_stop_after_fill_clear_owned_draft_without_sending(self):
        for interruption in ("expired-before-send", "button-unavailable", "stop"):
            with self.subTest(interruption=interruption):
                clock = WatchClock(200)
                ui, value, invoke = self.mock_desktop()
                user_draft = "手动编辑后的文本"
                base = [message("旧消息")]
                incoming = base + [message("@示例助手 /bot-ping")]

                def fill(text):
                    value.Value = text
                    if text:
                        clock.now = 200 if interruption == "stop" else 125
                        if interruption == "button-unavailable":
                            ui.ControlFromHandle.return_value.ButtonControl.return_value.IsEnabled = False

                value.SetValue.side_effect = fill
                with patch.object(watcher.ctypes, "windll", create=True), patch.object(watcher, "group_is_open", return_value=True), patch.object(watcher, "monotonic", side_effect=lambda: clock.now), patch.object(watcher, "group_snapshot", side_effect=lambda *_: (9, base if clock.now == 0 else incoming)):
                    watcher.watch_group("示例群", "示例助手", ui, None, None, Mock(), clock, None, True, True, True)
                    self.assertEqual(value.Value, "")
                    value.Value = user_draft
                    reply = watcher.Delivery(watcher.Question("问题", 60), "机器人回复", draft_hwnd=9)
                    self.assertTrue(watcher.clear_owned_draft(ui, "示例群", reply, True))
                    self.assertEqual(value.Value, user_draft)
                invoke.Invoke.assert_not_called()

    def test_foreground_click_keeps_physical_coordinates_on_secondary_display(self):
        ui, _, _ = self.mock_desktop()
        button = ui.ControlFromHandle.return_value.ButtonControl.return_value
        button.GetClickablePoint.return_value = (-1600, 550, True)
        native = Mock()

        def position(point):
            point._obj.x, point._obj.y = -1600, 550
            return 1

        native.user32.GetPhysicalCursorPos.side_effect = position
        with patch.object(watcher.ctypes, "windll", native, create=True), patch.object(watcher, "hits_button", return_value=True):
            self.assertEqual(watcher.prepare_button_click(ui, button), (-1600, 550))
        native.user32.SetPhysicalCursorPos.assert_called_once_with(-1600, 550)

    def test_one_shot_ignores_plain_ping_and_checks_send_receipt(self):
        clock = WatchClock(10)
        ui, value, invoke = self.mock_desktop()
        base = [message("旧消息")]
        logger = Mock()

        def snapshot(*_):
            items = base[:]
            if clock.now >= 1:
                items.append(message("/bot-ping"))
            if clock.now >= 4:
                items.append(message("@示例助手 /bot-ping"))
            if clock.now >= 5:
                items.append(message("其他群友发的新消息"))
            if clock.now >= 6:
                items.append(message("pong"))
            if clock.now >= 7:
                value.Value = ""
            return 9, items

        with patch.object(watcher.ctypes, "windll", create=True), patch.object(watcher, "group_is_open", return_value=True), patch.object(watcher, "monotonic", side_effect=lambda: clock.now), patch.object(watcher, "group_snapshot", side_effect=snapshot):
            self.assertEqual(watcher.watch_group("示例群", "示例助手", ui, None, None, logger, clock, None, True, True, True), 0)
        self.assertEqual(clock.now, 7)
        invoke.Invoke.assert_called_once()

    def test_busy_notice_is_shared_and_uses_no_model_request(self):
        clock = WatchClock(30)
        ui, value, invoke = self.mock_desktop()
        base = [message("旧消息")]
        incoming = base + [message(f"@示例助手 新问题{i}") for i in range(20)]
        replies = []
        future = Future()
        future.set_result("正文")

        def clicked(**_):
            replies.append(message(value.Value))
            value.Value = ""

        invoke.Invoke.side_effect = clicked
        with patch.object(watcher.ctypes, "windll", create=True), patch.object(watcher, "group_is_open", return_value=True), patch.object(watcher, "monotonic", side_effect=lambda: clock.now), patch.object(watcher, "group_snapshot", side_effect=lambda *_: (9, base if clock.now == 0 else incoming + replies)), patch.object(watcher, "generate", return_value=future) as submit:
            watcher.watch_group("示例群", "示例助手", ui, None, None, Mock(), clock, Mock(), True, False, True)
        self.assertEqual(sum(row.name == watcher.BUSY_REPLY for row in replies), 1)
        self.assertEqual(submit.call_count, 6)

    def test_late_foreground_and_draft_preserve_reply_without_refilling(self):
        value = Mock(IsReadOnly=False, Value="用户草稿")
        edit = Mock()
        edit.Exists.return_value = True
        edit.GetPattern.return_value = value
        button = Mock(IsEnabled=True)
        button.Exists.return_value = True
        button.GetPattern.return_value = None
        button.GetClickablePoint.return_value = (11, 22, True)
        root = Mock()
        root.Control.return_value = edit
        root.ButtonControl.return_value = button
        ui = Mock()
        ui.ControlFromHandle.return_value = root
        ui.GetForegroundWindow.return_value = 9
        delivery = watcher.Delivery(watcher.Question("题目", 60), "回答")

        def fill(text):
            value.Value = text
            ui.GetForegroundWindow.return_value = 7

        value.SetValue.side_effect = fill
        with patch.object(watcher, "monotonic", return_value=0), patch.object(watcher, "group_is_open", return_value=True), patch.object(watcher, "prepare_button_click", return_value=(11, 22)), patch.object(watcher, "click_at_cursor") as click:
            with self.assertRaises(watcher.ReplyDeferred):
                watcher.send_reply(ui, 9, "示例群", delivery, Event())
            value.SetValue.assert_not_called()
            value.Value = ""
            with self.assertRaises(watcher.ReplyDeferred):
                watcher.send_reply(ui, 9, "示例群", delivery, Event())
            click.assert_not_called()
            ui.GetForegroundWindow.return_value = 9
            self.assertTrue(watcher.send_reply(ui, 9, "示例群", delivery, Event()))
        value.SetValue.assert_called_once_with("回答")
        click.assert_called_once_with(ui, button, 11, 22)
        self.assertTrue(delivery.attempted)

    def test_model_failure_and_unconfirmed_send_do_not_end_listener(self):
        clock = WatchClock(22)
        ui = SimpleNamespace(GetForegroundWindow=lambda: 3)
        history = [message("旧消息")]
        incoming = history + [message("@示例助手 第一题"), message("@示例助手 第一题"), message("@示例助手 第二题")]
        generated = []
        sent = []
        logger = Mock()

        def generate(_answer, text):
            generated.append(text)
            future = Future()
            if len(generated) == 1:
                future.set_exception(backend.ModelError("余额不足", status=402))
            else:
                future.set_result("第二题答案")
            return future

        def send(_ui, _hwnd, _group, delivery, _stopped, _background):
            sent.append(delivery.text)
            delivery.attempted = True
            return True

        with patch.object(watcher, "monotonic", side_effect=lambda: clock.now), patch.object(watcher, "group_snapshot", side_effect=lambda *_: (3, history if clock.now == 0 else incoming)), patch.object(watcher, "generate", side_effect=generate), patch.object(watcher, "send_reply", side_effect=send):
            result = watcher.watch_group("示例群", "示例助手", ui, None, None, logger, clock, Mock(), True, False)
        self.assertEqual(result, 0)
        self.assertEqual(generated, ["第一题", "第二题"])
        self.assertEqual(len(sent), 2)
        self.assertIn("暂时无法回答", sent[0])
        self.assertIn("第二题答案", sent[1])

    def test_queue_capacity_expiration_and_group_rate_cap(self):
        base = [message("旧消息")]
        incoming = base + [message(f"@示例助手 新题{i}") for i in range(20)]
        for clock, expected in ((WatchClock(50), 6), (WatchClock(155, 10), 0)):
            generated = []

            def generate(_answer, question):
                generated.append(question)
                future = Future()
                future.set_result("回答")
                return future

            def snapshot(*_):
                if clock.now == 0:
                    return 3, base
                if not expected and 10 < clock.now < 140:
                    return None
                return 3, incoming

            if not expected:
                def blocked_generate(_answer, question):
                    return Future()
            else:
                blocked_generate = generate
            with patch.object(watcher, "monotonic", side_effect=lambda: clock.now), patch.object(watcher, "group_snapshot", side_effect=snapshot), patch.object(watcher, "generate", side_effect=blocked_generate) as submit, patch.object(watcher, "send_reply", return_value=True):
                watcher.watch_group("示例群", "示例助手", Mock(), None, None, Mock(), clock, Mock(), False, False)
            self.assertEqual(len(generated), expected)
            self.assertEqual(submit.call_count, expected or 1)


if __name__ == "__main__":
    unittest.main()
