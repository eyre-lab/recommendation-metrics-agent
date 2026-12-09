import argparse
import json
from .agent import MetricsAgent


def main():
    parser = argparse.ArgumentParser(description="推荐指标分析 Agent")
    sub = parser.add_subparsers(dest="command", required=True)
    ask = sub.add_parser("ask")
    ask.add_argument("question")
    ask.add_argument("--no-repair", action="store_true")
    sub.add_parser("chat")
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    if args.command == "serve":
        from .server import serve as run
        run(port=args.port)
        return
    agent = MetricsAgent()
    if args.command == "ask":
        print(json.dumps(agent.ask(args.question, repair=not args.no_repair), ensure_ascii=False, indent=2, default=str))
    else:
        print("请输入完整日期与单个指标；/quit 退出。每轮独立解析，澄清后请重述完整问题。")
        while True:
            try: question = input("你 > ").strip()
            except (EOFError, KeyboardInterrupt): break
            if question == "/quit": break
            print(json.dumps(agent.ask(question), ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
