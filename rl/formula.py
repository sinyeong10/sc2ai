"""원하는 유닛을 가장 빨리 뽑는 시각을 수식으로 계산한다: 질럿 z 기와 드라군 d 기는 T(z, d), 그 밖의 유닛은 solve({행동 번호: 수}). 시뮬레이터를 돌리지 않는다.

    .venv/Scripts/python.exe -X utf8 rl/formula.py 3 1        # 질럿 3, 드라군 1: 완성 시각, 표준편차, 명령 순서
    .venv/Scripts/python.exe -X utf8 rl/formula.py --units carrier=1 zealot=2     # 프로토스의 모든 유닛 (bridge/sc1_tech.py 의 이름)
    .venv/Scripts/python.exe -X utf8 rl/formula.py --table    # z 0~6, d 0~4 의 표
    .venv/Scripts/python.exe -X utf8 rl/formula_check.py      # 상수를 재고 OpenBW 기록과 견준다

수식 (유도와 점검 결과: docs/스타1-생산시각-수식.md)
    수입      R(n) = 일꾼 한 기가 더하는 몫의 합. 몫은 덩이 수 P=8 의 1배, 2배, 3배 구간마다 다르고 3배를 넘으면 0 이다.
              1배 구간의 처음 4기는 가까운 덩이에 붙어 조금 더 빠르므로 따로 둔다
    모은 양   M(t) ~ N(50 + ∫R(n(s))ds, σ²)      n(s) = 그 순간 캐고 있는 일꾼. 건설하러 간 일꾼과 가스 일꾼 3기는 뺀다
    명령      t_k  = max(t_(k-1)+1, 필요한 것이 완성된 시각, M(t) 가 지금까지의 비용 합에 닿는 시각, 가스가 모이는 시각)
    완성      건물 = t_k + 이동 + 건설,  유닛 = max(t_k + 응답, 게이트가 비는 시각) + 생산
    T(z, d) = min over 명령 순서 (마지막 유닛의 완성 시각)
상수는 rl/formula.json 에 있다. 맵 하나((2)Astral Balance, P1)에서 잰 값이라 맵이 바뀌면 다시 잰다.
"""
import argparse
import itertools
import json
import math
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent / "bridge"))
from sc1_tech import ACTION, GAS, KOREAN, MAKER, MAKERS, MINERALS as COST, NAME, NEEDS, ONCE, PARTS, SUPPLY, TIME, UNITS, chain  # noqa: E402

CONST = Path(__file__).resolve().parent / "formula.json"
NAMES = {a: KOREAN[k] for a, k in NAME.items()}
WARP, SPAWN = 71, 1              # 건물은 표의 건설 시간보다 71, 유닛은 1프레임 뒤에 완성된다 (게이트 900 → 971, 질럿 600 → 601)
NEVER = 1e9
BIG = (2, 21)                    # 4x3칸 건물. 나머지는 3x2칸이라 파일런 둘레에 더 들어간다


def income(n, c):
    """일꾼 n 기의 프레임당 미네랄. income = [[일꾼 수, 한 기의 몫], ...] 을 앞에서부터 채운다. 남는 일꾼은 벌지 못한다."""
    total = 0.0
    for width, rate in c["income"]:
        if n <= 0:
            break
        total += rate * min(n, width)
        n -= width
    return total


