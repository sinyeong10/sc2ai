"""라이브 어시스턴트의 제어 루프 전체를 OpenBW 에 붙여 돌린다. 계획기들을 같은 목표에서 견준다. 결과: rl/results/planner/live.json

    .venv/Scripts/python.exe -X utf8 rl/live_check.py --goals zealot:4 dragoon:3

bridge/live_run.py 와 같은 순서다: 라이브 모드를 켜고, 고정 오프닝(일꾼 4, 파일런)을 요청하고, 목표를 넣고, 12프레임마다 살핀다.
목표의 첫 계획이 아직 실행하지 않은 오프닝을 취소하고 새로 짜므로, 결과는 오프닝까지 계획기가 고른 것이다.
다른 일을 함께 돌리면 빔의 계획 시간이 늘어 빔만 늦게 나온다. 비교하는 동안에는 이것만 돌린다.
게임이 보통 속도(1초에 24프레임)로 흐르므로 한 판에 4분쯤 걸린다. 판끼리는 나란히 돈다.
"""
import argparse
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "bridge"))
import sc1_sim as ss  # noqa: E402
from env import make_env  # noqa: E402
from live.client import LiveClient  # noqa: E402
from live.controller import Controller  # noqa: E402
from live.intents import Intent  # noqa: E402

OPENING = (0, 0, 0, 0, 1)


def game(goal, planner, seed, limit=12000):
    os.environ["BUILD_EXEC_LIVE_FRAME_MS"] = "42"     # 사람이 하는 게임의 속도. 주지 않으면 있는 힘껏 돈다
    unit, n = goal.split(":")
    with make_env("sc1-openbw", seed=seed) as env:
        env.rfile.close()                      # 실행기는 한 번에 한 곳과만 이야기한다. 자리를 라이브 클라이언트에 넘긴다
        env.sock.close()
        client, logs = LiveClient(env.host, env.port), []
        ctrl = Controller(client, dict(ss.DEFAULT_PARAMS), log=lambda s: logs.append(f"{ctrl.snap['frame'] if ctrl.snap else 0} {s}"), planner=planner)
        ctrl.snap = client.observe()
        for a in OPENING:
            client.request(a)
        ctrl.handle(Intent("produce", unit, int(n), source="start", raw=goal))
        while ctrl.snap["frame"] < limit:
            t = time.time()
            ctrl.tick()
            if ctrl.snap["units"][unit]["done"] >= int(n):
                break
            time.sleep(max(0.0, 0.25 - (time.time() - t)))
        end = ctrl.snap["frame"]
        client.close()
    return {"goal": goal, "planner": planner, "seed": seed, "end": end if end < limit else None, "log": logs}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--goals", nargs="+", default=["zealot:3", "zealot:5", "dragoon:2", "dragoon:3", "dragoon:5"])
    ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2])
    ap.add_argument("--jobs", type=int, default=10)
    ap.add_argument("--planners", nargs="+", default=["beam", "formula", "book"])
    args = ap.parse_args()
    jobs = [(g, p, s) for g in args.goals for s in args.seeds for p in args.planners]
    with ProcessPoolExecutor(args.jobs) as ex:          # 판마다 프로세스를 나눈다. 한 프로세스에서 돌리면 계획 시간이 서로 섞인다
        rows = list(ex.map(game, *zip(*jobs)))
    for g in args.goals:
        print(g, {p: [r["end"] for r in rows if (r["goal"], r["planner"]) == (g, p)] for p in args.planners})
    out = HERE / "results" / "planner" / "live.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    fresh = {(r["goal"], r["planner"], r["seed"]) for r in rows}          # 이번에 돌리지 않은 판은 앞의 결과를 남긴다
    old = json.loads(out.read_text(encoding="utf-8")) if out.exists() else []
    rows = sorted([r for r in old if (r["goal"], r["planner"], r["seed"]) not in fresh] + rows, key=lambda r: (r["goal"], r["planner"], r["seed"]))
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
