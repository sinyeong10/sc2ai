"""큰 목표를 위한 계획: 멀티를 몇 곳에 언제 펴고, 일꾼과 생산 건물을 얼마나 늘릴지. 수입은 덩이마다의 남은 양으로 계산한다(bridge/sc1_field.py).

    .venv/Scripts/python.exe -X utf8 rl/macro.py dragoon=40            # 기지 수마다 가장 빠른 계획
    .venv/Scripts/python.exe -X utf8 rl/macro.py dragoon=40 --bases 3 --play     # 기지 3곳만, OpenBW 에서도 돌린다

rl/formula.py 는 본진 하나에서 명령 순서를 한 자리씩 고친다. 유닛이 수십 기면 명령이 백 개를 넘어 그 방법은 느리고, 멀티와 고갈도 다루지 못한다.
여기서는 순서를 바로 고르지 않고 짓는 방침(Policy)의 값 몇 개를 고른다. 방침이 순서를 만들고, Grow 가 그 순서의 시각을 계산한다.
"""
import argparse
import heapq
import json
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "bridge")]
import formula as fm  # noqa: E402
import sc1_field as sf  # noqa: E402
from sc1_tech import ACTION, GAS, KOREAN, MAKER, MAKERS, MINERALS as COST, NAME, NEEDS, ONCE, PARTS, SUPPLY, TIME, UNITS, chain  # noqa: E402

NEVER, GEYSER, SPENT = fm.NEVER, 5000, 0.25          # 간헐천 하나의 양. 바닥나면 한 번에 8 대신 2 를 캔다
FAR = (0, 0) + (65,) * 9 + (170,)                      # 파일런 순번마다 더 걸리는 시간. 뒤로 갈수록 자리가 멀다 (OpenBW 두 자리 50판, 2026-12-23). 끝 값은 그 뒤 모두에 쓴다
ROOM = (4, 7, 9, 9, 9, 9, 13)                             # 게이트와 파일런을 아무 순서로나 섞어 지을 때 파일런 1~7개의 전력에 들어가는 수의 최솟값
TECH = [6, 18, 21, 10, 11, 19, 20, 22, 23]           # 지을 수 있는 순서