class Plan:
    """명령을 하나씩 더하며 시각을 계산한다. 시각은 (평균, 그 시각을 정한 마지막 미네랄 대기 때의 수입) 쌍이다.
    모은 양의 표준편차가 σ 이므로 미네랄이 정한 시각의 표준편차는 σ / 수입 이고, 그 뒤의 고정 시간은 그대로 더해진다."""
    __slots__ = ("c", "t", "changes", "base", "spent", "gas_spent", "used", "workers", "nexus", "pylons", "lines", "tech", "parts", "gas", "done", "start", "rate", "laid", "due")

    def __init__(self, c):
        self.c, self.t = c, (-1.0, 0.0)
        self.rate = [income(n, c) for n in range(sum(int(w) for w, _ in c["income"]) + 1)]     # 일꾼 수마다의 수입. 끝 칸보다 많으면 끝 칸과 같다
        self.changes = [(c["start_delay"], c["start_workers"])]     # (시각, 캐는 일꾼 수의 변화), 시각 순
        self.base = (0.0, 50.0, 0)                                  # 여기까지는 다 더했다: (시각, 모은 미네랄, 캐는 일꾼)
        self.spent = self.gas_spent = 0
        self.used, self.workers, self.nexus = c["start_workers"], c["start_workers"], -NEVER
        self.pylons, self.gas = [], None
        self.lines = {2: []}                                        # 생산 건물마다 [완성 시각, 마지막 유닛이 나오는 시각]
        self.tech = {}                                              # 하나면 되는 건물의 완성 시각
        self.parts = {}                                             # 아콘으로 합칠 수 있는 템플러의 완성 시각
        self.done = (0.0, 0.0)                                      # 마지막 유닛의 완성 시각
        self.laid = ""                                              # 전력이 필요한 건물의 크기를 지은 순서대로. B = 4x3칸, S = 3x2칸
        self.due = {}                                               # 이어 가는 판에서 이미 만들고 있는 유닛의 완성 시각 {유닛: 시각}
        self.start = 50                                             # 처음 가진 미네랄. 여기서부터 8씩 는다

    def copy(self):
        o = Plan.__new__(Plan)
        for k in Plan.__slots__:
            setattr(o, k, getattr(self, k))
        o.changes, o.pylons, o.tech = self.changes[:], self.pylons[:], dict(self.tech)
        o.lines = {k: [g[:] for g in v] for k, v in self.lines.items()}
        o.parts = {k: v[:] for k, v in self.parts.items()} if self.parts else {}
        return o

    def _change(self, t, k):
        i = len(self.changes)
        while i and self.changes[i - 1][0] > t:
            i -= 1
        self.changes.insert(i, (t, k))

    def mined(self, t):
        """t 까지 모은 미네랄의 평균 (시작 50 포함)."""
        at, m, n = self.base
        for x, k in self.changes:
            if x >= t:
                break
            if x > at:
                m += self.earn(n) * (x - at)
                at = x
            n += k
        return m + self.earn(n) * (t - at) if t > at else m

    def earn(self, n):
        """캐는 일꾼 n 기의 수입"""
        return self.rate[n] if 0 <= n < len(self.rate) else self.rate[-1] if n > 0 else 0.0

    def _money(self, need):
        """모은 미네랄이 need 에 닿는 시각과 그때의 수입. 한 번에 8씩 들어오므로 8의 배수로 올린다."""
        need = self.start + 8 * math.ceil((need - self.start) / 8)
        at, m, n = self.base
        if m >= need:
            return at, 0.0
        for x, k in self.changes:
            if x > at:
                r = self.earn(n)
                if r and m + r * (x - at) >= need:
                    return at + (need - m) / r, r
                m, at = m + r * (x - at), x
            n += k
        r = self.earn(n)
        return (at + (need - m) / r, r) if r > 0 else (NEVER, 0.0)

    def add(self, a):
        """명령 a 를 가장 이른 시각에 내린다. 할 수 없으면 False."""
        c, at = self.c, (self.t[0] + 1, self.t[1])
        supply = SUPPLY[a]
        if supply:
            short = self.used + supply - 9
            if short > 0:
                k = math.ceil(short / 8)
                if k > len(self.pylons):
                    return False
                at = max(at, sorted(self.pylons)[k - 1])
        if a in MAKERS or a in ONCE:
            laid = self.laid + size(a)
            k = next((k for k in range(1, len(self.pylons) + 1) if fits(c, k, laid)), None)
            if k is None:
                return False
            at = max(at, sorted(self.pylons)[k - 1])
        for b in NEEDS[a]:
            if b in MAKERS:
                if not self.lines.get(b):
                    return False
                at = max(at, min(g[0] for g in self.lines[b]))
            elif b != 1:
                if b not in self.tech:
                    return False
                at = max(at, self.tech[b])
        if a == 5 and self.gas is not None or a in self.tech:
            return False
        if GAS[a]:
            if self.gas is None:
                return False
            at = max(at, (self.gas[0] + c["gas_delay"] + (self.gas_spent + GAS[a]) / c["gas_rate"], self.gas[1]))
        if a in PARTS:
            pair = sorted(self.parts.get(PARTS[a], ()))[:2]
            if len(pair) < 2:
                return False
            at = max(at, pair[1])
        money, rate = self._money(self.spent + COST[a])
        if money >= NEVER:
            return False
        if money > at[0]:
            at = money, rate
        t, r = at
        # 여기부터 상태를 바꾼다. 시각은 뒤로 가지 않으므로 t 앞의 채취는 한 값으로 접는다
        m, n, rest = self.mined(t), self.base[2], []
        for x, k in self.changes:
            if x < t:
                n += k
            else:
                rest.append((x, k))
        self.base, self.changes = (t, m, n), rest
        self.t, self.spent, self.used = at, self.spent + COST[a], self.used + supply
        self.gas_spent += GAS[a]
        if a == 0:
            self.nexus = max(t + c["latency"], self.nexus + 1) + c["probe"]
            self.workers += 1
            self._change(self.nexus + c["spawn_delay"], 1)
        elif a in PARTS:
            for x in pair:
                self.parts[PARTS[a]].remove(x)
            self.done = max(self.done, (t + c["merge"], r), self.due.get(a, self.done))
        elif a not in MAKER:
            walk, build = times(a, c)
            done = t + walk + build
            self._change(t, -1)                                     # 가고, 돌아와, 새로 캐서 반납할 때까지 못 번다
            self._change(t + c["builder_away"], 1)
            if a == 1:
                self.pylons.append((done, r))
            elif a in MAKERS:
                self.laid = laid
                self.lines.setdefault(a, []).append([(done, r), (-NEVER, 0.0)])
            elif a in ONCE:
                self.laid = laid
                self.tech[a] = done, r
            else:
                self.gas = done, r
                self._change(done + c["gas_leave"], -3)
        else:
            line = self.lines[MAKER[a]]
            starts = [max(g[0], (t + c["latency"], r), (g[1][0] + 1, g[1][1])) for g in line]
            i = min(range(len(starts)), key=lambda i: starts[i][0])
            end = starts[i][0] + TIME[a] + SPAWN, starts[i][1]
            line[i][1] = end
            self.done = max(self.done, end, self.due.get(a, end))      # 목표는 그 유닛의 수다. 이미 만들던 같은 유닛도 나와야 끝난다
            if a in (12, 13):
                self.parts.setdefault(a, []).append(end)
        return True


