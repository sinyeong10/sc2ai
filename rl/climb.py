"""찾아 둔 순서를 조금씩 바꿔 OpenBW 로 재며 더 빠른 것을 고른다. 수식 모델은 될 법한 것만 거른다.

    .venv/Scripts/python.exe -X utf8 rl/climb.py --goals carrier=8 observer=12 --seconds 120 --out runs/climb.jsonl

모델은 실제와 1~2% 어긋나므로 그 안의 차이는 모델 위의 탐색(macro.search)이 가려내지 못한다. 여기서는 완성 시각을 실제로 잰다.
같은 순서도 난수 시드에 따라 수십~백 프레임 흔들린다. 그래서 시드 셋(PICK)의 평균으로 고르고, 고를 때 쓰지 않은 시드 여섯(CHECK)으로 처음 순서와 다시 견준다.
차이가 표준오차의 두 배를 넘을 때만 나아졌다고 본다(better).
"""
import argparse
import json
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "bridge")]
import macro  # noqa: E402
import mix  # noqa: E402
from env import make_env  # noqa: E402
from macro import MAKERS  # noqa: E402

PICK, CHECK = (1, 2, 3), (11, 12, 13, 14, 15, 16)
DROP, LOOSE, EACH = 40, 1.012, 6                      # 첫 시드에서 이만큼 늦으면 버린다 / 모델의 예상이 이 배수 안이면 잰다 / 한 번에 목표마다 재는 후보


class Arena:
    """OpenBW 여럿을 띄워 두고 판을 나눠 돌린다. 판마다 게임을 새로 띄우지 않는다"""

    def __init__(self, workers=10):
        self.pool, self.mine, self.all = ThreadPoolExecutor(workers), threading.local(), []

    def _env(self, start):
        envs = self.mine.__dict__.setdefault("envs", {})
        if start not in envs:
            for old in envs.values():                     # 스레드 하나에 게임 하나만
                old.close()
            envs.clear()
            envs[start] = make_env("sc1-openbw", start_player=start)
            self.all.append(envs[start])
        return envs[start]

    def _game(self, job):
        start, goal, seq, seed, prefix, wait = job
        env = self._env(start)
        o = env.reset(0, units=goal, seed=seed)
        for a in prefix:
            o = env.step(a)
            if o.done or not o.accepted:
                return o, None, f"앞부분: {o.error}"
        if wait:
            o = env.step(8, frames=wait)
        mid = o
        for a in seq:
            o = env.step(a)
            if o.done or not o.accepted:
                break
        return mid, o.end_frame, o.error

    def play(self, jobs):
        """[(시작 자리, 게임이 끝나는 유닛 수, 순서, 시드, 앞부분, 앞부분 뒤에 기다릴 프레임)] → [(앞부분 끝의 관측, 완성 프레임, 오류)]"""
        return list(self.pool.map(self._game, jobs))

    def close(self):
        self.pool.shutdown()
        for e in self.all:
            e.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def edit(seq, rng):
    """순서를 한두 군데 고친 것. macro.polish 의 고치기에 넥서스와 가스를 넣고 빼는 것을 더했다. 유닛의 수는 그대로다"""
    s, spare = list(seq), [0, 1, 4, 5] + sorted({a for a in seq if a in MAKERS})
    for _ in range(rng.choice((1, 1, 2, 3))):
        L, k = len(s), rng.random()
        i = rng.randrange(L)
        if k < 0.5:
            s.insert(min(max(i + rng.choice((-1, 1)) * rng.randint(1, 12), 0), L - 1), s.pop(i))
        elif k < 0.7:
            j = rng.randrange(L)
            s[i], s[j] = s[j], s[i]
        elif k < 0.85:
            if s[i] in spare and L > 1:
                s.pop(i)
        else:
            s.insert(i, rng.choice(spare))
    return tuple(s)


def paired(old, new):
    """같은 시드끼리 뺀 (평균, 표준오차, 견준 수). 한쪽이라도 완성하지 못한 시드는 뺀다"""
    d = [b - a for a, b in zip(old, new) if a and b]
    m = sum(d) / len(d) if d else 0.0
    return m, (sum((x - m) ** 2 for x in d) / max(len(d) - 1, 1) / max(len(d), 1)) ** 0.5, len(d)


def better(old, new):
    m, se, n = paired(old, new)
    return n == len(old) and all(new) and m < -2 * se


