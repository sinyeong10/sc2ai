"""프로토스의 모든 유닛을 게임 중간의 상태에서 뽑아 본다. OpenBW 로 확인한다. 결과: rl/results/unit-check*.json

    .venv/Scripts/python.exe -X utf8 rl/unit_check.py              # 유닛 13종 x 상태 3개. 처음은 5분 안팎, 그다음부터는 새로 나온 순서만 돌려 1분 안팎

상태 = 다른 유닛을 뽑으러 가던 도중. 그래서 있는 건물과 자원이 제각각이다. 거기서 유닛 1~2기를 더 뽑는 계획을 받아 이어서 실행한다.
    formula   수식 (rl/formula.py 의 solve). 게임 화면에서 알 수 있는 관측만 받는다
    chain     최적화 없이 빠진 건물을 순서대로 짓고 뽑는 것 (bridge/live/planner.py). 기준선
    best      수식의 상위 후보와 그 이웃, 그리고 지금까지 같은 상태에서 돌려 본 모든 순서 가운데 OpenBW 에서 가장 빠른 것. 증명된 최적은 아니다
상태는 rl/unit_states.json 에 고정해 둔다. 계획기를 고쳐도 같은 상태에서 견주기 위해서다. 없는 시드를 주면 새로 뽑아 더한다.
"""
import argparse
import json
import pickle
import random
import statistics as st
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "bridge")]
import formula  # noqa: E402
from env import make_env  # noqa: E402
from openbw_backend import BIN  # noqa: E402
from live import planner  # noqa: E402
from sc1_tech import NAME, UNITS  # noqa: E402

OUT, STATES = HERE / "results", HERE / "unit_states.json"
CACHE, DLL = HERE / "runs" / "unit-cache.pickle", BIN / "BuildExecutor.dll"


def draft(job):
    """상태 하나: (앞부분, 뽑을 유닛, 수)"""
    unit, k, seed = job
    rng = random.Random(seed * 1000 + unit * 10 + k)
    other = rng.choice([a for a in UNITS if a != unit])
    seq = formula.solve({other: rng.randint(1, 3)}, climbs=1)[1]
    return seq[:rng.randint(2, len(seq) - 1)], unit, rng.randint(1, 2)


def states(ex, seed, count):
    """유닛마다 상태 count 개"""
    known = json.loads(STATES.read_text(encoding="utf-8")) if STATES.exists() else {}
    if len(known.get(str(seed), ())) < count * len(UNITS):
        known[str(seed)] = [["".join(chr(65 + a) for a in p), u, n] for p, u, n in ex.map(draft, [(u, k, seed) for k in range(count) for u in UNITS])]
        STATES.write_text(json.dumps(known, indent=0) + "\n", encoding="utf-8", newline="\n")
    return sorted(((tuple(ord(x) - 65 for x in p), u, n) for p, u, n in known[str(seed)][:count * len(UNITS)]), key=lambda s: s[1])


def goal_of(prefix, unit, n):
    return {unit: prefix.count(unit) + n}


def run(jobs, workers, start):
    """jobs = [(목표, 명령열, 앞부분 길이)] → [(앞부분 끝의 관측, 완성 프레임, 오류)]"""
    # 같은 실행기로 돌린 판은 다시 돌리지 않는다. 게임은 시드가 같으면 늘 같다
    old = pickle.loads(CACHE.read_bytes()) if CACHE.exists() else {}
    key = lambda job: (DLL.stat().st_mtime, start, tuple(sorted(job[0].items())), tuple(job[1]), job[2])
    out = [old.get(key(j)) for j in jobs]
    left, lock = iter([(i, j) for i, j in enumerate(jobs) if out[i] is None]), threading.Lock()

    def work(_):
        with make_env("sc1-openbw", start_player=start) as env:
            while True:
                with lock:
                    i, job = next(left, (None, None))
                if job is None:
                    return
                goal, seq, cut = job
                o, mid = env.reset(0, units=goal, seed=1), None
                for k, a in enumerate(seq):
                    o = env.step(a)
                    if k + 1 == cut:
                        mid = o
                    if o.done or not o.accepted:
                        break
                out[i] = mid, o.end_frame, o.error

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, range(min(workers, out.count(None)))))
    now = DLL.stat().st_mtime
    old = {k: v for k, v in old.items() if k[0] == now}
    old.update({key(j): x for j, x in zip(jobs, out)})
    CACHE.write_bytes(pickle.dumps(old))
    return out


def played(start, prefix, unit, n):
    """이 상태에서 지금까지 돌려 본 순서들: {순서: (완성 프레임, 오류)}"""
    now, goal, k = DLL.stat().st_mtime, tuple(goal_of(prefix, unit, n).items()), len(prefix)
    return {key[3][k:]: x[1:] for key, x in pickle.loads(CACHE.read_bytes()).items() if key[:3] == (now, start, goal) and key[3][:k] == prefix and len(key[3]) > k}


def snapshot(o):
    """관측을 chain 이 읽는 스냅샷 꼴로"""
    return {"buildings": o.extra["buildings"], "units": o.extra["units"], "supply_total": o.state[3], "supply_used": o.state[2], "supply_in_use": o.extra["supply_issued"]}