def size(a):
    return "B" if a in BIG else "S"


def fits(c, pylons, laid):
    """파일런 pylons 개의 전력 안에 laid(건물 크기를 지은 순서대로 쓴 것)가 들어가는가. 파일런이 하나면 순서까지 따지고, 둘부터는 큰 것을 먼저 지은 수로 본다."""
    if pylons < 1:
        return False
    if pylons == 1:
        if laid[0] != "B":                                          # 게이트보다 포지를 먼저 지은 경우. 잰 적이 없어 게이트가 먼저인 것으로 본다
            laid = "B" + laid.replace("B", "", 1)
        return any(x.startswith(laid) for x in c["room_orders"])
    row, big = c["rooms"][min(pylons, len(c["rooms"])) - 1], max(laid.count("B"), 1)
    return big <= len(row) and len(laid) <= row[big - 1]


def times(a, c):
    """건물 a 의 (일꾼이 가는 시간, 건설 시간)"""
    return c["travel"][NAME[a]], c["build"].get(NAME[a], TIME[a] + WARP)


def constants():
    return json.loads(CONST.read_text(encoding="utf-8"))


def resume(c, obs):
    """게임 중간의 관측(실행기의 Obs)에서 이어 가는 Plan. 본진 하나만 다룬다.
    일꾼이 왕복의 어디쯤인지는 관측에 없으므로 지금부터 평균 수입으로 번다고 본다."""
    x, s, t, p = obs.extra, obs.state, float(obs.frame), Plan(c)
    tech, now = x.get("buildings") or x["tech"], (t, 0.0)
    if tech["nexus"]["ready"] != 1 or tech["nexus"]["building"] or tech["nexus"]["pending"]:
        raise ValueError("수식은 본진 하나에서 잰 상수를 쓴다. 넥서스가 둘이면 풀 수 없다")

    def left(a, ready=0):
        """건물마다 완성까지 남은 시간. 명령만 나간 건물은 일꾼이 가는 시간까지 센다."""
        b, (walk, build) = tech.get(NAME[a]) or {"ready": 0, "building": [], "pending": []}, times(a, c)
        if a in (1, 2):
            k = {1: "pylons", 2: "gateways"}[a]
            b = {"building": x[k + "_building"], "pending": x[k + "_pending_elapsed"]}
        waiting.extend(b["pending"])
        return [0.0] * (b["ready"] if ready else 0) + list(b["building"]) + [max(walk - e, 0) + build for e in b["pending"]]
    waiting = []
    pylons, gas = left(1), left(5, 1)
    lines = {a: left(a) for a in MAKERS}
    once = {a: left(a, 1) for a in ONCE}
    if (tech.get("forge") or {}).get("pending"):
        waiting += tech["forge"]["pending"]
    p.start = s[0] - x["reserved_minerals"]
    p.base = t, p.start, max(s[4] - 3 * tech["assimilator"]["ready"] - len(waiting), 0)
    p.t, p.changes = (t - 1, 0.0), []
    for e in waiting:
        p._change(t + max(c["builder_away"] - e, 0), 1)
    queue = x["nexus_queue"]
    p.workers, p.used = s[4] + queue, max(s[2], x["supply_issued"])      # supply_issued 는 대기열까지 센 인구다
    for i in range(queue):
        p.nexus = t + x["nexus_remaining"] + i * c["probe"]
        p._change(p.nexus + c["spawn_delay"], 1)
    p.pylons = [now] * ((s[3] - 9) // 8) + [(t + r, 0.0) for r in pylons]
    busy = x.get("lines") or {"gateway": [r + (q - 1) * (TIME[3] + SPAWN) if q else 0 for q, r in zip(x["gate_queue"], x["gate_remaining"])]}
    for a in MAKERS:
        for r in busy.get(NAME[a], ()):
            p.lines.setdefault(a, []).append([now, (t + r, 0.0) if r else (-NEVER, 0.0)])
        for r in lines[a]:
            p.lines.setdefault(a, []).append([(t + r, 0.0), (-NEVER, 0.0)])
    # 이미 만들고 있는 것. 뽑으려는 유닛과 같은 것만 완성 시각에 든다 (2026-12-23: 종류를 가리지 않아, 아비터가 나오기 전에 끝나는 순서가 모두 동점이 됐다)
    units = x.get("units") or {}
    if any("last" in u for u in units.values()):
        p.due = {a: (t + units[NAME[a]]["last"], 0.0) for a in MAKER if "last" in units.get(NAME[a], ())}
    else:                                                   # 종류를 모르는 예전 기록과 경량 시뮬레이터는 그 건물에서 나오는 것 전부로 본다
        p.due = {a: (t + max(busy[NAME[m]]), 0.0) for a, m in MAKER.items() if any(busy.get(NAME[m], ()))}
    p.due.update({a: (t + c["merge"], 0.0) for a in PARTS if units.get(NAME[a], {}).get("in_production")})
    p.tech = {a: (t + min(r), 0.0) for a, r in once.items() if r}
    if any((tech.get("forge") or {}).values()):
        p.tech[14] = now                                    # 쓰지는 않지만 파일런 둘레의 자리를 차지한다
    big = sum(len(p.lines.get(a, ())) for a in BIG)             # 지은 순서를 모르면(예전 기록) 자리가 덜 나는 쪽(큰 것 먼저)으로 본다
    p.laid = x["laid"] if "laid" in x else "B" * big + "S" * (len(p.tech) + sum(map(len, p.lines.values())) - big)
    # 이미 있는 템플러는 아콘의 재료가 된다. 만드는 중인 것은 그 가운데 마지막이 나오는 때에 맞춘다
    for a in PARTS.values():
        u = units.get(NAME[a], {})
        p.parts[a] = [now] * u.get("done", 0) + [p.due.get(a, now)] * u.get("in_production", 0)
    p.gas = (t + min(gas) - (c["gas_delay"] if tech["assimilator"]["ready"] else 0), 0.0) if gas else None
    p.gas_spent = x["reserved_gas"] - x["gas"]
    if gas and not tech["assimilator"]["ready"]:
        p._change(p.gas[0] + c["gas_leave"], -3)
    return p


def end_of(seq, c, spread=False, start=None):
    """명령 순서 하나의 완성 시각(평균). 할 수 없는 순서면 None. spread=True 면 (평균, 표준편차)."""
    p = start.copy() if start else Plan(c)
    for a in seq:
        if not p.add(a):
            return (None, None) if spread else None
    if not spread:
        return p.done[0]
    return p.done[0], (c["sd_minerals"] / p.done[1] if p.done[1] else 0.0)


def neighbours(seq, acts):
    """하나 넣기, 하나 빼기, 하나 바꾸기, 두 자리 맞바꾸기, 하나 옮기기. acts = 넣고 뺄 수 있는 명령. 유닛의 수는 그대로 둔다."""
    for i in range(len(seq) + 1):
        for a in acts:
            yield seq[:i] + (a,) + seq[i:]
    for i, x in enumerate(seq):
        if x in acts:
            yield seq[:i] + seq[i + 1:]
            for a in acts:
                if a != x:
                    yield seq[:i] + (a,) + seq[i + 1:]
        for j in range(i + 1, len(seq)):
            if seq[j] != x:
                s = list(seq)
                s[i], s[j] = s[j], x
                yield tuple(s)
        rest = seq[:i] + seq[i + 1:]
        for j in range(len(seq)):
            if abs(i - j) > 1 and (i == 0 or seq[i - 1] != x):
                yield rest[:j] + (x,) + rest[j:]


def goal_of(z, d):
    return {a: n for a, n in ((3, z), (7, d)) if n}


def moves(goal, p=None):
    """목표에 쓸모 있는 건물과 일꾼. 이미 있는 테크 건물은 뺀다."""
    need = chain(goal)
    return (0, 1, *(a for a in (2, 5, *ONCE, 18, 21) if a in need and not (p and (a in p.tech or a == 5 and p.gas is not None))))


def expand(goal, p):
    """목표를 만들 유닛의 목록으로 바꾼다. 아콘은 모자라는 템플러를 먼저 만들고 합친다."""
    out = []
    for a, n in sorted(goal.items(), key=lambda x: (x[0] in PARTS, x[0])):
        if a in PARTS:
            out += [PARTS[a]] * max(2 * n - len(p.parts.get(PARTS[a], ())), 0)
        out += [a] * n
    return out


def starts(goal, p):
    """출발점: 파일런 앞 일꾼 a, 파일런 뒤 일꾼 b, 게이트 g, 그 뒤 일꾼 e, 로보틱스나 스타게이트 m. 인구가 막히면 파일런을 끼운다. p 에 이미 있는 건물은 뺀다."""
    units, need = expand(goal, p), chain(goal)
    have, gates, c = len(p.pylons), len(p.lines[2]), p.c
    made = {m: sum(MAKER.get(u) == m for u in units) for m in MAKERS}
    tech = [a for a in (5, 6, 21, 18, 10, 11, 19, 20, 22, 23) if a in need and not (a in p.tech or p.lines.get(a) or a == 5 and p.gas is not None)]
    low = 0 if gates or 2 not in need else 1
    more = [m for m in MAKERS[1:] if made[m] > 1]
    for a in (0, 2, 4, 5):
        for b in (0, 1, 3, 5):
            for g in range(low, max(min(made[2], 8) - gates, low) + 1):
                for e in (0, 3, 6, 12):
                    for m in itertools.product(*(range(min(made[x], 4) - (x in tech) - len(p.lines.get(x, ())) + 1 or 1) for x in more)):
                        seq, cap, used, laid = [], 9 + 8 * have, p.used, p.laid
                        tail = [2] * g + [0] * e + tech + [x for x, n in zip(more, m) for _ in range(n)] + units
                        for x in [0] * a + [1] * (not have) + [0] * b + tail:
                            if x in MAKERS or x in ONCE:
                                laid += size(x)
                            if x == 1:
                                cap += 8
                            elif used + SUPPLY[x] > cap or (x in MAKERS or x in ONCE) and not fits(c, have + seq.count(1), laid):
                                seq.append(1)
                                cap += 8
                            used += SUPPLY[x]
                            seq.append(x)
                        yield tuple(seq)


def T(z, d, c=None, climbs=8, start=None):
    """start 를 주면(resume) 그 상태에서 z 기, d 기를 더 뽑는다. (가장 빠른 완성 시각, 명령 순서). 출발점 가운데 좋은 climbs 개에서 한 군데씩 고쳐 더 나아지지 않을 때까지 간다."""
    return solve(goal_of(z, d), c, climbs, start)


def solve(goal, c=None, climbs=8, start=None):
    """T 와 같다. goal = {유닛의 행동 번호: 더 뽑을 수}"""
    seen, best = _search(goal, c or constants(), climbs, start)
    return seen[best][0], best


def ranked(goal, c=None, climbs=8, start=None):
    """solve 를 찾으며 계산해 본 순서 가운데 할 수 있는 것을 빠른 순으로."""
    seen, _ = _search(goal, c or constants(), climbs, start, slack=500)
    return sorted((s for s in seen if seen[s][0] < NEVER), key=lambda s: (seen[s], s))


def _search(goal, c, climbs, start, slack=0.01):
    """(계산한 순서의 값, 가장 좋은 순서). 고치고 있는 순서보다 slack 넘게 늦은 것은 끝까지 계산하지 않고 뺀다. 답은 바뀌지 않는다."""
    if sum(goal.values()) < 1:
        raise ValueError("유닛이 하나는 있어야 한다")
    seen, acts, begin = {}, moves(goal, start), start or Plan(c)
    base, plans, limit = (), [begin], NEVER                         # 지금 고치고 있는 순서와, 그 명령을 k 개까지 내린 상태
    late = {}                                                       # 계산하다 만 순서: 적어도 이때보다 늦다

    def value(s):
        """(완성 시각, 길이). 시각이 같을 때 자원이 많이 남는 쪽을 고르지 않는다. 수식의 동점은 실제 동점이 아니어서,
        일꾼을 더 뽑는 쪽을 고르면 증명된 최적과 같은 상태가 40개 중 35개에서 31개로 줄었다 (2026-12-23). 그 규칙은 OpenBW 로 재는 빌드 책에만 쓴다"""
        if late.get(s, 0) > limit:
            return late[s], len(s)
        if s not in seen:
            k = 0                                                   # base 와 앞의 k 개가 같다. 거기서부터만 계산한다
            while k < len(plans) - 1 and k < len(s) and s[k] == base[k]:
                k += 1
            p = plans[k].copy()
            tail = c["merge"] if s[-1] in PARTS else TIME[s[-1]]    # 마지막 명령을 내리고도 이만큼은 더 걸린다
            if s[-1] not in UNITS:                                  # 마지막 유닛 뒤의 명령은 쓸모없다
                seen[s] = NEVER, len(s)
                return seen[s]
            for a in s[k:]:
                if not p.add(a):
                    seen[s] = NEVER, len(s)
                    return seen[s]
                if p.t[0] + tail > limit:                           # 고치고 있는 것보다 늦는 것이 확실하면 그만 계산한다
                    late[s] = p.t[0] + tail
                    return late[s], len(s)
            seen[s] = p.done[0], len(s)
        return seen[s]
    first = sorted(set(starts(goal, start or Plan(c))), key=value)[:climbs]
    best = None
    for s in first:
        while True:
            base, plans, limit = s, [begin], value(s)[0] + slack
            for a in s:
                p = plans[-1].copy()
                if not p.add(a):
                    break
                plans.append(p)
            n = min(neighbours(s, acts), key=value)
            if value(n) >= value(s):
                break
            s = n
        if best is None or value(s) < value(best):
            best = s
    return seen, best


def text(seq):
    return " ".join(NAMES[a] + (f"×{n}" if n > 1 else "") for a, n in ((k, len(list(g))) for k, g in itertools.groupby(seq)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("zealots", type=int, nargs="?", default=0)
    ap.add_argument("dragoons", type=int, nargs="?", default=0)
    ap.add_argument("--units", nargs="+", default=[], help="이름=수 (예: carrier=1 zealot=2)")
    ap.add_argument("--table", action="store_true")
    a = ap.parse_args()
    c = constants()
    if a.table:
        print("| 질럿 \\ 드라군 | " + " | ".join(map(str, range(5))) + " |\n|---|" + "---|" * 5)
        for z in range(7):
            print(f"| {z} | " + " | ".join(f"{T(z, d, c)[0]:.0f}" if z + d else "-" for d in range(5)) + " |", flush=True)
        return
    goal = goal_of(a.zealots, a.dragoons)
    for x in a.units:
        name, n = x.split("=")
        goal[ACTION[name]] = goal.get(ACTION[name], 0) + int(n)
    seq = solve(goal, c)[1]
    e, sd = end_of(seq, c, spread=True)
    s = e * 0.042
    print(f"{' + '.join(f'{NAMES[k]} {n}' for k, n in goal.items())} = {e:.0f} ± {sd:.0f} 프레임 ({int(s) // 60}:{int(s) % 60:02d}) | {text(seq)}")


if __name__ == "__main__":
    main()
