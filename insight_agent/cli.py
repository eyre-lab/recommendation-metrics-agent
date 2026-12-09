import argparse
import json


def main():
    parser=argparse.ArgumentParser(description="RecScope 2.0 推荐指标Agent")
    sub=parser.add_subparsers(dest="command",required=True)
    p=sub.add_parser("ask");p.add_argument("question");p.add_argument("--variant",choices=["baseline","rag","rag_repair"],default="rag_repair")
    p=sub.add_parser("serve");p.add_argument("--port",type=int,default=8081)
    sub.add_parser("verify")
    args=parser.parse_args()
    if args.command=="serve":
        import uvicorn
        uvicorn.run("insight_agent.api:app",host="127.0.0.1",port=args.port,workers=1)
    elif args.command=="verify":
        from .data import verify_database
        print(json.dumps(verify_database(),ensure_ascii=False,indent=2))
    else:
        from .agent import AnalyticsAgent
        a=AnalyticsAgent()
        try:print(json.dumps(a.ask(args.question,variant=args.variant),ensure_ascii=False,indent=2,default=str))
        finally:a.close()


if __name__=="__main__":main()
