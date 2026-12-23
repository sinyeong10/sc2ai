"""게이트 유닛만 뽑는 목표로 모든 방법론을 같은 계산 시간에서 견준다: 강화학습 9개(rl/algos.py 그대로), 수식, 탐색, 그리고 섞은 것.

    .venv/Scripts/python.exe -X utf8 rl/gate_methods.py --seconds 30 --seeds 2 --out rl/results/gate_methods.jsonl
    .venv/Scripts/python.exe -X utf8 rl/gate_methods.py --how search ppo ppo+고침 --seconds 60 --seeds 3 --play

방법론
  formula    rl/formula.py. 본진 하나에서 명령을 한 자리씩 고친다
  search     rl/macro.py. 짓는 방침을 찾고(35%) 그 순서를 한 군데씩 다듬는다(65%). 기지 1~4곳에 시간을 나눠 쓴다
  random beam qtable dqn reinforce a2c ppo risk mcts    rl/algos.py 의 것. 환경만 mix_rl.MixEnv 로 바꾼다
  X+고침     시간의 70% 는 X, 나머지로 X 가 찾은 가장 빠른 순서를 다듬는다 (macro.polish)
  bc+ppo     search 의 해를 흉내 낸 뒤 PPO (rl/mix_rl.py)
모두 같은 모델(macro.Grow)로 시각을 계산하고, 불가능한 명령은 마스크로 뺀다. 예산은 프로세스 하나의 계산 시간이다.
"""
import argparse
import copy
import json
import random
import statistics as st
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import macro  # noqa: E402
import mix_rl  # noqa: E402
from macro import GAS, MAKER, NEVER, PARTS, SUPPLY, TIME  # noqa: E402
from macro import COST  # noqa: E402
from mix import korean, parse  # noqa: E402

GOALS = ["zealot=20", "dragoon=20", "high_templar=10", "dark_templar=10", "zealot=10+dragoon=10+high_templar=4+dark_templar=4", "zealot=12+archon=4+dark_archon=2"]
RL = ["qtable", "dqn", "reinforce", "a2c", "ppo", "risk", "mcts"]
HOW = ["formula", "search", "random", "beam", *RL, "ppo+고침", "bc+ppo"]


