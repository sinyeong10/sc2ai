"""게임 중간의 상태에서 다음 명령을 정하는 계획기들을 OpenBW 에서 견준다. 결과: rl/results/planner/check-p1.json

    .venv/Scripts/python.exe -X utf8 rl/planner_check.py --states 60

상태 = 무작위 명령열의 앞부분을 OpenBW 에서 실행한 순간. 거기서 질럿 또는 드라군 n 기를 더 뽑는 계획을 받아 이어서 실행하고,
모두 완성된 프레임을 잰다. 계획기는 게임 화면에서 알 수 있는 관측만 받는다. engine 만은 명령열을 처음부터 다시 돌린 정확한 상태를 쓴다(기준선).
    before    2026-12-23 까지 라이브 어시스턴트가 쓰던 계획기 (ExpSim + 빔 800). 넥서스 대기열의 인구를 두 번 셌다
    expsim    같은 계획기에서 그 오류를 고친 것
    formula   수식 (rl/formula.py)
    engine    경량 시뮬레이터 + 빔. 명령 20,000개
    live      라이브 어시스턴트의 차례: 책에 있는 상태면 책, 아니면 수식 (small_check.py 만 쓴다)
"""
import argparse
import json
import random
import statistics as st
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "bridge"), str(HERE.parent / "bridge" / "tools")]
import algos  # noqa: E402
import book  # noqa: E402
import expansion_estimate as ee  # noqa: E402
import formula  # noqa: E402
import sc1_sim as ss  # noqa: E402
from buildenv import ACTIONS, BuildOrderEnv  # noqa: E402
from env import make_env  # noqa: E402
from record_sc1 import make_sequences  # noqa: E402

OUT = HERE / "results" / "planner"
METHODS = ("before", "expsim", "formula", "engine")
UNIT = {3: "zealot", 7: "dragoon"}


def expsim(obs, unit, n, before):
    """bridge/live/planner.py 의 plan_goal 과 같은 설정"""
    sim = ee.exp_from_snapshot(dict(ss.DEFAULT_PARAMS), obs, UNIT[unit], n)
    if before:
        sim.supply_used += obs.extra["nexus_queue"]
    workers = obs.state[4] + obs.extra["nexus_queue"]
    top, _ = ee.beam_from(sim, UNIT[unit], n, width=800, max_new_gates=4, max_new_workers=max(0, min(12, 16 - workers)))
    return top[0][0], [unit if a == 3 else a for a in top[0][1]]


def engine(prefix, unit, n, goal, budget=20000):
    env = BuildOrderEnv(*goal)
    env.max_gates = 8
    for a in prefix:
        env.step(ACTIONS.index(a))
    rec = algos.Recorder(goal, budget)
    width, level = 40, [env]
    while level:
        nxt = []
        for e0 in level:
            for i, ok in enumerate(e0.mask()):
                if ok and rec.steps < budget:
                    e = e0.copy()
                    rec.step(e, i)
                    if not e.done:
                        nxt.append(e)
        level = sorted(nxt, key=algos.estimate)[:width]
    return rec.best, (rec.best_seq or prefix)[len(prefix):]      # 명령 수나 건물 수의 제한에 걸리면 답이 없다


def solve(job):
    method, prefix, obs, unit, n, goal = job
    t = time.time()
    page = book.find(book.load(), book.TILES[0], f"{'z' if unit == 3 else 'd'}{prefix.count(unit) + n}", [prefix.count(a) for a in book.KINDS], obs.frame) if method == "live" else None
    if page:
        end, seq = page[2], page[0]
    elif method in ("formula", "live"):
        c = formula.constants()
        end, seq = formula.T(*((n, 0) if unit == 3 else (0, n)), c, start=formula.resume(c, obs))
    elif method == "engine":
        end, seq = engine(prefix, unit, n, goal)
    else:
        end, seq = expsim(obs, unit, n, method == "before")
    return end, list(map(int, seq)), time.time() - t


