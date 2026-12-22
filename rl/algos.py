"""방법론 모음. 모두 같은 환경(buildenv), 같은 명령 마스크, 같은 예산(시뮬레이터에 내린 명령 수)으로 돈다.

    ALGOS[이름](goal, seed, recorder)     recorder 가 예산·기록·평가를 맡는다. 예산이 다하면 OutOfBudget 이 나온다.

어떤 방법론이고 왜 골랐는지는 rl/README.md 에 있다.
"""
from __future__ import annotations

import math
import random
import time

import numpy as np
import torch
import torch.nn.functional as F
from torch import nn

from buildenv import ACTIONS, FAIL_FRAMES, N_ACTIONS, SCALE, BuildOrderEnv
import sc1_engine_sim as es


class OutOfBudget(Exception):
    pass


class Recorder:
    """예산을 세고, 끝난 판을 모두 적고, 일정한 간격으로 탐욕 정책을 재 본다."""

    def __init__(self, goal, budget, points=25):
        self.goal, self.budget, self.every = goal, budget, max(budget // points, 1)
        self.steps = self.games = self.failed = 0
        self.best, self.best_seq, self.best_step = None, None, None
        self.seen, self.curve = {}, []
        self.greedy = None                       # 지금 정책을 탐욕으로 돌려 (종료 프레임 또는 None, 명령열) 을 주는 함수
        self.began, self.eval_time = time.time(), 0.0

    def step(self, env, i):
        if self.steps >= self.budget:
            raise OutOfBudget
        out = env.step(i)
        self.steps += 1
        if env.done:
            self.finish(env)
        if self.steps % self.every == 0:
            self.point()
        return out

    def finish(self, env):
        self.games += 1
        self.failed += env.end is None
        self.seen.setdefault(tuple(env.seq), env.end)
        if env.end is not None and (self.best is None or env.end < self.best):
            self.best, self.best_seq, self.best_step = env.end, env.seq[:], self.steps

    def point(self):
        t = time.time()
        end = self.greedy()[0] if self.greedy else None
        self.eval_time += time.time() - t
        self.curve.append([self.steps, self.games, self.best, end, round(time.time() - self.began - self.eval_time, 2)])


# --------------------------------------------------------------------------- 강화학습이 아닌 기준선
def random_search(goal, seed, rec):
    rng = np.random.default_rng(seed)
    while True:
        env = BuildOrderEnv(*goal)
        while not env.done:
            rec.step(env, rng.choice(np.flatnonzero(env.mask())))


def estimate(env):
    """빔 탐색의 순위: 지금 수입으로 남은 것을 모두 만들 때의 완성 시각 어림. 하한은 아니다."""
    s, G = env.sim, env.F
    if env.done:
        return env.end if env.end is not None else 10 * FAIL_FRAMES
    t = max(s.t, 0)
    left_z, left_d = env.z - s.n_zealot, env.d - s.n_dragoon
    miners = sum(p >= 0 for p in s.patch) + 0.6 * sum(c > t for c in s.nexus)
    rate = min(G.rate * max(miners, 0.5), G.cap_rate)
    need = 100 * left_z + 125 * left_d
    lack = 2 * (left_z + left_d) - (s.cap_at(1e9) - s.used)
    need += 100 * max(math.ceil(lack / 8), 0)
    gate_at = min((max(r, q[-1] if q else 0) for r, q in s.gates), default=None)
    first = t
    if gate_at is None:
        need += 150
        pylon = min(s.pylons) if s.pylons else t + max(100 - s.minerals, 0) / rate + G.pylon
        gate_at = max(pylon, t) + G.gateway
    if left_d:
        core = s.cores[0] if s.cores else gate_at + G.build[6]
        need += 0 if s.cores else 200
        if s.refinery is None:
            need += 100
            gas_from = t + max(100 - s.minerals, 0) / rate + G.build[5]
        else:
            gas_from = max(s.refinery, t)
        gas = gas_from + max(left_d * 50 - s.vespene, 0) / 8 * 40.5
        first = max(core, gas)
    gates = max(s.n_gate, 1)
    queue = math.ceil((left_z + left_d) / gates)
    last = G.make[7] if left_d else G.make[3]
    done = max(max(gate_at, first) + queue * last, t + max(need - s.minerals, 0) / rate + last)
    return max([done] + [d for d, _ in s.making])


def beam_search(goal, seed, rec, width=None):
    """폭을 두 배씩 늘려 가며 예산을 다 쓴다. 명령 수가 같은 접두사끼리 estimate 로 줄 세운다."""
    width = width or 50
    while True:
        level = [BuildOrderEnv(*goal)]
        while level:
            nxt = []
            for env in level:
                for i in np.flatnonzero(env.mask()):
                    e = env.copy()
                    rec.step(e, i)
                    if not e.done and (rec.best is None or max([e.t] + [d for d, _ in e.sim.making]) < rec.best):
                        nxt.append(e)
            nxt.sort(key=estimate)
            seen, level = set(), []
            for e in nxt:                                   # 같은 상태에 닿은 순서만 다른 접두사는 하나만
                k = (e.t, e.sim.minerals, e.sim.order, len(e.sim.patch), len(e.sim.nexus), e.sim.n_zealot, e.sim.n_dragoon)
                if k not in seen:
                    seen.add(k)
                    level.append(e)
                if len(level) >= width:
                    break
        width *= 2


# --------------------------------------------------------------------------- 표 형식
def q_table(goal, seed, rec, lr=0.2):
    """표 Q-learning. 판이 끝나면 뒤에서 앞으로 갱신한다."""
    rng, Q = random.Random(seed), {}

    def values(env):
        return Q.setdefault(env.key(), np.full(N_ACTIONS, np.nan))

    def pick(env, eps):
        can, q = np.flatnonzero(env.mask()), values(env)
        fresh = [i for i in can if np.isnan(q[i])]
        if len(fresh) == len(can):
            return rng.choice(fresh) if eps else can[0]
        if eps and fresh and rng.random() < 0.5:
            return rng.choice(fresh)
        if rng.random() < eps:
            return rng.choice(list(can))
        return max((i for i in can if not np.isnan(q[i])), key=lambda i: q[i])

    def greedy():
        env = BuildOrderEnv(*goal)
        while not env.done:
            env.step(pick(env, 0.0))
        return env.end, env.seq

    rec.greedy = greedy
    while True:
        env, path = BuildOrderEnv(*goal), []
        eps = max(0.02, 0.6 * (1 - 1.25 * rec.steps / rec.budget))
        while not env.done:
            k, i = env.key(), pick(env, eps)
            r, _ = rec.step(env, i)
            path.append((k, i, r, env.key(), env.done))
        for k, i, r, k2, done in reversed(path):
            q2 = Q.get(k2)
            ahead = 0.0 if done or q2 is None or np.isnan(q2).all() else np.nanmax(q2)
            q = Q.setdefault(k, np.full(N_ACTIONS, np.nan))
            q[i] = r + ahead if np.isnan(q[i]) else q[i] + lr * (r + ahead - q[i])


# --------------------------------------------------------------------------- 신경망 공통
class Net(nn.Module):
    """몸통을 나누지 않은 정책망과 가치망. 가치 = -남은 시간 / 1000."""

    def __init__(self, hidden=128):
        super().__init__()

        def mlp(out, gain):
            layers = [nn.Linear(BuildOrderEnv.OBS, hidden), nn.Tanh(), nn.Linear(hidden, hidden), nn.Tanh(), nn.Linear(hidden, out)]
            for m in layers[::2]:
                nn.init.orthogonal_(m.weight, math.sqrt(2))
                nn.init.zeros_(m.bias)
            nn.init.orthogonal_(layers[-1].weight, gain)
            return nn.Sequential(*layers)

        self.pi, self.v = mlp(N_ACTIONS, 0.01), mlp(1, 1.0)
        nn.init.constant_(self.v[-1].bias, -4.0)

    def logits(self, x, mask):
        return self.pi(x).masked_fill(~mask, -1e9)

    def value(self, x):
        return self.v(x).squeeze(-1)


def greedy_net(goal, score):
    """score(관측, 마스크) 가 가장 큰 명령만 골라 한 판."""
    env = BuildOrderEnv(*goal)
    while not env.done:
        with torch.no_grad():
            s = score(torch.from_numpy(env.obs())[None], torch.from_numpy(env.mask())[None])
        env.step(int(s[0].argmax()))
    return env.end, env.seq


def rollout(goal, rec, net, n):
    """n 판을 나란히 끝까지. 명령마다의 (관측, 마스크, 행동, 로그 확률, 보상)과 판의 경계를 돌려준다."""
    envs = [BuildOrderEnv(*goal) for _ in range(n)]
    data = [[] for _ in range(n)]
    live = list(range(n))
    while live:
        x = np.stack([envs[k].obs() for k in live])
        m = np.stack([envs[k].mask() for k in live])
        with torch.no_grad():
            dist = torch.distributions.Categorical(logits=net.logits(torch.from_numpy(x), torch.from_numpy(m)))
            a = dist.sample()
            lp = dist.log_prob(a)
        for j, k in enumerate(live):
            r, _ = rec.step(envs[k], int(a[j]))
            data[k].append((x[j], m[j], int(a[j]), float(lp[j]), r))
        live = [k for k in live if not envs[k].done]
    X = torch.from_numpy(np.stack([d[0] for e in data for d in e]))
    M = torch.from_numpy(np.stack([d[1] for e in data for d in e]))
    A = torch.tensor([d[2] for e in data for d in e])
    LP = torch.tensor([d[3] for e in data for d in e])
    R = [np.array([d[4] for d in e], np.float32) for e in data]
    return envs, X, M, A, LP, R


ENTROPY = (0.25, 0.01)                       # 정책경사 계열의 엔트로피 가중치: 처음, 끝


def entropy_weight(rec, start=None, end=None):
    start, end = start or ENTROPY[0], end or ENTROPY[1]
    return start + (end - start) * min(rec.steps / (0.8 * rec.budget), 1.0)


def spread(R, per_game):
    """판마다의 값을 그 판의 모든 명령에 펼친다."""
    return torch.tensor(np.concatenate([np.full(len(r), v, np.float32) for r, v in zip(R, per_game)]))


def reinforce(goal, seed, rec, n=32, lr=1e-3):
    """REINFORCE. 기준선은 같이 돌린 판들의 평균."""
    net = Net()
    opt = torch.optim.Adam(net.pi.parameters(), lr)
    rec.greedy = lambda: greedy_net(goal, net.logits)
    while True:
        envs, X, M, A, _, R = rollout(goal, rec, net, n)
        total = np.array([r.sum() for r in R])
        adv = spread(R, (total - total.mean()) / (total.std() + 1e-3))
        dist = torch.distributions.Categorical(logits=net.logits(X, M))
        loss = -(dist.log_prob(A) * adv).mean() - entropy_weight(rec) * dist.entropy().mean()
        opt.zero_grad()
        loss.backward()
        nn.utils.clip_grad_norm_(net.pi.parameters(), 0.5)
        opt.step()


def advantages(R, V, lam=0.95):
    adv, at = [], 0
    for r in R:
        v = V[at:at + len(r)].tolist() + [0.0]
        g, out = 0.0, [0.0] * len(r)
        for k in reversed(range(len(r))):
            g = r[k] + v[k + 1] - v[k] + lam * g
            out[k] = g
        adv += out
        at += len(r)
    adv = torch.tensor(adv)
    return adv, adv + V


def a2c(goal, seed, rec, n=16, lr=1e-3):
    """어드밴티지 액터-크리틱. 한 묶음에 한 번 갱신."""
    net = Net()
    opt = torch.optim.Adam(net.parameters(), lr)
    rec.greedy = lambda: greedy_net(goal, net.logits)
    while True:
        _, X, M, A, _, R = rollout(goal, rec, net, n)
        V = net.value(X)
        adv, ret = advantages(R, V.detach())
        dist = torch.distributions.Categorical(logits=net.logits(X, M))
        norm = (adv - adv.mean()) / (adv.std() + 1e-3)
        loss = -(dist.log_prob(A) * norm).mean() + 0.5 * F.mse_loss(V, ret) - entropy_weight(rec) * dist.entropy().mean()
        opt.zero_grad()
        loss.backward()
        nn.utils.clip_grad_norm_(net.parameters(), 0.5)
        opt.step()


def ppo(goal, seed, rec, n=32, lr=1e-3, epochs=6, clip=0.2):
    net = Net()
    opt = torch.optim.Adam(net.parameters(), lr)
    rec.greedy = lambda: greedy_net(goal, net.logits)
    while True:
        _, X, M, A, LP, R = rollout(goal, rec, net, n)
        with torch.no_grad():
            adv, ret = advantages(R, net.value(X))
        adv = (adv - adv.mean()) / (adv.std() + 1e-3)
        for _ in range(epochs):
            for idx in torch.randperm(len(A)).split(128):
                dist = torch.distributions.Categorical(logits=net.logits(X[idx], M[idx]))
                ratio = (dist.log_prob(A[idx]) - LP[idx]).exp()
                pg = -torch.min(ratio * adv[idx], ratio.clamp(1 - clip, 1 + clip) * adv[idx]).mean()
                loss = pg + 0.5 * F.mse_loss(net.value(X[idx]), ret[idx]) - entropy_weight(rec) * dist.entropy().mean()
                opt.zero_grad()
                loss.backward()
                nn.utils.clip_grad_norm_(net.parameters(), 0.5)
                opt.step()


def risk(goal, seed, rec, n=64, lr=1e-3, top=0.15, elites=32):
    """위험 추구 정책경사 + 자기 모방. 평균이 아니라 상위 판만 보고 배우고, 지금까지의 최고 판들을 계속 흉내 낸다.
    결정론이라 한 번 나온 좋은 판은 언제든 다시 나온다."""
    net = Net()
    opt = torch.optim.Adam(net.pi.parameters(), lr)
    rec.greedy = lambda: greedy_net(goal, net.logits)
    hall = {}                                              # 명령열 -> (종료, 관측, 마스크, 행동)
    while True:
        envs, X, M, A, _, R = rollout(goal, rec, net, n)
        ends = np.array([e.end if e.end is not None else FAIL_FRAMES for e in envs], np.float32)
        cut = np.quantile(ends, top)
        at = 0
        for e, r in zip(envs, R):
            if e.end is not None:
                hall[tuple(e.seq)] = (e.end, X[at:at + len(r)], M[at:at + len(r)], A[at:at + len(r)])
            at += len(r)
        hall = dict(sorted(hall.items(), key=lambda kv: kv[1][0])[:elites])
        w = np.clip(cut - ends, 0, None)
        w = np.where(ends <= cut, w / (w.max() + 1e-6) + 0.2, 0.0)
        dist = torch.distributions.Categorical(logits=net.logits(X, M))
        loss = -(dist.log_prob(A) * spread(R, w)).sum() / (spread(R, w).sum() + 1e-6) - entropy_weight(rec, 0.05, 0.01) * dist.entropy().mean()
        if hall:
            rows = random.sample(list(hall.values()), min(8, len(hall)))
            d2 = torch.distributions.Categorical(logits=net.logits(torch.cat([h[1] for h in rows]), torch.cat([h[2] for h in rows])))
            loss = loss - 0.5 * d2.log_prob(torch.cat([h[3] for h in rows])).mean()
        opt.zero_grad()
        loss.backward()
        nn.utils.clip_grad_norm_(net.pi.parameters(), 0.5)
        opt.step()


# --------------------------------------------------------------------------- 가치 기반
def dqn(goal, seed, rec, n=16, lr=5e-4, batch=128, size=60000, nstep=5):
    """Double DQN + 5걸음 되돌림 + 마스크."""
    q, target = Net().v, Net().v
    head = nn.Linear(128, N_ACTIONS)
    q[-1], target[-1] = head, nn.Linear(128, N_ACTIONS)
    nn.init.constant_(head.bias, -4.0)
    target.load_state_dict(q.state_dict())
    opt = torch.optim.Adam(q.parameters(), lr)
    score = lambda x, m: q(x).masked_fill(~m, -1e9)  # noqa: E731
    rec.greedy = lambda: greedy_net(goal, score)
    OBS = BuildOrderEnv.OBS
    X, X2 = torch.zeros(size, OBS), torch.zeros(size, OBS)
    M2, A, G, D = torch.zeros(size, N_ACTIONS, dtype=torch.bool), torch.zeros(size, dtype=torch.long), torch.zeros(size), torch.zeros(size)
    rng = np.random.default_rng(seed)
    envs, paths = [BuildOrderEnv(*goal) for _ in range(n)], [[] for _ in range(n)]
    count = updates = 0
    while True:
        eps = max(0.03, 1 - 1.6 * rec.steps / rec.budget)
        x, m = np.stack([e.obs() for e in envs]), np.stack([e.mask() for e in envs])
        with torch.no_grad():
            best = score(torch.from_numpy(x), torch.from_numpy(m)).argmax(1).numpy()
        for k, e in enumerate(envs):
            i = int(rng.choice(np.flatnonzero(m[k]))) if rng.random() < eps else int(best[k])
            r, done = rec.step(e, i)
            paths[k].append((x[k], i, r))
            p = paths[k]
            ready = [p[-nstep:]] if len(p) >= nstep else []
            if done:
                ready = [p[j:] for j in range(max(len(p) - nstep, 0), len(p))]
            if ready:
                x2, m2 = (np.zeros(OBS, np.float32), np.ones(N_ACTIONS, bool)) if done else (e.obs(), e.mask())
            for part in ready:
                c = count % size
                X[c], A[c], G[c] = torch.from_numpy(part[0][0]), part[0][1], sum(s[2] for s in part)
                X2[c], M2[c], D[c] = torch.from_numpy(x2), torch.from_numpy(m2), float(done)
                count += 1
            if done:
                envs[k], paths[k] = BuildOrderEnv(*goal), []
        if count < 1000:
            continue
        for _ in range(4):
            idx = torch.randint(0, min(count, size), (batch,))
            with torch.no_grad():
                a2 = score(X2[idx], M2[idx]).argmax(1, keepdim=True)
                y = G[idx] + (1 - D[idx]) * target(X2[idx]).gather(1, a2).squeeze(1)
            loss = F.smooth_l1_loss(q(X[idx]).gather(1, A[idx, None]).squeeze(1), y)
            opt.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(q.parameters(), 5.0)
            opt.step()
            updates += 1
            if updates % 500 == 0:
                target.load_state_dict(q.state_dict())


# --------------------------------------------------------------------------- 탐색 + 학습
class Node:
    __slots__ = ("env", "mask", "prior", "kids", "N", "W", "best", "reward")

    def __init__(self, env):
        self.env, self.prior = env, None
        self.kids = {}
        self.N, self.W = np.zeros(N_ACTIONS), np.zeros(N_ACTIONS)   # W: 판 전체 보상(-완성 시각 / 1000)의 합


def mcts(goal, seed, rec, games=8, sims=16, lr=1e-3, c=1.5, size=30000):
    """AlphaZero 식 혼자 두는 MCTS. 정책망이 가지를, 가치망이 남은 시간을 어림하고, 방문 수를 다시 정책의 정답으로 쓴다."""
    net = Net()
    opt = torch.optim.Adam(net.parameters(), lr)
    rec.greedy = lambda: greedy_net(goal, net.logits)
    rng = np.random.default_rng(seed)
    memory = []

    def expand(nodes):
        nodes = [n for n in nodes if not n.env.done]
        if not nodes:
            return
        x = np.stack([n.env.obs() for n in nodes])
        m = np.stack([n.env.mask() for n in nodes])
        with torch.no_grad():
            p = net.logits(torch.from_numpy(x), torch.from_numpy(m)).softmax(1).numpy()
            v = net.value(torch.from_numpy(x)).numpy()
        for n, xx, mm, pp, vv in zip(nodes, x, m, p, v):
            n.mask, n.prior, n.best = mm, pp, min(float(vv), 0.0) - n.env.t / SCALE
            n.reward = xx

    def leaf_value(n):
        return -(n.env.end if n.env.end is not None else FAIL_FRAMES) / SCALE if n.env.done else n.best

    while True:
        roots = [Node(BuildOrderEnv(*goal)) for _ in range(games)]
        expand(roots)
        paths = [[] for _ in range(games)]
        lo, hi = [np.inf] * games, [-np.inf] * games
        live = list(range(games))
        while live:
            for k in live:
                can = np.flatnonzero(roots[k].mask)
                p = roots[k].prior.copy()
                p[can] = 0.75 * p[can] + 0.25 * rng.dirichlet(np.full(len(can), 0.6))
                roots[k].prior = p
            for _ in range(sims):
                leaves, trails = [], []
                for k in live:
                    n, trail = roots[k], []
                    while True:
                        if n.env.done:
                            break
                        q = np.where(n.N > 0, n.W / np.maximum(n.N, 1), 0)
                        width = max(hi[k] - lo[k], 1e-3)
                        q = np.where(n.N > 0, (q - lo[k]) / width, 0.5 if n.N.sum() == 0 else np.max((q[n.N > 0] - lo[k]) / width) - 0.25)
                        u = q + c * n.prior * math.sqrt(n.N.sum() + 1) / (1 + n.N)
                        i = int(np.where(n.mask, u, -np.inf).argmax())
                        trail.append((n, i))
                        if i not in n.kids:
                            e = n.env.copy()
                            rec.step(e, i)
                            n.kids[i] = Node(e)
                            n = n.kids[i]
                            break
                        n = n.kids[i]
                    leaves.append(n)
                    trails.append(trail)
                expand([n for n in leaves if n.prior is None])
                for k, n, trail in zip(live, leaves, trails):
                    v = leaf_value(n)
                    lo[k], hi[k] = min(lo[k], v), max(hi[k], v)
                    for node, i in trail:
                        node.N[i] += 1
                        node.W[i] += v
            for k in live:
                r = roots[k]
                pi = r.N / r.N.sum()
                paths[k].append((r.reward, r.mask, pi, r.env.t))
                i = int(rng.choice(N_ACTIONS, p=pi)) if len(paths[k]) <= 12 else int(r.N.argmax())
                roots[k] = r.kids[i]
            for k in live:
                if roots[k].env.done:
                    end = roots[k].env.end or FAIL_FRAMES
                    memory += [(x, m, pi, -(end - t) / SCALE) for x, m, pi, t in paths[k]]
            live = [k for k in live if not roots[k].env.done]
            expand([roots[k] for k in live if roots[k].prior is None])
        memory = memory[-size:]
        X, M = torch.from_numpy(np.stack([d[0] for d in memory])), torch.from_numpy(np.stack([d[1] for d in memory]))
        P, V = torch.tensor(np.stack([d[2] for d in memory]), dtype=torch.float32), torch.tensor([d[3] for d in memory], dtype=torch.float32)
        for _ in range(80):
            idx = torch.randint(0, len(memory), (128,))
            lp = net.logits(X[idx], M[idx]).log_softmax(1).clamp(min=-30)
            loss = -(P[idx] * lp).sum(1).mean() + 0.5 * F.mse_loss(net.value(X[idx]), V[idx])
            opt.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(net.parameters(), 1.0)
            opt.step()


ALGOS = {"random": random_search, "beam": beam_search, "qtable": q_table, "dqn": dqn, "reinforce": reinforce, "a2c": a2c, "ppo": ppo, "risk": risk,
         "mcts": mcts}
TITLES = {"random": "무작위 탐색 (기준선)", "beam": "빔 탐색 (기준선)", "qtable": "표 Q-learning", "dqn": "Double DQN", "reinforce": "REINFORCE",
          "a2c": "A2C", "ppo": "PPO", "risk": "위험 추구 + 자기 모방", "mcts": "AlphaZero 식 MCTS"}


def run(algo, goal, seed, budget):
    """한 번 학습하고 기록을 돌려준다."""
    torch.set_num_threads(1)
    torch.manual_seed(seed)
    random.seed(seed)
    np.random.seed(seed)
    es.load_profile()
    rec = Recorder(goal, budget)
    try:
        ALGOS[algo](goal, seed, rec)
    except OutOfBudget:
        pass
    wall = time.time() - rec.began - rec.eval_time
    end, seq = rec.greedy() if rec.greedy else (rec.best, rec.best_seq)
    return {"algo": algo, "goal": list(goal), "seed": seed, "budget": budget, "games": rec.games, "failed": rec.failed, "unique": len(rec.seen),
            "best": rec.best, "best_seq": rec.best_seq, "best_step": rec.best_step, "greedy": end, "greedy_seq": seq, "seconds": round(wall, 1),
            "curve": rec.curve}, rec.seen