def plan(job):
    o, unit, n = job
    c, t = formula.constants(), time.time()
    at = formula.resume(c, o)
    end, seq = formula.solve({unit: n}, c, start=at)
    sec = time.time() - t
    return end, seq, sec, formula.ranked({unit: n}, c, start=at)[:12], tuple(planner.plan_chain(snapshot(o), NAME[unit], n, t).actions)


def near(job):
    """가장 빠른 순서의 이웃 가운데 수식이 좋게 보는 것"""
    o, unit, n, seq, k = job
    c = formula.constants()
    at = formula.resume(c, o)
    out = [(formula.end_of(s, c, start=at) or formula.NEVER, len(s), s) for s in set(formula.neighbours(seq, formula.moves({unit: n}, at)))]
    return [s for e, _, s in sorted(out)[:k] if e < formula.NEVER]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--states", type=int, default=3, help="유닛마다의 상태 수")
    ap.add_argument("--near", type=int, default=12, help="상태마다 더 돌려 볼 이웃 순서의 수")
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--jobs", type=int, default=10)
    ap.add_argument("--start", type=int, default=0)
    args = ap.parse_args()
    t0 = time.time()
    with ProcessPoolExecutor(args.jobs) as ex:
        S = states(ex, args.seed, args.states)
        seen = run([(goal_of(*s), s[0], len(s[0])) for s in S], args.jobs, args.start)
        lost = [i for i, x in enumerate(seen) if not x[0] or not x[0].accepted]
        S, seen = [s for i, s in enumerate(S) if i not in lost], [x[0] for i, x in enumerate(seen) if i not in lost]
        plans = list(ex.map(plan, [(o, u, n) for o, (_, u, n) in zip(seen, S)]))
        print(f"{time.time() - t0:.0f}초 상태 {len(S)}개, 앞부분이 실행되지 않아 뺀 것 {len(lost)}", flush=True)
        table = [{} for _ in S]

        def play(want):
            jobs = [(i, s) for i, line in enumerate(want) for s in dict.fromkeys(line) if s not in table[i]]
            for (i, s), (_, end, err) in zip(jobs, run([(goal_of(*S[i]), (*S[i][0], *s), 0) for i, s in jobs], args.jobs, args.start)):
                table[i][s] = end, err
            for t, s in zip(table, S):
                t.update(played(args.start, *s))
            print(f"{time.time() - t0:.0f}초 {len(jobs)}판", flush=True)

        play([[p[1], p[4], *p[3]] for p in plans])
        top = [min((s for s in t if t[s][0]), key=lambda s: t[s][0], default=None) for t in table]
        play(list(ex.map(near, [(o, u, n, s or (), args.near if s else 0) for o, (_, u, n), s in zip(seen, S, top)])))
    rows, c = [], formula.constants()
    for (prefix, unit, n), o, (end, seq, sec, _, chain), t in zip(S, seen, plans, table):
        top = min((s for s in t if t[s][0]), key=lambda s: t[s][0])
        rows.append({"unit": NAME[unit], "n": n, "prefix": list(prefix), "from": o.frame, "plan": round(end), "seconds": round(sec, 2), "formula": t[seq][0], "chain": t[chain][0],
                     "best": t[top][0], "games": len(t), "seq": list(seq), "best_seq": list(top),
                     "best_plan": round(formula.end_of(top, c, start=formula.resume(c, o)) or formula.NEVER), "error": t[seq][1], "chain_error": t[chain][1]})
    print("| 유닛 | 계획 실패 | 수식 예측의 오차(평균 / 최대) | 찾은 최고보다 늦음(평균 / 최대) | 최적화 없는 순서가 늦음(평균) |\n|---|---|---|---|---|")
    summary = {}
    for name in [*(NAME[u] for u in UNITS), "all"]:
        part = [r for r in rows if name in (r["unit"], "all")]
        ok = [r for r in part if r["formula"]]
        if not ok:
            print(name, "계획이 모두 실패", [r["error"] for r in part])
            continue
        err, late = [r["formula"] - r["plan"] for r in ok], [r["formula"] - r["best"] for r in ok]
        base = [r["chain"] - r["best"] for r in ok if r["chain"]]
        summary[name] = {"states": len(part), "failed": len(part) - len(ok), "error_mean": round(st.mean(err), 1), "error_max": max(map(abs, err)), "late_mean": round(st.mean(late), 1), "late_max": max(late),
                         "late_percent": round(100 * sum(late) / sum(r["best"] - r["from"] for r in ok), 2), "chain_failed": sum(not r["chain"] for r in ok),
                         "chain_late_mean": round(st.mean(base), 1) if base else None, "seconds_max": max(r["seconds"] for r in part)}
        x = summary[name]
        print(f"| {name} | {x['failed']}/{x['states']} | {x['error_mean']} / {x['error_max']} | {x['late_mean']} / {x['late_max']} | {x['chain_late_mean']} |")
    print(summary["all"])
    name = "unit-check.json" if (args.seed, args.start) == (2026, 0) else f"unit-check-{args.seed}-p{args.start + 1}.json"
    (OUT / name).write_text(json.dumps({"seed": args.seed, "start_player": args.start, "summary": summary, "rows": rows}, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"{time.time() - t0:.0f}초")


if __name__ == "__main__":
    main()
