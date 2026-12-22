"""방법론을 골라 같은 조건으로 학습시키고 결과를 파일로 남긴다.

    .venv/Scripts/python.exe -X utf8 rl/train.py                                       # 전부: 9개 방법 × 9개 목표 × 시드 5개
    .venv/Scripts/python.exe -X utf8 rl/train.py --algos ppo,mcts --goals z3,d1 --seeds 2 --budget 10000 --name try

예산(--budget)은 시뮬레이터에 내린 명령 수다. 모든 방법에 똑같이 준다. 학습 하나를 새 프로세스 하나에서 돌려 같은 시드면 결과가 같다.
결과: rl/runs/<이름>/jobs/<방법>_<목표>_<시드>.json. 이미 있는 것은 건너뛰므로 끊겨도 이어서 돌릴 수 있다.
"""
import argparse
import json
import multiprocessing as mp
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from buildenv import goal_name, parse_goal, text  # noqa: E402

GOALS = "z1,z2,z3,z4,z5,d1,d2,d3,z2d2"
METHODS = "random,beam,qtable,dqn,reinforce,a2c,ppo,risk,mcts"
NO_SEED = {"beam"}                     # 난수를 쓰지 않아 한 번만 돌린다


def job(a):
    from algos import run
    path, algo, goal, seed, budget = a
    out, seen = run(algo, goal, seed, budget)
    out["seen"] = [["".join(map(str, s)), e] for s, e in seen.items()]          # 행동 번호는 모두 한 자리다
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_text(json.dumps(out), encoding="utf-8")
    tmp.replace(path)
    out.pop("seen")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--algos", default=METHODS)
    ap.add_argument("--goals", default=GOALS, help="z3 = 질럿 3기, d1 = 드라군 1기, z2d2 = 둘 다")
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--budget", type=int, default=40000)
    ap.add_argument("--reference", type=int, default=400000, help="기준 해를 찾는 긴 빔 탐색의 예산. 0 이면 하지 않는다")
    ap.add_argument("--jobs", type=int, default=7)
    ap.add_argument("--name", default="main")
    a = ap.parse_args()
    algos = a.algos.split(",")
    if unknown := set(algos) - set(METHODS.split(",")):
        ap.error(f"모르는 방법: {', '.join(unknown)} (고를 수 있는 것: {METHODS})")
    out = HERE / "runs" / a.name / "jobs"
    out.mkdir(parents=True, exist_ok=True)
    todo = []
    for g in a.goals.split(","):
        goal = parse_goal(g)
        if a.reference:
            todo.append((str(out / f"reference_{goal_name(*goal)}_0.json"), "beam", goal, 0, a.reference))
        for algo in algos:
            for seed in range(1 if algo in NO_SEED else a.seeds):
                todo.append((str(out / f"{algo}_{goal_name(*goal)}_{seed}.json"), algo, goal, seed, a.budget))
    todo = [j for j in todo if not Path(j[0]).exists()]
    print(f"{len(todo)}개 학습, 동시에 {a.jobs}개 → {out}", flush=True)
    t = time.time()
    with mp.Pool(a.jobs, maxtasksperchild=1) as pool:
        for n, r in enumerate(pool.imap_unordered(job, todo, chunksize=1), 1):
            print(f"[{n}/{len(todo)} {time.time() - t:.0f}s] {goal_name(*r['goal'])} {r['algo']} 시드 {r['seed']}: 최고 {r['best']}, 학습된 정책 {r['greedy']}, "
                  f"{r['games']}판 {r['seconds']}초 | {text(r['best_seq'] or [])}", flush=True)


if __name__ == "__main__":
    main()
