"""桩交付动作：一个真实的子进程，真实写文件、真实返回退出码。

它不模拟 Codex，也不属于交付代码；存在的意义只是让
`attempt.finished.exit_code / duration_ms / checks[]` 来自真实进程，
而不是由脚本直接填一个数字。

用法：
    python stage_stub.py --out <dir> --name <file> --payload <text> --exit 2
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--deliverable", required=True)
    parser.add_argument("--kind", required=True)
    parser.add_argument("--payload", default="ok")
    parser.add_argument("--sleep", type=float, default=0.05)
    parser.add_argument("--exit", type=int, default=0)
    args = parser.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    time.sleep(max(args.sleep, 0.0))
    body = json.dumps(
        {"deliverable_id": args.deliverable, "kind": args.kind, "payload": args.payload},
        ensure_ascii=False,
    ).encode("utf-8")
    target = out / args.name
    target.write_bytes(body * 8)
    print(json.dumps({"wrote": target.name, "bytes": target.stat().st_size}))
    return args.exit


if __name__ == "__main__":
    raise SystemExit(main())
