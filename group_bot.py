import argparse
from chat_backend import ModelError, answerer_from_env, check_deepseek_balance, models_from_env
from reply_policy import PING, PONG, group_prompt


def demo():
    group = "Codex 群测试"
    nickname = "AI助手"
    cases = [
        (group, f"@{nickname}\u2005{PING}"),
        (group, PING),
        (group, f"@{nickname} 你好"),
        ("其他群", f"@{nickname}\u2005{PING}"),
    ]

    print("本地模拟。用以下示例检查群消息触发规则。")
    for source, content in cases:
        response = PONG if source == group and group_prompt(content, nickname, allow_questions=False) else ""
        print(f"[{source}] {content} → {response or '无回复'}")


def run_wechat(group, nickname, send, answer_factory=None):
    from test_xiaoq import DIRECTORY, run_visible_group

    return run_visible_group(group, nickname, answer_factory, send=send,
                             status=DIRECTORY / "group-bot.log")


def main():
    parser = argparse.ArgumentParser(description="微信群机器人测试")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--demo", action="store_true", help="模拟群消息")
    modes.add_argument("--check-deepseek-key", action="store_true", help="只查询 DeepSeek 密钥和余额状态")
    modes.add_argument("--ask", help="调用模型回答一个问题，无需打开微信")
    modes.add_argument("--list-models", action="store_true", help="查询当前接口的模型 ID")
    modes.add_argument("--group", help="指定唯一名称的测试群")
    parser.add_argument("--ai", action="store_true", help="群消息启用模型回复")
    parser.add_argument("--send", action="store_true", help="把回复发回指定群")
    parser.add_argument("--nickname", help="当前登录账号在指定群里的完整昵称")
    args = parser.parse_args()

    if args.send and not args.group:
        parser.error("--send 需要指定 --group")
    if args.ai and not args.group:
        parser.error("--ai 需要指定 --group")
    if args.nickname and not args.group:
        parser.error("--nickname 需要指定 --group")
    if args.demo:
        demo()
        return

    group = args.group.strip() if args.group is not None else None
    if group == "":
        parser.error("测试群名不能为空")
    try:
        if args.check_deepseek_key:
            if check_deepseek_balance():
                print("DeepSeek 密钥验证通过，账户可调用模型。下一步可测试回答。")
            else:
                print("DeepSeek 密钥验证通过，账户目前没有可用的 API 余额。")
        elif args.ask is not None:
            print(answerer_from_env()(args.ask.strip()))
        elif args.list_models:
            for model_id in models_from_env():
                print(model_id)
        else:
            nickname = args.nickname.strip() if args.nickname is not None else ""
            if not nickname:
                parser.error("--group 需要 --nickname，填写当前账号在群里的完整昵称")
            return run_wechat(group, nickname, args.send,
                              (lambda stopped: answerer_from_env(stopped=stopped)) if args.ai else None)
    except ModelError as exc:
        raise SystemExit(str(exc)) from None
    except KeyboardInterrupt:
        print("已停止。")


if __name__ == "__main__":
    raise SystemExit(main())
