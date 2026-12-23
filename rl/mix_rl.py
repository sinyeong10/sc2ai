"""섞은 큰 목표를 강화학습으로 풀어 탐색(rl/macro.py)과 같은 계산 시간에서 견준다.

    .venv/Scripts/python.exe -X utf8 rl/mix_rl.py --seconds 60 --seeds 3 --play --out rl/results/mix_rl.jsonl

환경 = macro.Grow. 한 걸음 = 명령 하나. 내릴 수 없는 명령은 마스크로 확률이 0 이다. 보상 = -(흐른 프레임)/1000, 할인 없음 → 한 판의 합은 -완성 시각/1000.
방법론
  search    방침 탐색 + 순서 다듬기 (macro.search)
  ppo       처음부터 배우는 PPO (rl/algos.py 와 같은 규칙)
  ppo+고침  시간의 70% 는 ppo, 나머지로 거기서 나온 가장 빠른 순서를 다듬는다 (macro.polish). search 의 다듬기와 같은 규칙
  bc+ppo    시간의 30% 는 search, 거기서 본 좋은 계획들을 흉내 내 배운(모방학습) 다음 PPO 로 이어 배운다
"""
import argparse
import json
import math
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import macro  # noqa: E402
from macro import GAS, MAKER, MAKERS, NEVER, PARTS, SUPPLY, TECH, chain  # noqa: E402
from mix import korean, parse  # noqa: E402

GOALS = ["zealot=20+dragoon=30", "dragoon=20+reaver=4+shuttle=2+observer=1", "corsair=12+dark_templar=6"]
FAIL, LIMIT, SCALE = 40000, 300, 1000.0


class MixEnv:
    """기지 수는 정해 주지 않는다. 넥서스도 고를 수 있는 명령이다."""

    def __init__(self, goal, c, F):
        self.goal, self.c, self.F = goal, c, F
        self.left0 = dict(goal)
        for a, n in goal.items():
            if a in PARTS:
                self.left0[PARTS[a]] = self.left0.get(PARTS[a], 0) + 2 * n
        need = chain(goal) | set(self.left0)
        self.gas = any(GAS[a] for a in need)
        self.makers = [a for a in MAKERS if a in need or a in {MAKER[u] for u in self.left0 if u in MAKER}]
        self.tech = [a for a in TECH if a in need and a not in MAKERS]
        self.units = sorted(self.left0)
        self.actions = [0, 1, 4] + [5] * self.gas + self.makers + self.tech + self.units
        self.index = {a: i for i, a in enumerate(self.actions)}
        self.reset()
        self.size = len(self.obs())

    def reset(self):
        self.p, self.left, self.seq, self.t = macro.Grow(self.c, self.F), dict(self.left0), [], 0.0
        self.done, self.end = False, None
        self.look()
        return self

    def look(self):
        p, left = self.p, self.left
        more, total = sum(SUPPLY[a] * n for a, n in left.items()), sum(n for _, n in p.caps)
        ok = []
        for a in self.actions:
            if a in left:
                y = left[a] > 0
            elif a == 0:
                y = p.workers < 80 and p.used + more < 200
            elif a == 1:
                y = total < 200 and total - p.used < 60
            elif a in self.makers:
                y = len(p.lines.get(a, ())) < 12
            elif a == 5:
                y = len(p.gas) < 4 and p.workers - 3 * (len(p.gas) + 1) >= 2      # 모두 가스로 가면 미네랄 수입이 끊겨 끝나지 않는다
            else:
                y = True
            ok.append(y and (p.gas or not GAS[a]) and p.ready(a) < NEVER)
        self.mask = np.array(ok)

    def step(self, i):
        a, p = self.actions[i], self.p
        good = p.add(a)
        if good:
            self.seq.append(a)
            if a in self.left:
                self.left[a] -= 1
            if not sum(self.left.values()):
                self.done, self.end = True, p.done
            else:
                self.look()
        now = self.end if self.done else p.t
        if not self.done and (not good or len(self.seq) >= LIMIT or p.t > FAIL or not self.mask.any()):
            self.done, now = True, max(FAIL, p.t)
        r, self.t = -(now - self.t) / SCALE, now
        return r

    def obs(self):
        p, t = self.p, max(self.p.t, 0.0)
        total, now = sum(n for _, n in p.caps), sum(n for at, n in p.caps if at <= t)
        bases = p.field.bases
        x = [t / 10000, (p.field.mined - p.spent) / 400, p.workers / 40, sum(b.n for b in bases) / 40, sum(min(b.n, 2 * len(b.left)) for b in bases) / 40,
             sum(sum(b.left) for b in bases) / 20000, len(p.nexus) / 4, len(bases) / 4, min(max(n[0], n[1]) - t for n in p.nexus) / 500,
             (total - p.used) / 20, (now - p.used) / 20, p.used / 100, len(p.pylons) / 15, len(p.gas) / 4, len(p.laid) / 10,
             (min(p._gas(p.gas_spent + 50), t + 3000) - t) / 1000 if self.gas else 0.0,
             sum(SUPPLY[a] * n for a, n in self.left.items()) / 100, 1.0]
        for a in self.makers:
            lines = p.lines.get(a, ())
            x += [len(lines) / 8, min(max((min(max(g) for g in lines) - t) / 1000, -1), 2) if lines else 2.5, sum(max(g) <= t for g in lines) / 8]
        x += [min((p.tech[a] - t) / 1000, 2) if a in p.tech else 2.5 for a in self.tech]
        for a in self.units:
            x += [self.left[a] / 20, self.left[a] / self.left0[a]]
        return np.array(x, np.float32)