def climb(arena, tasks, seconds, seed=5, say=print):
    """tasks = [{"start", "units": 게임이 끝나는 유닛 수, "seqs": 출발할 순서들(첫째가 지금 쓰는 것), "prefix", "wait", "at": 중간이면 resume 의 결과}]
    → 목표마다 {"first", "seq", "pick0", "pick", "check0", "check", "cands", "better"}"""
    c, rng, S = macro.fm.constants(), random.Random(seed), []
    for t in tasks:
        S.append({**t, "F": macro.sf.load(t["start"]), "prefix": tuple(t.get("prefix", ())), "wait": t.get("wait", 0), "at": t.get("at"), "cands": 0, "seen": set(map(tuple, t["seqs"]))})

    def run(rows):
        return [end for _, end, _ in arena.play([(s["start"], s["units"], q, sd, s["prefix"], s["wait"]) for s, q, sd in rows])]
    got = iter(run([(s, tuple(q), sd) for s in S for q in s["seqs"] for sd in PICK]))
    for s in S:
        rows = [([next(got) for _ in PICK], tuple(q)) for q in s["seqs"]]
        s["first"], s["pick0"] = rows[0][1], rows[0][0]
        ok = [r for r in rows if all(r[0])]
        s["pick"], s["seq"] = min(ok, key=lambda r: sum(r[0])) if ok else rows[0]
    S, dead = [s for s in S if all(s["pick"])], [s for s in S if not all(s["pick"])]
    for s in S:
        s["model"] = macro.end_of(s["seq"], c, s["F"], s["at"])
    t0 = time.time()
    while S and time.time() - t0 < seconds:
        jobs = []
        for s in S:
            left, now = EACH, s["at"].t if s["at"] else 0
            for _ in range(3000):
                q = edit(s["seq"], rng)
                if q in s["seen"]:
                    continue
                e = macro.end_of(q, c, s["F"], s["at"])
                if e is None or e - now > (s["model"] - now) * LOOSE:
                    continue
                s["seen"].add(q)
                jobs.append((s, q, e))
                left -= 1
                if not left:
                    break
        one = run([(s, q, PICK[0]) for s, q, _ in jobs])
        go = [(j, r) for j, r in zip(jobs, one) if r and r < j[0]["pick"][0] + DROP]
        rest = iter(run([(j[0], j[1], sd) for j, _ in go for sd in PICK[1:]]))
        for s, _, _ in jobs:
            s["cands"] += 1
        for (s, q, e), r in go:
            v = [r] + [next(rest) for _ in PICK[1:]]
            if all(v) and sum(v) < sum(s["pick"]):
                s["pick"], s["seq"], s["model"] = v, q, e
        say(f"{time.time() - t0:.0f}초", " ".join(f"{(sum(s['pick']) - sum(s['pick0'])) / len(PICK):+.0f}" if all(s["pick0"]) else "새로" for s in S), flush=True)
    got = iter(run([(s, q, sd) for s in S for q in (s["first"], s["seq"]) for sd in CHECK]))
    for s in S:
        s["check0"], s["check"] = [next(got) for _ in CHECK], [next(got) for _ in CHECK]
        s["better"] = s["seq"] != s["first"] and (better(s["check0"], s["check"]) or all(s["check"]) and not all(s["check0"]))
    for s in dead:
        s.update(check0=[], check=[], better=False)
    return [next(s for s in S + dead if s["units"] is t["units"] and s["first"] == tuple(t["seqs"][0])) for t in tasks]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--best", default=str(HERE / "results" / "mix_best.jsonl"), help="지금 쓰는 순서들. --save 를 주면 나아진 것을 여기에 고쳐 쓴다")
    ap.add_argument("--also", nargs="*", default=[], help="같은 목표의 다른 순서가 든 파일들. 함께 출발점으로 쓴다")
    ap.add_argument("--goals", nargs="*", help="안 주면 --best 의 모든 목표")
    ap.add_argument("--seconds", type=float, default=240)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args()
    read = lambda f: [json.loads(x) for x in Path(f).read_text(encoding="utf-8").splitlines()]
    best = read(a.best)
    rows = [r for r in best if not a.goals or r["goal"] in a.goals]
    more = [r for f in a.also for r in read(f)]
    seqs = lambda r: list(dict.fromkeys([tuple(r["seq"])] + [tuple(m["seq"]) for m in more if (m["goal"], m.get("start", 0)) == (r["goal"], r["start"]) and m.get("actual")]))
    with Arena(a.workers) as arena:
        done = climb(arena, [{"start": r["start"], "units": mix.parse(r["goal"]), "seqs": seqs(r)} for r in rows], a.seconds)
    c = macro.fm.constants()
    for r, s in zip(rows, done):
        m, se, n = paired(s["check0"], s["check"])
        print(f"{r['goal']}: 고른 시드 {s['pick0']} → {s['pick']}, 새 시드 {m:+.0f} ± {se:.0f} ({n}개, {100 * m / r['actual']:+.2f}%) 후보 {s['cands']} {'나아짐' if s['better'] else '-'}")
        line = {"goal": r["goal"], "start": r["start"], **{k: s[k] for k in ("pick0", "pick", "check0", "check", "cands", "better", "first", "seq")}}
        if a.out:
            with open(a.out, "a", encoding="utf-8") as f:
                f.write(json.dumps(line) + "\n")
        if s["better"]:
            r.update(seq=s["seq"], bases=1 + s["seq"].count(4), actual=s["pick"][0], predicted=round(macro.end_of(s["seq"], c, macro.sf.load(r["start"]))), policy=None)
    if a.save:
        Path(a.best).write_text("".join(json.dumps(r) + "\n" for r in best), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
