import argparse
import ctypes
import hashlib
import os
import site
import sys
from collections import deque
from concurrent.futures import Future
from contextlib import contextmanager
from ctypes.wintypes import POINT
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread
from time import monotonic

from chat_backend import DEEPSEEK_BASE_URL, DEEPSEEK_MODEL, ModelError, answerer_from_env
from reply_policy import ASSISTANT_PREFIX, PING, PONG, group_answer, group_prompt


DIRECTORY = Path(__file__).resolve().parent
GROUP = "示例群"
NICKNAME = "示例助手"
STATUS = DIRECTORY / "xiaoq-test.log"
QUEUE_LIMIT = 8
QUESTION_TTL = 120
REQUESTS_PER_MINUTE = 6
BUSY_REPLY = ASSISTANT_PREFIX + "提问较多，部分问题可能排队、超时或未受理，请稍后再试。"
TITLE_LINE = (
    "content_view.top_content_view.title_h_view.left_v_view.left_content_v_view."
    "left_ui_.big_title_line_h_view"
)


def group_is_open(root, group):
    title = root.TextControl(AutomationId=TITLE_LINE + ".current_chat_name_label", Name=group)
    count = root.TextControl(AutomationId=TITLE_LINE + ".current_chat_count_label")
    return (
        title.Exists(maxSearchSeconds=0)
        and count.Exists(maxSearchSeconds=0)
        and count.Name.strip("()（） ").isdigit()
    )


class AmbiguousGroup(RuntimeError):
    pass


def group_snapshot(uia, windows, read_items, group):
    snapshot = None
    for hwnd, _, _ in windows():
        try:
            root = uia.ControlFromHandle(hwnd)
            if not group_is_open(root, group):
                continue
            messages = root.ListControl(AutomationId="chat_message_list")
            if not messages.Exists(maxSearchSeconds=0):
                continue
            items = read_items(messages)
            if not group_is_open(root, group):
                continue
        except Exception:
            # A tray popup or a window destroyed during enumeration is not our chat.
            continue
        if snapshot is not None and snapshot[0] != hwnd:
            raise AmbiguousGroup("存在多个匹配的群窗口，请只保留一个。")
        snapshot = hwnd, items
    return snapshot


def disable_automatic_focus(uia):
    from comtypes.client import CreateObject

    client = uia._AutomationClient.instance()
    core = client.UIAutomationCore
    automation = CreateObject(core.CUIAutomation8, interface=core.IUIAutomation2)
    automation.AutoSetFocus = False
    if automation.AutoSetFocus:
        return False
    client.IUIAutomation = automation
    client.ViewWalker = automation.RawViewWalker
    return True


def normalize_text(text):
    return (text or "").replace("\r\n", "\n").strip()


class MessageCursor:
    def __init__(self):
        self.previous = ()
        self.saved_tail = None

    def advance(self, items):
        rows = [
            (" ".join(item.name.split()), item)
            for item in items
            if item.kind == "message" and not item.name.startswith(ASSISTANT_PREFIX)
        ]
        current = tuple(name for name, _ in rows)
        if not current or current == self.previous:
            return []

        anchor = self.find_anchor(current)
        if anchor is None:
            # With no shared messages, the desktop API cannot distinguish a new
            # view from chat history. Establish a baseline without replying.
            if self.previous:
                self.saved_tail = self.previous[-1]
            self.previous = current
            return []

        old_index, new_index = anchor
        if self.saved_tail in current:
            saved_index = len(current) - 1 - current[::-1].index(self.saved_tail)
            new_index = max(new_index, saved_index)
            self.saved_tail = None
            self.previous = current
            return [item for _, item in rows[new_index + 1:]]
        if old_index < len(self.previous) - 1:
            # Rebaseline an older viewport or a recalled tail, without replaying it.
            self.saved_tail = self.previous[-1]
            self.previous = current
            return []
        new_items = [item for _, item in rows[new_index + 1:]]
        self.previous = current
        return new_items

    def find_anchor(self, current):
        positions = {}
        for index, name in enumerate(current):
            positions.setdefault(name, []).append(index)

        for old_index in range(len(self.previous) - 1, -1, -1):
            matches = positions.get(self.previous[old_index])
            if matches:
                scores = [(self.overlap(current, old_index, index), index) for index in matches]
                best = max(score for score, _ in scores)
                best_indices = [index for score, index in scores if score == best]
                # For an intact prefix, additional identical tail messages really are new.
                new_index = (best_indices[0] if best == len(self.previous) else best_indices[-1])
                return old_index, new_index
        return None

    def overlap(self, current, old_index, new_index):
        length = 0
        while old_index >= 0 and new_index >= 0 and self.previous[old_index] == current[new_index]:
            length += 1
            old_index -= 1
            new_index -= 1
        return length