def states(count, seed):
    """(앞부분, 더 뽑을 유닛, 수). 명령열은 기록에 쓰지 않은 난수로 만든다."""
    rng, out = random.Random(seed), []
    for z, d, seq in make_sequences(count, seed):
        cut = rng.randint(3, max(3, min(len(seq) - 1, 16)))
        unit = 7 if d and rng.random() < 0.7 else 3
        out.append((tuple(seq[:cut]), unit, rng.randint(1, 6 if unit == 3 else 4)))
    return out


def run(jobs, workers, start=0):
    """jobs = [(목표, 명령열, 앞부분 길이)]. OpenBW 에서 돌려 (앞부분 끝의 관측, 완성 프레임, 오류)를 순서대로 돌려준다."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    left, lock, out = iter(enumerate(jobs)), threading.Lock(), [None] * len(jobs)

    def work(_):
        with make_env("sc1-openbw", start_player=start) as env:
            while True:
                with lock:
                    i, job = next(left, (None, None))
                if job is None:
                    return
                goal, seq, cut = job
                o, mid = env.reset(goal[0], dragoons=goal[1], seed=1), None
                for k, a in enumerate(seq):
                    o = env.step(a)
                    if k + 1 == cut:
                        mid = o
                    if o.done or not o.accepted:
                        break
                out[i] = mid, o.end_frame, o.error

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, range(workers)))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--states", type=int, default=60)
    ap.add_argument("--seed", type=int, default=777)
    ap.add_argument("--jobs", type=int, default=9)
    ap.add_argument("--start", type=int, default=0, help="시작 자리. 1 이면 상수를 재지 않은 반대쪽이다. 그 자리의 이동 시간 자료가 없으므로 engine 은 뺀다")
    args = ap.parse_args()
    names = [m for m in METHODS if m != "engine" or not args.start]
    S = states(args.states, args.seed)
    goals = [(p.count(3) + (n if u == 3 else 0), p.count(7) + (n if u == 7 else 0)) for p, u, n in S]
    seen = run([(g, p, len(p)) for g, (p, _, _) in zip(goals, S)], args.jobs, args.start)
    keep = [i for i, x in enumerate(seen) if x[0]]           # 앞부분부터 실행되지 않는 명령열(돈이나 자리가 없음)은 뺀다
    S, goals, seen = [S[i] for i in keep], [goals[i] for i in keep], [seen[i] for i in keep]
    todo = [(m, p, o[0], u, n, g) for (p, u, n), o, g in zip(S, seen, goals) for m in names]
    with ProcessPoolExecutor(args.jobs) as ex:
        plans = list(ex.map(solve, todo))
    played = run([(j[5], [*j[1], *seq], len(j[1])) for j, (_, seq, _) in zip(todo, plans)], args.jobs, args.start)
    rows = []
    for i, (p, u, n) in enumerate(S):
        row = {"prefix": "".join(map(str, p)), "unit": UNIT[u], "n": n, "from": seen[i][0].frame}
        for k, m in enumerate(names):
            (end, seq, sec), (_, real, err) = plans[len(names) * i + k], played[len(names) * i + k]
            row[m] = {"plan": end and round(end), "openbw": real, "seq": "".join(map(str, seq)), "seconds": round(sec, 2), **({"error": err} if err else {})}
        rows.append(row)
    summary = {}
    for m in names:
        ok = [r for r in rows if r[m]["openbw"]]
        best = [min(r[x]["openbw"] or 1e9 for x in names) for r in ok]
        late = [r[m]["openbw"] - b for r, b in zip(ok, best)]
        error = [r[m]["openbw"] - r[m]["plan"] for r in ok]
        summary[m] = {"failed": sum(not r[m]["openbw"] for r in rows), "late_mean": round(st.mean(late), 1), "late_max": max(late), "best": sum(x == 0 for x in late),
                      "error_mean": round(st.mean(error), 1), "error_abs": round(st.mean(map(abs, error)), 1),
                      "seconds_mean": round(st.mean(r[m]["seconds"] for r in rows), 2), "seconds_max": max(r[m]["seconds"] for r in rows)}
        print(f"{m:8} {summary[m]}")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"check-p{args.start + 1}.json").write_text(json.dumps({"start_player": args.start, "states": len(rows), "summary": summary, "rows": rows}, ensure_ascii=False, indent=0) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