class Env:
    """algos.py 가 쓰는 모양(buildenv.BuildOrderEnv)으로 감싼 MixEnv. 목표는 (행동 번호, 수) 짝들"""
    OBS, C, F = 0, None, None

    def __init__(self, *goal):
        self.e = mix_rl.MixEnv(dict(goal), Env.C, Env.F)

    def copy(self):
        o = Env.__new__(Env)
        e = o.e = copy.copy(self.e)
        e.p, e.left, e.seq = e.p.copy(), dict(e.left), e.seq[:]
        return o

    done = property(lambda self: self.e.done)
    end = property(lambda self: self.e.end)
    seq = property(lambda self: self.e.seq)
    t = property(lambda self: self.e.t)

    def mask(self):
        return self.e.mask

    def obs(self):
        return self.e.obs()

    def step(self, i):
        return self.e.step(int(i)), self.e.done

    def key(self):
        p, t = self.e.p, max(self.e.p.t, 0)
        return (p.workers, len(p.pylons), len(p.nexus), len(p.gas), len(p.laid), tuple(self.e.left.values()), min(int(p.field.mined - p.spent) // 50, 6), int(t) // 300)


class Clock:
    """algos.Recorder 와 같은 일을 하되 예산이 명령 수가 아니라 계산 시간(초)이다"""

    def __init__(self, seconds):
        self.budget, self.began = seconds, time.time()
        self.games = self.failed = self.commands = 0
        self.best, self.best_seq, self.curve, self.greedy = NEVER, (), [], None

    @property
    def steps(self):
        return time.time() - self.began

    def step(self, env, i):
        import algos
        if self.steps >= self.budget:
            raise algos.OutOfBudget
        out = env.step(i)
        self.commands += 1
        if env.done:
            self.games += 1
            self.failed += env.end is None
            if env.end is not None and env.end < self.best:
                self.best, self.best_seq = env.end, tuple(env.seq)
                self.curve.append([round(self.steps, 1), round(env.end)])
        return out


def estimate(env):
    """빔의 순위: 지금 수입과 생산 건물로 남은 것을 모두 만들 때의 완성 시각 어림"""
    e, p = env.e, env.e.p
    t, miners = max(p.t, 0), p.workers - 3 * len(p.gas)
    cost = sum(COST[a] * n for a, n in e.left.items()) + sum(COST[a] for a in e.tech if a not in p.tech) + sum(COST[a] for a in e.makers if not p.lines.get(a))
    lack = sum(SUPPLY[a] * n for a, n in e.left.items()) - (sum(n for _, n in p.caps) - p.used)
    cost += 100 * max(-(-lack // 8), 0) - (p.field.mined - p.spent)
    out = t + max(cost, 0) / (0.044 * max(miners, 1))
    gas = sum(GAS[a] * n for a, n in e.left.items()) + sum(GAS[a] for a in e.tech if a not in p.tech)
    if gas:
        out = max(out, p._gas(p.gas_spent + gas) if p.gas else t + 1500 + gas / 0.197)
    for m in e.makers:
        work = sum(TIME[a] * n for a, n in e.left.items() if a not in PARTS and MAKER[a] == m)
        lines = p.lines.get(m, ())
        out = max(out, t + (work + sum(max(max(g) - t, 0) for g in lines)) / max(len(lines), 1) + (0 if lines else 1500))
    return max(out, p.done)


def beam(goal, seed, rec, width=20):
    """폭을 두 배씩 늘려 가며. 명령 수가 같은 접두사끼리 estimate 로 줄 세운다 (algos.beam_search 와 같은 규칙)"""
    while True:
        level = [Env(*goal)]
        while level:
            nxt = []
            for env in level:
                for i in np.flatnonzero(env.mask()):
                    e = env.copy()
                    rec.step(e, i)
                    if not e.done and max(e.t, e.e.p.done) < rec.best:
                        nxt.append((estimate(e), len(nxt), e))
            seen, level = set(), []
            for _, _, e in sorted(nxt, key=lambda y: y[:2]):
                k = e.key() + (round(e.t),)
                if k not in seen:
                    seen.add(k)
                    level.append(e)
                if len(level) >= width:
                    break
        width *= 2


def formula(goal, seconds):
    """rl/formula.py 의 탐색을 시간 안에서만. 고칠 때마다 지금의 가장 좋은 순서가 neighbours 로 들어오므로 그것을 적는다"""
    fm, until, found, whole = macro.fm, time.time() + seconds, [], True
    plain = fm.neighbours

    def timed(s, acts):
        found.append(s)
        for x in plain(s, acts):
            if time.time() > until:
                raise TimeoutError
            yield x
    fm.neighbours = timed
    try:
        found.append(fm.solve(goal, Env.C)[1])
    except TimeoutError:
        whole = False
    finally:
        fm.neighbours = plain
    ends = [(macro.end_of(s, Env.C, Env.F), s) for s in found]
    return min(ends, default=(NEVER, ())), whole


def run(job):
    how, text, seconds, seed = job
    if how in ("search", "bc+ppo"):
        return mix_rl.run(job)
    import torch
    import algos
    torch.set_num_threads(1)
    torch.manual_seed(seed), random.seed(seed), np.random.seed(seed)
    Env.C, Env.F = macro.fm.constants(), macro.sf.load(0)
    goal, t0, row = parse(text), time.time(), {"how": how, "goal": text, "seed": seed, "seconds": seconds}
    if how == "formula":
        (end, seq), whole = formula(goal, seconds)
        return {**row, "end": round(end), "seq": seq, "whole": whole}
    name, fix = how.replace("+고침", ""), how.endswith("+고침")
    one = Env(*goal.items())
    Env.OBS = len(one.obs())
    algos.BuildOrderEnv, algos.N_ACTIONS, algos.FAIL_FRAMES, algos.ENTROPY = Env, len(one.e.actions), mix_rl.FAIL, (0.05, 0.003)
    rec = Clock((0.7 if fix else 1) * seconds)
    try:
        (beam if name == "beam" else algos.ALGOS[name])(tuple(goal.items()), seed, rec)
    except algos.OutOfBudget:
        pass
    end, seq = rec.best, rec.best_seq
    if rec.greedy:
        last, s = rec.greedy()
        row["greedy"] = round(last or NEVER)
        if last and last < end:
            end, seq = last, tuple(s)
    row["learned"] = round(end)
    if fix and seq:
        end, seq, _ = macro.polish(seq, end, Env.C, Env.F, random.Random(seed), t0 + seconds)
    return {**row, "end": round(end), "seq": seq, "games": rec.games, "failed": rec.failed, "commands": rec.commands, "curve": rec.curve}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("goals", nargs="*", default=GOALS)
    ap.add_argument("--how", nargs="+", default=HOW)
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--seeds", type=int, default=2)
    ap.add_argument("--workers", type=int, default=11)
    ap.add_argument("--play", action="store_true", help="목표와 방법론마다 가장 빠른 계획을 OpenBW 에서 잰다")
    ap.add_argument("--out")
    a = ap.parse_args()
    jobs = [(h, g, a.seconds, s) for g in a.goals for h in a.how for s in range(1, a.seeds + 1)]
    with ProcessPoolExecutor(a.workers, initializer=mix_rl.warm) as ex:
        rows = list(ex.map(run, jobs))
    pick = lambda h, g: [r for r in rows if r["how"] == h and r["goal"] == g]  # noqa: E731
    if a.play:
        top = [r for r in (min(pick(h, g), key=lambda r: r["end"]) for g in a.goals for h in a.how) if r["seq"]]
        for r, (end, error) in zip(top, macro.play([(0, parse(r["goal"]), r["seq"]) for r in top], 10)):
            r["actual"], r["error"] = end, error
    best = {g: min(r["end"] for r in rows if r["goal"] == g) for g in a.goals}
    for g in a.goals:
        print(korean(parse(g)))
        for h in a.how:
            mine = pick(h, g)
            print(f"  {h:10} 예상 {[r['end'] if r['end'] < NEVER else None for r in mine]} 실제 {next((r['actual'] for r in mine if 'actual' in r), '-')} 판 {[r.get('games') for r in mine]} 탐욕 {[r.get('greedy') for r in mine]}")
    print("가장 빠른 것보다 늦은 정도(%), 목표와 시드의 평균 / 가장 나쁜 것 / 못 만든 판")
    score = []
    for h in a.how:
        mine = [r for r in rows if r["how"] == h]
        gap = [100 * (r["end"] / best[r["goal"]] - 1) for r in mine if r["end"] < NEVER]
        score.append((st.mean(gap) if len(gap) == len(mine) else 1e9, h, max(gap, default=0), len(mine) - len(gap), st.mean(gap) if gap else 0))
    for _, h, worst, lost, mean in sorted(score):
        print(f"  {h:10} {mean:6.1f} {worst:6.1f} {lost}")
    if a.out:
        with open(a.out, "a", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)


if __name__ == "__main__":
    main()