def hits_button(uia, button, x, y):
    button_id = button.GetRuntimeId()
    if not button_id:
        return False
    hit = uia.ControlFromPoint(x, y)
    while hit:
        if hit.GetRuntimeId() == button_id:
            return True
        hit = hit.GetParentControl()
    return False


@contextmanager
def send_step(stage):
    try:
        yield
    except RuntimeError:
        raise
    except Exception as exc:
        detail = type(exc).__name__
        hresult = getattr(exc, "hresult", None)
        if isinstance(hresult, int):
            detail += f"，0x{hresult & 0xFFFFFFFF:08X}"
        raise RuntimeError(f"{stage}失败（{detail}）。") from None


class ReplyDeferred(RuntimeError):
    pass


@dataclass(frozen=True)
class Question:
    text: str
    expires_at: float


@dataclass
class Delivery:
    question: Question
    text: str
    draft_hwnd: int = 0
    attempted: bool = False
    verification_until: float = 0
    previous_count: int = 0


def ensure_send_target(root, group):
    if not group_is_open(root, group):
        raise ReplyDeferred(f"等待「{group}」的聊天控件恢复。")


def input_value(uia, root):
    edit = root.Control(AutomationId="chat_input_field")
    if not edit.Exists(maxSearchSeconds=0):
        return None
    value = edit.GetPattern(uia.PatternId.ValuePattern)
    return value if value and not value.IsReadOnly else None


def clear_owned_draft(uia, group, delivery, background):
    hwnd = delivery.draft_hwnd
    if not hwnd or not ctypes.windll.user32.IsWindow(ctypes.c_void_p(hwnd)):
        return True
    if not background and uia.GetForegroundWindow() != hwnd:
        return False
    root = uia.ControlFromHandle(hwnd)
    ensure_send_target(root, group)
    value = input_value(uia, root)
    if value is None:
        return False
    if normalize_text(value.Value) == normalize_text(delivery.text):
        ensure_send_target(root, group)
        if normalize_text(value.Value) == normalize_text(delivery.text):
            value.SetValue("")
        return normalize_text(value.Value) != normalize_text(delivery.text)
    return True


def draft_is_empty(uia, hwnd, group):
    try:
        root = uia.ControlFromHandle(hwnd)
        ensure_send_target(root, group)
        value = input_value(uia, root)
        return value is not None and not value.Value
    except Exception:
        return False


def prepare_button_click(uia, button):
    x, y, available = button.GetClickablePoint()
    if not available:
        bounds = button.BoundingRectangle
        x, y = (bounds.left + bounds.right) // 2, (bounds.top + bounds.bottom) // 2
    user32 = ctypes.windll.user32
    cursor = POINT()
    if (not hits_button(uia, button, x, y) or not user32.SetPhysicalCursorPos(x, y)
            or not user32.GetPhysicalCursorPos(ctypes.byref(cursor))
            or (cursor.x, cursor.y) != (x, y) or not hits_button(uia, button, x, y)):
        raise ReplyDeferred("发送按钮当前不可点，等待窗口恢复。")
    return x, y


