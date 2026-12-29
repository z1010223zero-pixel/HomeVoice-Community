import argparse
import json
from dataclasses import asdict
from pathlib import Path

from .config import load
from .router import Session


def main():
    cli = argparse.ArgumentParser(description="HomeVoice 离线模拟，同一次调用为一个会话")
    cli.add_argument("--config", type=Path, default=Path("examples/demo.json"))
    cli.add_argument("--uncertain", action="store_true", help="模拟句首缺失")
    cli.add_argument("phrases", nargs="*")
    args = cli.parse_args()
    try:
        session = Session(load(args.config))
        phrases = args.phrases or ["打开客厅灯", "关灯", "别开灯", "打开台灯",
                                    "关闭书房空调", "讲个故事", "开灯"]
        for index, phrase in enumerate(phrases, 1):
            result = session.turn(str(index), phrase, uncertain=args.uncertain)
            print(json.dumps(dict(turn=index, **asdict(result), writes=session.writes,
                                  chat_calls=session.chat_calls), ensure_ascii=False))
    except (ValueError, OSError):
        cli.error("请检查配置路径、JSON 字段和输入是否有效")


if __name__ == "__main__":
    main()
