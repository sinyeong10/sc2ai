"""작은 경우에서 방향이 맞는지 본다: 게임 중간의 상태에서 증명된 최적과 계획기, 시뮬레이터를 견준다. 결과: rl/results/small-check.json

    .venv/Scripts/python.exe -X utf8 rl/small_check.py --states 40          # g++ 가 PATH 에 있어야 한다. 4분 안팎

1. 중간 상태를 만든다. 절반은 무작위 명령열의 앞부분, 절반은 빌드 책대로 가다가 목표가 바뀐 순간이다.
2. 거기서 질럿 1~3기 또는 드라군 1~2기를 더 뽑는 목표를 준다. 계획기는 게임 화면에서 알 수 있는 관측만 받는다.
3. rl/proof/ 의 탐색으로 그 상태에서 이보다 빠른 순서가 없는 완성 시각을 구한다. 이것이 정답이다.
4. 계획기의 순서를 OpenBW 에서 돌린 시각과 정답의 차이를 잰다.
5. 증명하느라 돌린 판 전부로, 수식과 경량 시뮬레이터가 순서들의 빠르기를 맞게 가리는지 잰다.
"""
import argparse
import json
import random
import statistics as st
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "proof")]
import book  # noqa: E402
import formula  # noqa: E402
import planner_check as pc  # noqa: E402
import prove  # noqa: E402
from buildenv import goal_name, play  # noqa: E402

OUT = HERE / "results" / "small-check.json"
METHODS = ("live", "formula", "expsim", "engine")
SEED = 1