def click_at_cursor(uia, button, x, y):
    user32 = ctypes.windll.user32
    cursor = POINT()
    if (not user32.GetPhysicalCursorPos(ctypes.byref(cursor))
            or (cursor.x, cursor.y) != (x, y) or not hits_button(uia, button, x, y)):
        raise RuntimeError("点击前鼠标位置发生变化。")
    down = uia.MouseInput(0, 0, dwFlags=uia.MouseEventFlag.LeftDown)
    up = uia.MouseInput(0, 0, dwFlags=uia.MouseEventFlag.LeftUp)
    events = (uia.INPUT * 2)(down, up)
    sent = user32.SendInput(2, events, ctypes.sizeof(uia.INPUT))
    if sent != 2:
        if sent == 1:
            uia.SendInput(up)
        raise RuntimeError("Windows 未完成发送按钮点击。")


def send_reply(uia, hwnd, group, delivery, stopped, background=False):
    if stopped.is_set():
        return False
    root = uia.ControlFromHandle(hwnd)
    ensure_send_target(root, group)
    button = root.ButtonControl(Name="发送")
    invoke = button.GetPattern(uia.PatternId.InvokePattern) if button.Exists(maxSearchSeconds=0) else None
    if uia.GetForegroundWindow() != hwnd and not (background and invoke):
        raise ReplyDeferred(f"「{group}」的发送控件暂不支持后台操作，等待窗口恢复。")
    expected = normalize_text(delivery.text)
    with send_step("读取微信输入框"):
        value = input_value(uia, root)
        if value is None:
            raise ReplyDeferred("等待微信输入框可写入。")
        draft = value.Value or ""
        if delivery.draft_hwnd:
            if delivery.draft_hwnd != hwnd or normalize_text(draft) != expected:
                raise RuntimeError("上次填入的回复已被修改、清除或发送。本条结束。")
        elif draft:
            raise ReplyDeferred(f"「{group}」输入框里已有内容，等输入框空闲后再回复。")

    with send_step("填写并核对回答"):
        ensure_send_target(root, group)
        if not (background and invoke) and uia.GetForegroundWindow() != hwnd:
            raise ReplyDeferred(f"等待「{group}」回到前台。")
        if stopped.is_set() or monotonic() >= delivery.question.expires_at:
            return False
        if (value.Value or "") != draft:
            raise ReplyDeferred("输入框刚有变化，等待下一次核对。")
        if not delivery.draft_hwnd:
            delivery.draft_hwnd = hwnd
            value.SetValue(delivery.text)
        ensure_send_target(root, group)
        if normalize_text(value.Value) != expected:
            raise RuntimeError("未能核对待发内容。请检查输入框。")

    with send_step("定位微信发送按钮"):
        button = root.ButtonControl(Name="发送")
        if not button.Exists(maxSearchSeconds=0) or not button.IsEnabled:
            raise ReplyDeferred("回答已填入，等待「发送」按钮可用。")
        invoke = button.GetPattern(uia.PatternId.InvokePattern)
        foreground = uia.GetForegroundWindow() == hwnd
        if not foreground and not (background and invoke):
            raise ReplyDeferred(f"等待「{group}」的发送控件可用。")
        point = None if invoke else prepare_button_click(uia, button)

    with send_step("点击微信发送按钮"):
        ensure_send_target(root, group)
        if (point or not background) and uia.GetForegroundWindow() != hwnd:
            raise ReplyDeferred(f"等待「{group}」回到前台。")
        if normalize_text(value.Value) != expected or not button.IsEnabled:
            raise ReplyDeferred("点击前待发文本或按钮状态发生变化。")
        if stopped.is_set() or monotonic() >= delivery.question.expires_at:
            return False
        # Even if the operation raises, the message may have been accepted.
        delivery.attempted = True
        if point:
            click_at_cursor(uia, button, *point)
        else:
            invoke.Invoke(waitTime=0)
    return True