def learn(goal, seed, until, plans=(), n=16, lr=1e-3, epochs=4, clip=0.2, entropy=(0.05, 0.003), lam=0.97):
    """PPO. plans 가 있으면 먼저 흉내 내기부터 한다. (완성 시각, 순서, 판 수, 곡선, 흉내 낸 직후 탐욕 정책의 완성 시각)"""
    import torch
    from torch import nn
    torch.set_num_threads(1)
    torch.manual_seed(seed)
    c, F, t0 = macro.fm.constants(), macro.sf.load(0), time.time()
    env = MixEnv(goal, c, F)

    def mlp(out, gain):
        layers = [nn.Linear(env.size, 128), nn.Tanh(), nn.Linear(128, 128), nn.Tanh(), nn.Linear(128, out)]
        for m in layers[::2]:
            nn.init.orthogonal_(m.weight, math.sqrt(2))
            nn.init.zeros_(m.bias)
        nn.init.orthogonal_(layers[-1].weight, gain)
        return nn.Sequential(*layers)
    pi, v = mlp(len(env.actions), 0.01), mlp(1, 1.0)
    nn.init.constant_(v[-1].bias, -8.0)
    params = [*pi.parameters(), *v.parameters()]
    opt = torch.optim.Adam(params, lr)
    dist = lambda x, m: torch.distributions.Categorical(logits=pi(x).masked_fill(~m, -1e9))  # noqa: E731
    best, games, curve = (NEVER, ()), 0, []

    def greedy():
        e = MixEnv(goal, c, F)
        while not e.done:
            with torch.no_grad():
                e.step(int(pi(torch.from_numpy(e.obs())).masked_fill(~torch.from_numpy(e.mask), -1e9).argmax()))
        return e.end or NEVER, tuple(e.seq)

    copied = None
    if plans:
        X, M, A, G = [], [], [], []
        for end, seq in plans:
            best = min(best, (end, tuple(seq)))
            e, rows = MixEnv(goal, c, F), []
            for a in seq:
                i = e.index[a]
                if not e.mask[i]:                       # 마스크 밖의 명령이 있으면 거기까지만 배운다
                    break
                rows.append((e.obs(), e.mask, i, e.t))
                e.step(i)
            for x, m, i, t in rows:
                X.append(x), M.append(m), A.append(i), G.append(-(end - t) / SCALE)
        X, M, A, G = torch.from_numpy(np.stack(X)), torch.from_numpy(np.stack(M)), torch.tensor(A), torch.tensor(G, dtype=torch.float32)
        stop = time.time() + 0.15 * (until - time.time())
        while time.time() < stop:
            idx = torch.randint(0, len(A), (256,))
            loss = -dist(X[idx], M[idx]).log_prob(A[idx]).mean() + 0.5 * nn.functional.mse_loss(v(X[idx]).squeeze(-1), G[idx])
            opt.zero_grad()
            loss.backward()
            opt.step()
        copied = greedy()
        best = min(best, copied)
        opt = torch.optim.Adam(params, 0.3 * lr)
        entropy = (0.01, 0.002)
    began = time.time()
    while time.time() < until:
        envs, data = [MixEnv(goal, c, F) for _ in range(n)], [[] for _ in range(n)]
        live = list(range(n))
        while live and time.time() < until:
            x, m = torch.from_numpy(np.stack([envs[k].obs() for k in live])), torch.from_numpy(np.stack([envs[k].mask for k in live]))
            with torch.no_grad():
                d = dist(x, m)
                a = d.sample()
                lp, val = d.log_prob(a), v(x).squeeze(-1)
            for j, k in enumerate(live):
                data[k].append((x[j], m[j], int(a[j]), float(lp[j]), float(val[j]), envs[k].step(int(a[j]))))
            live = [k for k in live if not envs[k].done]
        if live:
            break
        adv = []
        for row in data:
            g, out, ahead = 0.0, [], 0.0
            for *_, val, r in reversed(row):
                g = r + ahead - val + lam * g
                out.append(g)
                ahead = val
            adv += out[::-1]
        flat = [y for row in data for y in row]
        X, M = torch.stack([y[0] for y in flat]), torch.stack([y[1] for y in flat])
        A, LP, V = (torch.tensor([y[k] for y in flat]) for k in (2, 3, 4))
        adv = torch.tensor(adv, dtype=torch.float32)
        ret, adv = adv + V, (adv - adv.mean()) / (adv.std() + 1e-3)
        w = entropy[0] + (entropy[1] - entropy[0]) * min((time.time() - began) / (0.8 * (until - began)), 1)
        for _ in range(epochs):
            for idx in torch.randperm(len(A)).split(256):
                d = dist(X[idx], M[idx])
                ratio = (d.log_prob(A[idx]) - LP[idx]).exp()
                pg = -torch.min(ratio * adv[idx], ratio.clamp(1 - clip, 1 + clip) * adv[idx]).mean()
                loss = pg + 0.5 * nn.functional.mse_loss(v(X[idx]).squeeze(-1), ret[idx]) - w * d.entropy().mean()
                opt.zero_grad()
                loss.backward()
                nn.utils.clip_grad_norm_(params, 0.5)
                opt.step()
        games += n
        ends = [e.end or FAIL for e in envs]
        for e in envs:
            if e.end:
                best = min(best, (e.end, tuple(e.seq)))
        curve.append([round(time.time() - t0, 1), games, round(sum(ends) / n), round(best[0])])
    last = greedy()
    best = min(best, last)
    return best[0], best[1], games, curve, copied and round(copied[0]), round(last[0])