def states(count, seed):
    """(어디서 왔나, 앞부분, 더 뽑을 유닛, 수)"""
    rng, out = random.Random(seed), []
    pages = book.load()["starts"][book.TILES[0]]
    for p, unit, _ in pc.states(count // 2, seed):
        out.append(("random", p, unit, rng.randint(1, 3 if unit == 3 else 2)))
    while len(out) < count:
        seq = tuple(map(int, pages[rng.choice(sorted(pages))]["seq"]))
        unit = rng.choice((3, 7))
        out.append(("book", seq[:rng.randint(2, min(len(seq) - 1, 16))], unit, rng.randint(1, 3 if unit == 3 else 2)))
    return list(dict.fromkeys(out))


def judge(job):
    """증명하느라 돌린 판들의 (수식이 본 시각, 시뮬레이터가 본 시각, OpenBW 의 시각)"""
    goal, prefix, obs, games = job
    c = formula.constants()
    at = formula.resume(c, obs)
    at.done = max([at.done, *at.due.values()])      # 여기의 목표는 앞부분에서 시킨 다른 유닛까지 센다
    return [(formula.end_of(tuple(map(int, s[len(prefix):])), c, start=at), play(goal, list(map(int, s)))[0], end) for s, end in games]


def order(rows, k):
    """같은 상태의 두 순서 가운데 어느 쪽이 빠른지 맞힌 비율. OpenBW 에서 24프레임(1초) 넘게 차이 나는 짝만 센다."""
    right = pairs = 0
    for i, a in enumerate(rows):
        for b in rows[:i]:
            if abs(a[2] - b[2]) > 24:
                pairs += 1
                right += (a[k] - b[k]) * (a[2] - b[2]) > 0
    return right, pairs


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--states", type=int, default=40)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--jobs", type=int, default=10)
    ap.add_argument("--seconds", type=float, default=45, help="상태 하나의 증명에 쓸 시간")
    args = ap.parse_args()
    prove.compile_("search", ["-O2"]), prove.facts()
    S = states(args.states, args.seed)
    goals = [(p.count(3) + n * (u == 3), p.count(7) + n * (u == 7)) for _, p, u, n in S]
    seen = pc.run([(g, s[1], len(s[1])) for g, s in zip(goals, S)], args.jobs)
    keep = [i for i, x in enumerate(seen) if x[0] and x[0].accepted]     # 앞부분부터 실행되지 않는 명령열은 뺀다
    S, goals, seen = [S[i] for i in keep], [goals[i] for i in keep], [seen[i][0] for i in keep]
    todo = [(m, p, o, u, n, g) for (_, p, u, n), o, g in zip(S, seen, goals) for m in METHODS]
    with ProcessPoolExecutor(args.jobs) as ex:
        plans = list(ex.map(pc.solve, todo))
    text = ["".join(map(str, (*j[1], *seq))) for j, (_, seq, _) in zip(todo, plans)]
    k, t0 = len(METHODS), time.time()

    def truth(i):
        first = [s for s, (end, seq, _) in zip(text[i * k:i * k + k], plans[i * k:i * k + k]) if seq]
        try:
            return prove.prove(goal_name(*goals[i]), SEED, args.seconds, 1, log=lambda *a, **b: None, prefix="".join(map(str, S[i][1])), first=first)
        except (RuntimeError, prove.subprocess.CalledProcessError) as e:
            return {"state": "error", "error": str(e)[:300]}

    with ThreadPoolExecutor(args.jobs) as ex:
        got = []
        for i, r in enumerate(ex.map(truth, range(len(S)))):
            got.append(r)
            print(f"{time.time() - t0:4.0f}초 {i + 1}/{len(S)} {S[i][0]:6} {''.join(map(str, S[i][1])):16} +{S[i][3]}{pc.UNIT[S[i][2]]:8} {r['state']} {r.get('best')} {r.get('games')}판 {r.get('error', '')}", flush=True)
    rows, jobs = [], []
    for i, (kind, p, u, n) in enumerate(S):
        prefix, r = "".join(map(str, p)), got[i]
        if r["state"] == "error":
            rows.append({"kind": kind, "prefix": prefix, "unit": pc.UNIT[u], "n": n, **r})
            continue
        name = f"{goal_name(*goals[i])}-{SEED}-at-{prefix}.txt"
        ends = {x[0]: x[1] for x in map(json.loads, (prove.WORK / name).read_text(encoding="utf-8").splitlines())}
        row = {"kind": kind, "prefix": prefix, "unit": pc.UNIT[u], "n": n, "from": seen[i].frame, **{x: r[x] for x in ("state", "best", "bound", "games", "seq")}}
        for j, m in enumerate(METHODS):
            end, seq, sec = plans[i * k + j]
            row[m] = {"plan": end and round(end), "openbw": ends.get(text[i * k + j]) if seq else None, "seq": "".join(map(str, seq)), "seconds": round(sec, 2)}
        rows.append(row)
        jobs.append((goals[i], prefix, seen[i], [(s, e) for s, e in ends.items() if e and s.startswith(prefix)]))
    with ProcessPoolExecutor(args.jobs) as ex:
        judged = list(ex.map(judge, jobs))
    summary = {"states": len(rows), "closed": sum(r["state"] == "closed" for r in rows), "error": sum(r["state"] == "error" for r in rows)}
    for state, note in (("closed", "정답을 증명한 상태"), ("open", "증명을 끝내지 못해, 찾은 것 가운데 가장 빠른 것과 견준 상태")):
        part = [r for r in rows if r["state"] == state]
        print(f"{note} {len(part)}개")
        for m in METHODS if part else ():
            ok = [r for r in part if r[m]["openbw"]]
            late = [r[m]["openbw"] - r["best"] for r in ok]
            summary[f"{state}_{m}"] = {"failed": len(part) - len(ok), "same": sum(x == 0 for x in late), "of": len(late), "within_24": sum(x <= 24 for x in late),
                                       "late_mean": round(st.mean(late), 1), "late_max": max(late), "late_percent": round(100 * sum(late) / sum(r["best"] - r["from"] for r in ok), 2),
                                       "seconds_max": max(r[m]["seconds"] for r in part)}
            print("   ", m, summary[f"{state}_{m}"])
    for name, c in (("formula", 0), ("engine", 1)):
        full = [[g for g in x if g[0] and g[1]] for x in judged]
        right, pairs = map(sum, zip(*(order(x, c) for x in full)))
        err = [g[2] - g[c] for x in full for g in x]
        pick = [min(x, key=lambda g: g[c])[2] - min(g[2] for g in x) for x in full if x]      # 돌려 본 순서 가운데 이것이 가장 빠르다고 본 것을 고르면
        summary["judge_" + name] = {"games": len(err), "error_mean": round(st.mean(err), 1), "error_abs": round(st.mean(map(abs, err)), 1), "error_sd": round(st.pstdev(err), 1),
                                    "pairs": pairs, "right_percent": round(100 * right / pairs, 1), "pick_late_mean": round(st.mean(pick), 1), "pick_late_max": max(pick)}
        print("판단", name, summary["judge_" + name])
    print({x: summary[x] for x in ("states", "closed", "error")})
    OUT.write_text(json.dumps({"seed": args.seed, "summary": summary, "rows": rows}, ensure_ascii=False, indent=0) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