def count_replies(items, text):
    expected = " ".join(text.split())
    matches = 0
    for item in items:
        if item.kind != "message":
            continue
        shown = " ".join(item.name.split())
        if shown == expected:
            matches += 1
            continue
        for suffix in ("...更多", "…更多", " 更多", "...", "…"):
            if shown.endswith(suffix):
                shown = shown[:-len(suffix)].rstrip()
                if shown.startswith("AI 助手") and expected.startswith(shown):
                    matches += 1
                break
        else:
            if len(shown) >= 24 and expected.startswith(shown):
                matches += 1
    return matches


def generate(answer, question):
    future = Future()

    def work():
        try:
            future.set_result(answer(question))
        except Exception as exc:
            future.set_exception(exc)

    # An in-flight network request must not keep the process alive on Stop.
    Thread(target=work, daemon=True).start()
    return future


@contextmanager
def group_lock(group):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    key = hashlib.sha256(group.encode("utf-8")).hexdigest()
    handle = kernel.CreateMutexW(None, False, "Local\\WeChatGroupAssistant." + key)
    error = ctypes.get_last_error()
    if not handle:
        raise RuntimeError(f"无法建立本机群监听锁（Windows {error}）。")
    try:
        if error == 183:
            raise RuntimeError(f"「{group}」已有一个监听程序运行。")
        yield
    finally:
        kernel.CloseHandle(handle)


def run_visible_group(group, nickname, answer_factory=None, *, send=False, once=False,
                      status=STATUS, stop_on_stdin=False):
    if not nickname or not nickname.strip():
        raise ValueError("请提供当前微信账号在群里的完整昵称。")
    os.environ["WECHAT_LOG_FILE"] = str(status)
    site.addsitedir(str(DIRECTORY / ".wechat-listener"))

    try:
        import comtypes.client
        from wx4py.core import uiautomation
        from wx4py.features.messaging.listener import (
            WECHAT_EXE_NAMES, _get_process_image_name, _read_visible_items, win32gui, win32process,
        )
        from wx4py.utils.logger import get_logger
    except ImportError as exc:
        raise SystemExit("微信模式需要 wx4py 0.2.1。安装命令见使用说明。") from exc
    # Generate missing COM bindings in memory so this also works from read-only installations.
    comtypes.client.gen_dir = None

    logger = get_logger("group_bot.xiaoq_test")
    get_logger("chat_backend")

    def desktop_windows():
        found = []
        process_names = {}

        def inspect(hwnd, _):
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
            except Exception:
                return True
            if pid not in process_names:
                process_names[pid] = os.path.basename(_get_process_image_name(pid)).lower()
            if process_names[pid] in WECHAT_EXE_NAMES:
                found.append((hwnd, "", ""))
            return True

        win32gui.EnumWindows(inspect, None)
        return found

    stopped = Event()
    if stop_on_stdin:
        def wait_for_stop():
            sys.stdin.readline()
            stopped.set()

        Thread(target=wait_for_stop, daemon=True).start()
    try:
        with group_lock(group):
            answer = answer_factory(stopped) if answer_factory else None
            try:
                background = disable_automatic_focus(uiautomation)
            except Exception:
                background = False
            if send and not background:
                logger.info("此 Windows UIA 会话无法关闭自动聚焦，发送时会等待微信回到前台。")
            logger.info("新会话。正在等待「%s」聊天控件。", group)
            return watch_group(group, nickname, uiautomation, desktop_windows,
                               _read_visible_items, logger, stopped, answer, send, once, background)
    except KeyboardInterrupt:
        logger.info("问答已停止。")
        return 0
    except (ModelError, RuntimeError) as exc:
        logger.error("「%s」启动失败。%s", group, exc)
        return 1