def warm():
    """불러오는 시간(수 초)을 학습 시간에서 뺀다. 최적화기를 처음 만들 때 더 불러오는 것이 있어 한 번 돌려 둔다"""
    import torch
    net = torch.nn.Linear(4, 2)
    opt = torch.optim.Adam(net.parameters(), 1e-3)
    d = torch.distributions.Categorical(logits=net(torch.zeros(3, 4)))
    (d.log_prob(d.sample()).mean() - d.entropy().mean()).backward()
    opt.step()


def run(job):
    """(방법론, 목표, 초, 씨앗) → 결과 한 줄"""
    how, text, seconds, seed = job
    goal, t0 = parse(text), time.time()
    if how == "search":                                 # 기지 수를 모르는 채로 시작하는 것은 같다: 1~4곳에 시간을 나눠 쓴다
        rows = [r for extra in range(4) for r in macro.search((goal, extra, 0, seconds / 4, seed))]
        end, seq = min(r[:2] for r in rows)
        return {"how": how, "goal": text, "seed": seed, "seconds": seconds, "end": round(end), "seq": seq, "games": sum({r[1].count(4): r[3] for r in rows}.values())}
    plans = []
    if how == "bc+ppo":
        rows = sorted((r for extra in range(4) for r in macro.search((goal, extra, 0, 0.3 * seconds / 4, seed))), key=lambda r: r[0])
        plans = [r[:2] for r in rows[:8]]
    random.seed(seed)
    fix = how == "ppo+고침"
    end, seq, games, curve, copied, last = learn(goal, seed, t0 + (0.7 if fix else 1) * seconds, plans)
    if fix and seq:
        end, seq, _ = macro.polish(seq, end, macro.fm.constants(), macro.sf.load(0), random.Random(seed), t0 + seconds)
    return {"how": how, "goal": text, "seed": seed, "seconds": seconds, "end": round(end), "seq": seq, "games": games, "start": round(plans[0][0]) if plans else None,
            "copied": copied, "greedy": last, "curve": curve[::max(len(curve) // 20, 1)]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("goals", nargs="*", default=GOALS)
    ap.add_argument("--how", nargs="+", default=["search", "ppo", "ppo+고침", "bc+ppo"])
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--workers", type=int, default=9)
    ap.add_argument("--play", action="store_true", help="방법론마다 가장 빠른 계획을 OpenBW 에서 잰다")
    ap.add_argument("--out")
    a = ap.parse_args()
    jobs = [(h, g, a.seconds, s) for g in a.goals for h in a.how for s in range(1, a.seeds + 1)]
    with ProcessPoolExecutor(a.workers, initializer=warm) as ex:
        rows = list(ex.map(run, jobs))
    top = [min((r for r in rows if r["goal"] == g and r["how"] == h), key=lambda r: r["end"]) for g in a.goals for h in a.how]
    if a.play:
        for r, (end, error) in zip(top, macro.play([(0, parse(r["goal"]), r["seq"]) for r in top], a.workers)):
            r["actual"], r["error"] = end, error
    for g in a.goals:
        print(korean(parse(g)))
        for h in a.how:
            mine = [r for r in rows if r["goal"] == g and r["how"] == h]
            real = next((r.get("actual") for r in mine if "actual" in r), None)
            more = f" 탐욕 정책 {[r['greedy'] for r in mine]}" if h != "search" else ""
            more += f" 흉내 직후 {[r['copied'] for r in mine]} 흉내 낸 해 {[r['start'] for r in mine]}" if h == "bc+ppo" else ""
            print(f"  {h:7} 예상 {[r['end'] for r in mine]} 실제(가장 빠른 것) {real} 판 {[r['games'] for r in mine]}{more}")
    if a.out:
        with open(a.out, "a", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)


if __name__ == "__main__":
    main()
