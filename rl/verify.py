"""학습에서 나온 명령열을 OpenBW 에서 확인한다. 판마다의 상태와 완성 시각은 rl/runs/<이름>/openbw.jsonl 에 쌓인다.

    .venv/Scripts/python.exe -X utf8 rl/verify.py --name main

1. 방법마다 찾은 최고 명령열과 학습된 정책의 명령열을 모두 시드 3개로 돌린다.
2. 목표마다 시뮬레이터 순위가 높은 명령열 --screen 개를 시드 하나로 돌리고, 그중 빠른 --top 개를 시드 3개로 돌린다.
   시뮬레이터가 조금씩 틀려서 놓친 것을 찾기 위해서다.
3. OpenBW 에서 가장 빠른 명령열에서 한 군데만 바꾼 명령열을 모두 돌려, 더 빠른 것이 없을 때까지 되풀이한다(--rounds).
4. 가장 빠른 --finalists 개를 시드 16개로 돌려 평균이 가장 빠른 것을 고른다.
결과 요약: rl/runs/<이름>/verify.json
"""
import argparse
import json
import statistics
import time
from pathlib import Path

from buildenv import ACTIONS, HERE_RUNS, goal_name, goal_text, play, text
from games import SEEDS, openbw, read

MORE = tuple(range(3, 16))


def neighbours(goal, seq, slack):
    """하나 빼기, 하나 넣기, 하나 바꾸기, 두 자리 맞바꾸기. 시뮬레이터에서 최고보다 slack 프레임 넘게 느린 것은 뺀다."""
    seq, out = tuple(seq), set()
    acts = [a for a in ACTIONS if goal[1] or a not in (5, 6, 7)]
    for i in range(len(seq) + 1):
        out |= {seq[:i] + (a,) + seq[i:] for a in acts if a not in (3, 7)}
        if i < len(seq):
            out.add(seq[:i] + seq[i + 1:])
            out |= {seq[:i] + (a,) + seq[i + 1:] for a in acts}
            for j in range(i + 1, len(seq)):
                s = list(seq)
                s[i], s[j] = s[j], s[i]
                out.add(tuple(s))
    out.discard(seq)
    base, keep = play(goal, seq)[0], []
    for s in out:
        end, times = play(goal, s)
        if end is not None and len(times) == len(s) and (base is None or end <= base + slack):
            keep.append((end, s))
    return [s for _, s in sorted(keep)]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", default="main")
    ap.add_argument("--goals", help="쉼표로 이은 목표. 없으면 학습한 것 모두")
    ap.add_argument("--screen", type=int, default=400)
    ap.add_argument("--top", type=int, default=40)
    ap.add_argument("--finalists", type=int, default=8)
    ap.add_argument("--rounds", type=int, default=6)
    ap.add_argument("--slack", type=int, default=120, help="이웃을 고를 때 봐주는 시뮬레이터 오차 (프레임)")
    ap.add_argument("--jobs", type=int, default=6)
    a = ap.parse_args()
    base, t0 = HERE_RUNS / a.name, time.time()
    log = base / "openbw.jsonl"
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((base / "jobs").glob("*.json"))]
    goals = [g for g in dict.fromkeys(tuple(r["goal"]) for r in runs) if not a.goals or goal_name(*g) in a.goals.split(",")]
    done = {(tuple(r["goal"]), tuple(r["seq"]), r["seed"]): r["end"] for r in read(log)}

    def ends(goal, seqs, seeds=SEEDS):
        """명령열마다 시드별 완성 시각. 이미 돌린 판은 다시 돌리지 않는다."""
        need = [(goal, s, k) for s in dict.fromkeys(map(tuple, seqs)) for k in seeds if (goal, s, k) not in done]
        for j, r in openbw(need, a.jobs, log).items() if need else ():
            done[j] = r["end"]
        return {tuple(s): [done[goal, tuple(s), k] for k in seeds] for s in seqs}

    def fastest(table):
        ok = {s: statistics.mean(e) for s, e in table.items() if None not in e}
        return min(ok, key=lambda s: (ok[s], len(s))) if ok else None

    old = base / "verify.json"
    result = json.loads(old.read_text(encoding="utf-8")) if old.exists() else {}
    for goal in goals:
        mine = [r for r in runs if tuple(r["goal"]) == goal]
        found = {tuple(r[k]) for r in mine for k in ("best_seq", "greedy_seq") if r[k]}
        pool = {}
        for r in mine:
            for s, e in r["seen"]:
                if e is not None:
                    pool[tuple(map(int, s))] = e
        first = sorted(pool, key=lambda s: (pool[s], len(s)))[:a.screen]
        quick = {s: e[0] for s, e in ends(goal, first, SEEDS[:1]).items() if e[0] is not None}
        top = sorted(quick, key=lambda s: (quick[s], len(s)))[:a.top]
        table = ends(goal, [*found, *top])
        start = best = fastest({s: table[s] for s in table})
        trail = [[list(best), statistics.mean(table[best])]]
        rounds = 0
        for rounds in range(1, a.rounds + 1):
            near = ends(goal, neighbours(goal, best, a.slack))
            table.update(near)
            new = fastest(table)
            if statistics.mean(table[new]) >= statistics.mean(table[best]):
                break
            best = new
            trail.append([list(best), statistics.mean(table[best])])
        ok = sorted((s for s in table if None not in table[s]), key=lambda s: (statistics.mean(table[s]), len(s)))[:a.finalists]
        last = ends(goal, ok, SEEDS + MORE)
        best = fastest(last) or best
        final = last[best]
        sim = play(goal, best)[0]
        result[goal_name(*goal)] = {
            "goal": list(goal), "best": list(best), "sim": sim, "openbw": final, "trail": trail, "rounds": rounds, "screened": len(first),
            "rank_in_sim": 1 + sum(e < sim for e in pool.values()),
            "finalists": [["".join(map(str, s)), e] for s, e in last.items()],
            "table": [["".join(map(str, s)), play(goal, s)[0], e] for s, e in table.items()]}
        old.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        ok = [e for e in final if e is not None]
        print(f"[{time.time() - t0:.0f}s] {goal_text(*goal)}: OpenBW 평균 {statistics.mean(ok):.0f} (시드 16개 중 {len(ok)}개 완성, {min(ok)}~{max(ok)}), 시뮬레이터 {sim}, "
              f"명령열 {len({*first, *table})}개 확인, 이웃 탐색으로 {statistics.mean(table[start]) - trail[-1][1]:.0f} 줄임 | {text(best)}", flush=True)


if __name__ == "__main__":
    main()