def watch_group(group, nickname, uia, windows, read_items, logger, stopped, answer, send, once,
                background=False):
    deadline = monotonic() + 300 if once else float("inf")
    cursor = MessageCursor()
    watching = False
    pending = deque()
    requests = deque()
    job = None
    delivery = None
    cleanup = {}
    overloaded = False
    last_notice = float("-inf")
    last_wait = ""
    last_snapshot_error = ""

    def discard_draft(reply):
        if reply and reply.draft_hwnd:
            cleanup[reply.draft_hwnd] = reply

    def retry_cleanup():
        for hwnd, reply in list(cleanup.items()):
            try:
                if clear_owned_draft(uia, group, reply, background):
                    del cleanup[hwnd]
            except Exception:
                # The original chat may be unavailable until it becomes active again.
                continue

    try:
        while not stopped.is_set() and monotonic() < deadline:
            now = monotonic()
            retry_cleanup()
            while pending and pending[0].expires_at <= now:
                pending.popleft()
                logger.info("丢弃一条已等待超过 %d 秒的提问。", QUESTION_TTL)
                overloaded = True
            while requests and requests[0] <= now - 60:
                requests.popleft()

            try:
                snapshot = group_snapshot(uia, windows, read_items, group)
                last_snapshot_error = ""
            except Exception as exc:
                detail = str(exc) if isinstance(exc, AmbiguousGroup) else type(exc).__name__
                if detail != last_snapshot_error:
                    logger.warning("读取微信界面暂时失败（%s），等待恢复。", detail)
                    last_snapshot_error = detail
                snapshot = None
            hwnd, items = snapshot or (0, [])
            if snapshot is not None:
                outstanding = {" ".join(entry.text.split()) for entry in pending}
                if job:
                    outstanding.add(" ".join(job[0].text.split()))
                if delivery:
                    outstanding.add(" ".join(delivery.question.text.split()))
                rejected = 0
                for item in cursor.advance(items):
                    text = group_prompt(item.name, nickname, allow_questions=bool(answer) and not once)
                    signature = " ".join(text.split())
                    if not text or signature in outstanding:
                        continue
                    outstanding.add(signature)
                    if len(pending) >= QUEUE_LIMIT:
                        rejected += 1
                        continue
                    pending.append(Question(text, now + QUESTION_TTL))
                if rejected:
                    logger.warning("队列已满，拒绝 %d 条新提问。", rejected)
                    overloaded = True

            ready = bool(hwnd)
            if ready != watching:
                watching = ready
                if os.environ.get("XIAOQ_STATUS_EVENTS") == "1":
                    print("XIAOQ_STATE " + ("listening" if ready else "waiting"), flush=True)
                if ready:
                    logger.info("开始监听「%s」。群友可以 @%s %s。", group, nickname,
                                "提问" if answer else "发送 /bot-ping")
                else:
                    logger.info("暂时读取不到「%s」的聊天控件，等待恢复。", group)

            if job and job[1].done():
                question, future = job
                job = None
                try:
                    response = future.result()
                except ModelError as exc:
                    logger.warning("本条模型请求失败，继续监听。%s", exc)
                    response = "这条问题暂时无法回答，可以稍后再问一次。"
                except Exception as exc:
                    logger.warning("本条模型请求失败（%s），继续监听。", type(exc).__name__)
                    response = ""
                if response and question.expires_at > now and not stopped.is_set():
                    delivery = Delivery(question, group_answer(question.text, response))
                elif response:
                    logger.info("回答已过期或监听已停止，丢弃本条回答。")

            if delivery:
                if delivery.attempted:
                    verified = (hwnd == delivery.draft_hwnd
                                and count_replies(items, delivery.text) > delivery.previous_count
                                and draft_is_empty(uia, hwnd, group))
                    if verified or now >= delivery.verification_until:
                        if verified:
                            logger.info("已在「%s」核对到新增回复。", group)
                        else:
                            logger.warning("已尝试发送，暂未核对到消息。将检查本条残留草稿，本条不会重发。")
                            discard_draft(delivery)
                        if once:
                            return 0 if verified else 1
                        delivery = None
                elif delivery.question.expires_at <= now:
                    logger.warning("待发送的回复已过期，将检查本条残留草稿。")
                    discard_draft(delivery)
                    delivery = None
                    if once:
                        return 1
                elif ready and hwnd not in cleanup:
                    if not send:
                        logger.info("预览回复 %s", delivery.text)
                        if once:
                            return 0
                        delivery = None
                    else:
                        delivery.previous_count = count_replies(items, delivery.text)
                        try:
                            if send_reply(uia, hwnd, group, delivery, stopped, background):
                                delivery.verification_until = monotonic() + 5
                            else:
                                discard_draft(delivery)
                                delivery = None
                                if once:
                                    return 0 if stopped.is_set() else 1
                        except ReplyDeferred as exc:
                            if str(exc) != last_wait:
                                logger.info("%s", exc)
                                last_wait = str(exc)
                        except Exception as exc:
                            detail = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
                            logger.warning("本条发送遇到问题。%s", detail)
                            if delivery.attempted:
                                delivery.verification_until = monotonic() + 5
                            else:
                                discard_draft(delivery)
                                delivery = None
                                if once:
                                    return 1

            if pending and len(requests) >= REQUESTS_PER_MINUTE:
                overloaded = True
            if (ready and hwnd not in cleanup and overloaded and answer and send and not once
                    and delivery is None and job is None and not stopped.is_set()
                    and now >= last_notice + 60):
                delivery = Delivery(Question("", now + 15), BUSY_REPLY)
                overloaded = False
                last_notice = now
                last_wait = ""

            if (ready and hwnd not in cleanup and pending and delivery is None and job is None
                    and not stopped.is_set()):
                question = pending[0]
                if question.text == PING:
                    delivery = Delivery(pending.popleft(), PONG)
                    last_wait = ""
                elif len(requests) < REQUESTS_PER_MINUTE:
                    question = pending.popleft()
                    requests.append(now)
                    last_wait = ""
                    logger.info("正在请求模型，后面还有 %d 条提问排队。", len(pending))
                    job = question, generate(answer, question.text)
            stopped.wait(0.75)

    finally:
        discard_draft(delivery)
        retry_cleanup()
        if cleanup:
            logger.warning("聊天控件暂不可用，助手草稿可能仍在原聊天。")

    logger.info("问答已停止。" if stopped.is_set() else "单次测试已超时。")
    return 0 if stopped.is_set() else 1