class Grow:
    """명령을 하나씩 더하며 시각을 계산한다. formula.Plan 과 같은 규칙에 멀티, 고갈, 여러 간헐천을 더했다."""

    def __init__(self, c, F):
        self.c, self.F, self.t = c, F, -1.0
        self.field = sf.Field(F)
        self.field.open(0)
        self.later = [(c["start_delay"], 0, "join", 0)] * c["start_workers"]     # (시각, 순번, 종류, 자리)
        self.k = 1
        self.spent, self.gas_spent = -50.0, 0
        self.used, self.workers = c["start_workers"], c["start_workers"]
        self.caps = [(0.0, 9)]                       # (완성 시각, 인구)
        self.nexus = [[0.0, -NEVER, 0]]              # [완성 시각, 줄이 비는 시각, 자리]
        self.free = list(range(1, len(F["sites"])))  # 아직 기지가 없는 자리. 실행기가 고르는 순서
        self.pylons, self.lines, self.tech, self.parts, self.laid = [], {2: []}, {}, {}, ""
        self.gas = []                                # 가스 건물마다 [가스가 들어오기 시작하는 시각, 남은 양]
        self.done, self.due = 0.0, {}                # due = 이어 가는 판에서 이미 만들고 있는 유닛의 완성 시각

    def copy(self):
        o = Grow.__new__(Grow)
        o.__dict__.update(self.__dict__)
        o.field, o.later, o.caps, o.pylons, o.free = self.field.copy(), self.later[:], self.caps[:], self.pylons[:], self.free[:]
        o.nexus, o.gas = [n[:] for n in self.nexus], [g[:] for g in self.gas]
        o.lines = {k: [g[:] for g in v] for k, v in self.lines.items()}
        o.tech, o.parts = dict(self.tech), {k: v[:] for k, v in self.parts.items()}
        return o

    def _at(self, t, kind, site=0):
        heapq.heappush(self.later, (t, self.k, kind, site))
        self.k += 1

    def _event(self):
        _, _, kind, site = heapq.heappop(self.later)
        f = self.field
        if kind == "join":
            f.join(near=site)
        elif kind == "open":
            f.open(site)
        elif kind == "gas":
            f.leave(3, site)
        else:
            f.leave(1)

    def _to(self, t):
        while self.later and self.later[0][0] <= t:
            self.field.advance(max(self.later[0][0], self.field.t))
            self._event()
        self.field.advance(max(t, self.field.t))

    def _money(self, need):
        """모은 미네랄이 need 에 닿는 시각까지 간다. 한 번에 8씩 들어온다"""
        need = 8 * -(-need // 8)
        while True:
            limit = self.later[0][0] if self.later else NEVER
            t = self.field.when(need, limit)
            if t <= limit and self.field.mined >= need - 1e-6:
                return t
            if not self.later:
                return NEVER
            self.field.advance(max(limit, self.field.t))
            self._event()

    def _gas(self, need):
        """가스가 need 에 닿는 시각"""
        if need <= 0:
            return self.t
        c, rate, now, got = self.c, 0.0, 0.0, 0.0
        turns = []
        for a, left in self.gas:
            turns += [(a, c["gas_rate"]), (a + left / c["gas_rate"], -c["gas_rate"] * (1 - SPENT))]
        for t, r in sorted(turns):
            if rate and got + rate * (t - now) >= need:
                break
            got += rate * (t - now)
            now, rate = t, rate + r
        return now + (need - got) / rate if rate else NEVER

    def supply_at(self, need):
        total = 0
        for t, n in sorted(self.caps):
            total += n
            if total >= need:
                return t
        return NEVER

    def far(self):
        """본진에 건물을 지으러 오는 일꾼이 더 걷는 시간. 본진이 마르면 일꾼이 모두 다른 기지에 있다 (2026-12-23: 앞마당에서 600프레임쯤)"""
        with_workers = [b.site for b in self.field.bases if b.n]
        return 0 if 0 in with_workers or not with_workers else min(self.F["sites"][i]["nexus"] for i in with_workers) - TIME[4] - fm.WARP

    def ready(self, a):
        """돈과 가스를 빼고 명령 a 를 내릴 수 있는 가장 이른 시각. 할 수 없으면 NEVER"""
        at = self.t + 1
        if SUPPLY[a]:
            at = max(at, self.supply_at(self.used + SUPPLY[a]) if self.used + SUPPLY[a] <= 200 else NEVER)
        if a in MAKERS or a in ONCE:
            laid = self.laid + fm.size(a)
            # 파일런 둘부터는 짓는 순서가 뒤섞여도 들어가는 수(ROOM)까지만 믿는다
            k = next((k for k in range(1, len(self.pylons) + 1) if fm.fits(self.c, k, laid) and (k == 1 or len(laid) <= ROOM[min(k, 7) - 1])), None)
            at = NEVER if k is None or a in self.tech else max(at, sorted(self.pylons)[k - 1])
        for b in NEEDS[a]:
            if b in MAKERS:
                at = max(at, min((g[0] for g in self.lines.get(b, ())), default=NEVER))
            elif b != 1:
                at = max(at, self.tech.get(b, NEVER))
        if a == 4 and not self.free:
            at = NEVER
        if a == 5:
            free = sorted(n[0] for n in self.nexus if self.F["sites"][n[2]]["geysers"])
            at = max(at, free[len(self.gas)]) if len(self.gas) < len(free) else NEVER
        if a in PARTS:
            pair = sorted(self.parts.get(PARTS[a], ()))[:2]
            at = max(at, pair[1]) if len(pair) == 2 else NEVER
        return at

    def add(self, a):
        """명령 a 를 가장 이른 시각에 내린다. 할 수 없으면 False"""
        c, at = self.c, self.ready(a)
        if at >= NEVER:
            return False
        if GAS[a]:
            at = max(at, self._gas(self.gas_spent + GAS[a]))
        t = max(at, self._money(self.spent + COST[a]))
        if t >= NEVER:
            return False
        self._to(t)
        self.t = t
        self.spent += COST[a]
        self.gas_spent += GAS[a]
        self.used += SUPPLY[a]
        if a == 0:
            n = min((n for n in self.nexus if n[0] <= t), key=lambda n: max(n[1], t))
            n[1] = max(t + c["latency"], n[1] + 1) + c["probe"]
            self.workers += 1
            self._at(n[1] + c["spawn_delay"], "join", n[2])
        elif a in PARTS:
            for x in sorted(self.parts[PARTS[a]])[:2]:
                self.parts[PARTS[a]].remove(x)
            self.done = max(self.done, t + c["merge"], self.due.get(a, 0))
        elif a == 4:
            i = self.free.pop(0)
            end = t + self.F["sites"][i]["nexus"]
            self._at(t, "leave")
            self._at(end, "open", i)
            self._at(end - TIME[4] - fm.WARP + c["builder_away"] / 2, "join", i)
            self.nexus.append([end, -NEVER, i])
            self.caps.append((end, 9))
        elif a not in MAKER:
            (walk, build), far = fm.times(a, c), self.far()
            end = t + walk + build + far
            self._at(t, "leave")
            self._at(t + c["builder_away"] + 2 * far, "join")
            if a == 1:
                end += FAR[min(len(self.pylons), len(FAR) - 1)]
                self.pylons.append(end)
                self.caps.append((end, 8))
            elif a == 5:
                sites = [n[2] for n in sorted(self.nexus) if self.F["sites"][n[2]]["geysers"]]
                self._at(end + c["gas_leave"], "gas", sites[len(self.gas)])
                # 그 기지에서 캐는 일꾼이 셋이 안 되면 다른 기지에서 걸어온다 (2026-12-23: 본진에서 600프레임쯤)
                site, own = sites[len(self.gas)], {b.site: b.n for b in self.field.bases if b.n >= 3}
                walk = 0 if site in own or not own else min(self.field.travel(b, site) for b in own)
                self.gas.append([end + c["gas_delay"] + walk, GEYSER])
            else:
                self.laid += fm.size(a)
                if a in MAKERS:
                    self.lines.setdefault(a, []).append([end, -NEVER])
                else:
                    self.tech[a] = end
        else:
            line = min(self.lines[MAKER[a]], key=lambda g: max(g[0], t + c["latency"], g[1] + 1))
            line[1] = max(line[0], t + c["latency"], line[1] + 1) + TIME[a] + fm.SPAWN
            self.done = max(self.done, line[1], self.due.get(a, 0))       # 목표는 유닛의 수다. 이미 만들던 같은 유닛도 나와야 끝난다
            if a in (12, 13):
                self.parts.setdefault(a, []).append(line[1])
        return True


def resume(c, F, obs):
    """게임 중간의 관측에서 이어 가는 Grow. 기지마다 덩이의 남은 양, 일꾼 수, 넥서스의 줄을 관측(extra.bases)에서 그대로 읽는다."""
    x, s, t, p = obs.extra, obs.state, float(obs.frame), Grow(c, F)
    tech, units, at = x["buildings"], x.get("units") or {}, [tuple(b["at"]) for b in F["sites"]]

    def left(a, ready=0):
        """건물마다 완성까지 남은 시간. 명령만 나간 건물은 일꾼이 가는 시간까지 센다"""
        b, (walk, build) = tech.get(NAME[a]) or {"ready": 0, "building": [], "pending": []}, fm.times(a, c)
        for e in b["pending"]:
            p._at(t + max(c["builder_away"] - e, 0), "join")
        return [0.0] * (b["ready"] if ready else 0) + list(b["building"]) + [max(walk - e, 0) + build for e in b["pending"]]
    p.field, p.later, p.nexus = sf.Field(F, t), [], []
    p.t, p.spent = t - 1, -float(s[0] - x["reserved_minerals"])
    p.workers, p.used, p.caps = s[4], max(s[2], x["supply_issued"]), [(0.0, s[3])]
    for b in sorted(x["bases"], key=lambda b: (not b["done"], b["remaining"])):
        if (b["x"], b["y"]) not in at:
            raise ValueError(f"잰 적이 없는 자리의 기지 ({b['x']},{b['y']})")
        i = at.index((b["x"], b["y"]))
        p.free.remove(i) if i in p.free else None
        line = [t + (0 if b["done"] else b["remaining"]), -NEVER, i]
        if b["done"]:
            keep = [(float(v), r) for v, r in zip(b["left"], F["sites"][i]["share"][-len(b["left"]):] if b["left"] else ()) if v > 0]
            base = sf.Base(i, [v for v, _ in keep], [r for _, r in keep], b["workers"])
            base.refresh(F["cap"])
            p.field.bases.append(base)
        else:
            p._at(line[0], "open", i)
            p.caps.append((line[0], 9))
        for k in range(b["queue"]):
            line[1] = t + b["queue_remaining"] + k * c["probe"]
            p.workers += 1
            p._at(line[1] + c["spawn_delay"], "join", i)
        p.nexus.append(line)
    for e in tech["nexus"]["pending"]:                         # 일꾼이 가고 있는 넥서스
        i = p.free.pop(0)
        end = t + max(F["sites"][i]["nexus"] - e, TIME[4])
        p._at(end, "open", i)
        p.caps.append((end, 9))
        p.nexus.append([end, -NEVER, i])
    p.field.spread()
    p.pylons = [0.0] * tech["pylon"]["ready"]
    for r in left(1):
        p.pylons.append(t + r)
        p.caps.append((t + r, 8))
    for a in MAKERS:
        for r in (x.get("lines") or {}).get(NAME[a], ()):
            p.lines.setdefault(a, []).append([0.0, t + r if r else -NEVER])
        for r in left(a):
            p.lines.setdefault(a, []).append([t + r, -NEVER])
    p.tech = {a: t + min(r) for a, r in ((a, left(a, 1)) for a in ONCE) if r}
    if any((tech.get("forge") or {}).values()):
        p.tech[14] = t                                         # 쓰지는 않지만 파일런 둘레의 자리를 차지한다
    p.laid = x["laid"]
    p.due = {a: t + units[NAME[a]]["last"] for a in MAKER if "last" in units.get(NAME[a], ())}
    p.due.update({a: t + c["merge"] for a in PARTS if units.get(NAME[a], {}).get("in_production")})
    for a in PARTS.values():
        u = units.get(NAME[a], {})
        p.parts[a] = [0.0] * u.get("done", 0) + [p.due.get(a, 0.0)] * u.get("in_production", 0)
    p.gas = [[t, float(v)] for v in tech["assimilator"].get("left", [])[:tech["assimilator"]["ready"]]]
    gassed = len(p.gas)
    sites = [n[2] for n in p.nexus if F["sites"][n[2]]["geysers"]]
    for k, r in enumerate(left(5)):
        p.gas.append([t + r + c["gas_delay"], GEYSER])
        if gassed + k < len(sites):
            p._at(t + r + c["gas_leave"], "gas", sites[gassed + k])
    p.gas_spent = x["reserved_gas"] - x["gas"]
    heapq.heapify(p.later)
    return p


def end_of(seq, c, F, at=None):
    p = at.copy() if at else Grow(c, F)
    for a in seq:
        if not p.add(a):
            return None
    return p.done


# ---------------------------------------------------------------- 방침
# workers  일꾼을 여기까지 뽑는다          nexus   멀티를 가는 일꾼 수 (멀티마다)
# makers   생산 건물마다의 수 {건물: 수}    first   생산 건물을 늘리기 시작하는 일꾼 수, step 은 하나 더 지을 때마다 더할 일꾼 수
# gas      가스 건물을 짓는 일꾼 수 (마다)  tech    테크를 시작하는 일꾼 수
# eco      1 이면 workers 까지는 유닛보다 일꾼이 먼저다. 0 이면 유닛 줄이 다 찼을 때만 일꾼을 뽑는다
# rank     같은 때에 뽑을 수 있는 유닛이 여럿이면 작은 것부터 {유닛: 값}
# spare    미리 남겨 두는 인구. 생산 건물마다 ahead 씩 더한다. 게이트가 많으면 파일런 하나가 되는 동안 여러 개만큼의 인구를 쓴다
def build(goal, x, c, F, at=None, limit=400):
    """방침 x 가 만드는 명령 순서와 완성 시각. at(resume) 을 주면 그 상태에서 goal 만큼 더 뽑는다. 만들지 못하면 (NEVER, ())"""
    p, seq, left = at.copy() if at else Grow(c, F), [], dict(goal)
    bases0, gas0 = len(p.nexus), len(p.gas)
    for a, n in goal.items():
        if a in PARTS:
            left[PARTS[a]] = max(left.get(PARTS[a], 0) + 2 * n - len(p.parts.get(PARTS[a], ())), 0)
    need = chain(goal) | {5} if any(GAS[a] for a in chain(goal) | set(left)) else chain(goal)
    makers = sorted({MAKER[a] for a in left if a in MAKER})
    tech = [a for a in TECH if a in need and a not in MAKERS]
    first = [2] + [a for a in MAKERS if a in need and a != 2]
    while sum(left.values()) and len(seq) < limit:
        w, bases, gas = p.workers, len(p.nexus) - bases0, len(p.gas) - gas0
        want = []                                                # (내릴 수 있는 시각, 우선순위, 유닛의 순위, 명령)
        if bases < len(x["nexus"]) and w >= x["nexus"][bases]:
            want.append((p.ready(4), 0, 0, 4))
        if 5 in need and gas < len(x["gas"]) and w >= x["gas"][gas]:
            want.append((p.ready(5), 1, 0, 5))
        if w >= x["tech"]:
            for a in first:
                if not p.lines.get(a):
                    want.append((p.ready(a), 2, 0, a))
            want += [(p.ready(a), 2, 0, a) for a in tech if a not in p.tech]
        for a in makers:
            n = len(p.lines.get(a, ()))
            if n < x["makers"].get(a, 1) and w >= x["first"] + x["step"] * n and (a == 2 or n):
                want.append((p.ready(a), 3, 0, a))
        for a, n in left.items():
            if n:
                if a in PARTS:
                    want.append((p.ready(a), 4, 0, a))
                    continue
                t = p.ready(a)
                if t < NEVER:                                    # 줄이 빌 때 돈을 쓴다. 미리 넣어 두면 돈이 묶인다
                    t = max(t, min(max(g) for g in p.lines[MAKER[a]]))
                want.append((t, 4, x["rank"].get(a, 0), a))
        if w < x["workers"]:
            line = min((max(n[0], n[1]) for n in p.nexus))
            want.append((max(p.ready(0), line - 20), 2 if x["eco"] else 5, 0, 0))
        want = [y for y in want if y[0] < NEVER]
        a = min(want)[3] if want else None
        total, more = sum(n for _, n in p.caps), sum(SUPPLY[b] * n for b, n in left.items()) + max(x["workers"] - w, 0)
        short = p.used + min(x["spare"] + int(x["ahead"] * sum(len(p.lines.get(a, ())) for a in makers)), more) > total and total < 200
        if short or a is None or (a in MAKERS or a in ONCE) and p.ready(a) >= NEVER:
            a = 1
        if not p.add(a):
            return NEVER, ()
        seq.append(a)
        if a in left:
            left[a] -= 1
    return (p.done, tuple(seq)) if not sum(left.values()) else (NEVER, ())


def draw(goal, extra, rng, at=None):
    w0, units, count = at.workers if at else 4, {PARTS.get(a, a) for a in goal}, {}
    for a, n in goal.items():
        b = MAKER[PARTS.get(a, a)]
        count[b] = count.get(b, 0) + n * (2 if a in PARTS else 1)
    w = rng.randint(max(w0, 10), max(24, w0) + 12 * extra + (8 if at else 0))
    marks = sorted(rng.randint(max(w0, 6), max(w, 7)) for _ in range(extra))
    gas = sorted(rng.randint(max(w0, 5), w) for _ in range((not at or not at.gas) + rng.randint(0, extra + bool(at))))
    return {"workers": w, "nexus": marks, "makers": {b: rng.randint(1, min(10, n)) for b, n in count.items()}, "rank": {a: rng.random() for a in units}, "first": rng.randint(4, 16), "step": rng.randint(0, 5), "gas": gas,
            "tech": rng.randint(5, 14), "spare": rng.randint(1, 10), "ahead": rng.choice((0, 0.5, 1, 1.5, 2, 3)), "eco": rng.randint(0, 1)}


def nudge(x, rng, goal):
    y = {k: v.copy() if isinstance(v, (list, dict)) else v for k, v in x.items()}
    for _ in range(rng.choice((1, 1, 2, 3))):
        k = rng.choice(list(y))
        if k == "rank":
            y[k][rng.choice(list(y[k]))] = rng.random()
            continue
        if k == "eco":
            y[k] = 1 - y[k]
            continue
        if k == "ahead":
            y[k] = max(0, y[k] + rng.choice((-1, -0.5, -0.25, 0.25, 0.5, 1)))
            continue
        d = rng.choice((-6, -3, -2, -1, 1, 2, 3, 6))
        if k == "makers":
            b = rng.choice(list(y[k]))
            y[k][b] = min(max(y[k][b] + d, 1), 12)
        elif isinstance(y[k], list):
            if y[k]:
                i = rng.randrange(len(y[k]))
                y[k][i] = max(4, y[k][i] + d)
                y[k].sort()
            if k == "gas" and rng.random() < 0.2:
                y[k] = y[k][:-1] if len(y[k]) > 1 and rng.random() < 0.5 else sorted(y[k] + [rng.randint(5, max(y["workers"], 5))]) if len(y[k]) < 3 else y[k]
        else:
            y[k] = max({"step": 0, "spare": 1, "workers": 5}.get(k, 4), y[k] + d)
    return y


def polish(seq, end, c, F, rng, until, at=None, every=8):
    """방침이 만든 순서를 한 군데씩 고친다: 옮기기, 맞바꾸기, 일꾼·파일런·생산 건물을 넣거나 빼기. 넥서스의 수와 유닛의 수는 그대로다.
    (완성 시각, 순서, 본 수). every 명령마다 상태를 남겨 두고 고친 자리의 바로 앞부터 다시 계산한다"""
    seq, n, spare = list(seq), 0, [0, 1] + sorted({a for a in seq if a in MAKERS})

    def marks(seq):
        p, out = at.copy() if at else Grow(c, F), []
        for i, a in enumerate(seq):
            if i % every == 0:
                out.append(p.copy())
            p.add(a)
        return out
    saved = marks(seq)
    while time.time() < until:
        s, L, kind = seq[:], len(seq), rng.random()
        i = rng.randrange(L)
        if kind < 0.45:
            j = min(max(i + rng.choice((-1, 1)) * rng.randint(1, 12), 0), L - 1)
            s.insert(j, s.pop(i))
        elif kind < 0.7:
            j = rng.randrange(L)
            s[i], s[j] = s[j], s[i]
        elif kind < 0.85:
            j = i
            if s[i] not in spare:
                continue
            s.pop(i)
        else:
            j = i
            s.insert(i, rng.choice(spare))
        i = min(i, j)
        if s == seq:
            continue
        n += 1
        p = saved[min(i // every, len(saved) - 1)].copy()
        if all(p.add(a) and p.done < end + 1e-6 for a in s[min(i // every, len(saved) - 1) * every:]) and (p.done, len(s)) <= (end, L):
            if p.done < end - 1e-6 or len(s) < L or rng.random() < 0.2:          # 동점은 가끔만 옮겨 다닌다
                seq, end, saved = s, p.done, marks(s)
    return end, tuple(seq), n


def search(job):
    """기지를 1 + extra 곳 쓰는 계획 가운데 빠른 것들 [(완성 시각, 순서, 방침, 본 수)].
    방침을 무작위로 시작해 조금씩 고치고(시간의 35%), 가장 좋은 것의 순서를 한 군데씩 더 고친다. 고치기 전의 것도 함께 낸다:
    수식에 맞춰 다듬은 순서가 실제로도 빠른지는 OpenBW 에서 고른다"""
    goal, extra, start, seconds, seed, at = (*job, None)[:6]
    c, F, rng, t0 = fm.constants(), sf.load(start), random.Random(seed), time.time()
    pool, n = [], 0
    while time.time() - t0 < 0.25 * seconds or len(pool) < 8 and time.time() - t0 < seconds:
        x = draw(goal, extra, rng, at)
        end, seq = build(goal, x, c, F, at)
        n += 1
        if end < NEVER and seq.count(4) == extra:
            pool.append((end, len(seq), seq, x))
        if n > 4000:
            break
    if not pool:
        return []
    pool = sorted(pool, key=lambda y: y[:2])[:6]
    while time.time() - t0 < 0.35 * seconds:
        i = rng.randrange(len(pool))
        x = nudge(pool[i][3], rng, goal)
        end, seq = build(goal, x, c, F, at)
        n += 1
        if end < NEVER and seq.count(4) == extra and all(seq != y[2] for y in pool):
            worst = max(range(len(pool)), key=lambda j: pool[j][:2])
            if (end, len(seq)) <= pool[worst][:2]:
                pool[worst] = end, len(seq), seq, x
    end, _, seq, x = min(pool, key=lambda y: y[:2])
    end, seq, more = polish(seq, end, c, F, rng, t0 + seconds, at)
    pool.append((end, len(seq), seq, x))
    n += more
    out = {}
    for end, _, seq, x in sorted(pool, key=lambda y: y[:2]):
        out.setdefault(seq, (end, seq, x, n))
    return list(out.values())


def play(jobs, workers=8):
    """[(시작 자리, 목표, 순서)] → [(완성 프레임, 오류)]"""
    from concurrent.futures import ThreadPoolExecutor
    from env import make_env

    def one(job):
        start, goal, seq = job
        with make_env("sc1-openbw", start_player=start) as env:
            o = env.reset(0, units=goal, seed=1)
            for a in seq:
                o = env.step(a)
                if o.done or not o.accepted:
                    break
            return o.end_frame, o.error
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(one, jobs))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("units", nargs="+", help="이름=수 (예: dragoon=40)")
    ap.add_argument("--bases", type=int, nargs="+", default=[1, 2, 3, 4, 5])
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--top", type=int, default=4, help="기지 수마다 OpenBW 에서 돌려 볼 후보 수")
    ap.add_argument("--play", action="store_true")
    ap.add_argument("--out", help="기지 수마다의 가장 빠른 계획을 한 줄씩 덧붙이는 파일 (JSON)")
    a = ap.parse_args()
    for text in a.units:
        goal = {ACTION[k]: int(n) for k, n in (x.split("=") for x in text.split("+"))}
        jobs = [(goal, b - 1, a.start, a.seconds, s) for b in a.bases for s in (1, 2)]
        with ProcessPoolExecutor(10) as ex:
            got = list(ex.map(search, jobs))
        rows = [sorted(got[2 * i] + got[2 * i + 1], key=lambda r: r[0])[:a.top] for i in range(len(a.bases))]
        # 수식의 동점은 실제 동점이 아니다. 상위 후보를 모두 OpenBW 에서 돌려 고른다
        real = iter(play([(a.start, goal, r[1]) for line in rows for r in line], 10) if a.play else [])
        print(" + ".join(f"{KOREAN[NAME[k]]} {n}" for k, n in goal.items()))
        for b, line in zip(a.bases, rows):
            if not line:
                print(f"  기지 {b}: 계획 없음")
                continue
            ran = [(next(real), r) for r in line] if a.play else []
            ok = [(out[0], r) for out, r in ran if out[0]]
            end, r = min(ok, key=lambda y: y[0]) if ok else (None, line[0])
            tail = f" 실제 {end} (후보 {len(line)}개: 실패 {len(line) - len(ok)}, 첫 후보 {ran[0][0][0]}, 오차 {100 * sum(e / r[0] - 1 for e, r in ok) / max(len(ok), 1):+.1f}%)" if ran else ""
            print(f"  기지 {b}: 예상 {r[0]:.0f}{tail} | 일꾼 {4 + r[1].count(0)} 생산 {sum(r[1].count(m) for m in MAKERS)} 가스 {r[1].count(5)} | 멀티를 간 일꾼 수 {r[2]['nexus']}", flush=True)
            for e in [x[1] for x, _ in ran if x[1]][:1]:
                print("     실패:", e)
            if a.out:
                row = {"goal": text, "start": a.start, "bases": b, "predicted": round(r[0]), "actual": end, "tried": len(line), "failed": len(line) - len(ok), "error": round(sum(e / q[0] - 1 for e, q in ok) / max(len(ok), 1), 4), "policy": r[2], "seq": r[1]}
                with open(a.out, "a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")


if __name__ == "__main__":
    main()