def main():
    parser = argparse.ArgumentParser(description="示例群测试与 AI 问答")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--send-pong", action="store_true", help="发一条真实 pong 并退出")
    modes.add_argument("--answer", action="store_true", help="用 DeepSeek 回答示例群里 @示例助手 的问题")
    parser.add_argument("--stop-on-stdin", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    status = Path(os.environ.get("XIAOQ_LOG_DIR") or DIRECTORY) / "xiaoq-ai.log" if args.answer else (
        DIRECTORY / "xiaoq-reply-test.log" if args.send_pong else STATUS
    )

    def configured_answer(stopped):
        return answerer_from_env(stopped=stopped, default_base_url=DEEPSEEK_BASE_URL, default_model=DEEPSEEK_MODEL)

    group = os.environ.get("XIAOQ_GROUP", GROUP).strip() if args.answer else GROUP
    nickname = os.environ.get("XIAOQ_NICKNAME", NICKNAME).strip() if args.answer else NICKNAME
    if not group or not nickname:
        parser.error("群名和群内昵称不能为空。")
    return run_visible_group(group, nickname, configured_answer if args.answer else None,
                             send=args.answer or args.send_pong, once=not args.answer,
                             status=status, stop_on_stdin=args.stop_on_stdin or args.answer and not sys.stdin.isatty())


if __name__ == "__main__":
    raise SystemExit(main())
