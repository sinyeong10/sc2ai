"""질럿 z 기, 드라군 d 기를 가장 빨리 뽑는 시각을 수식으로 계산한다: T(z, d). 시뮬레이터를 돌리지 않는다.

    .venv/Scripts/python.exe -X utf8 rl/formula.py 3 1        # 질럿 3, 드라군 1: 완성 시각, 표준편차, 명령 순서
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
import json
import math
from pathlib import Path

CONST = Path(__file__).resolve().parent / "formula.json"
COST = {0: 50, 1: 100, 2: 150, 3: 100, 5: 100, 6: 200, 7: 125}
NAMES = {0: "일꾼", 1: "파일런", 2: "게이트", 3: "질럿", 5: "가스", 6: "코어", 7: "드라군"}
NEVER = 1e9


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
    __slots__ = ("c", "t", "changes", "base", "spent", "gas_spent", "used", "workers", "nexus", "pylons", "gates", "core", "gas", "done", "start")

    def __init__(self, c):
        self.c, self.t = c, (-1.0, 0.0)
        self.changes = [(c["start_delay"], c["start_workers"])]     # (시각, 캐는 일꾼 수의 변화), 시각 순
        self.base = (0.0, 50.0, 0)                                  # 여기까지는 다 더했다: (시각, 모은 미네랄, 캐는 일꾼)
        self.spent = self.gas_spent = 0
        self.used, self.workers, self.nexus = c["start_workers"], c["start_workers"], -NEVER
        self.pylons, self.gates, self.core, self.gas = [], [], None, None
        self.done = (0.0, 0.0)                                      # 마지막 유닛의 완성 시각
        self.start = 50                                             # 처음 가진 미네랄. 여기서부터 8씩 는다

    def copy(self):
        o = Plan.__new__(Plan)
        for k in Plan.__slots__:
            setattr(o, k, getattr(self, k))
        o.changes, o.pylons, o.gates = self.changes[:], self.pylons[:], [g[:] for g in self.gates]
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
            m += income(n, self.c) * max(x - at, 0)
            at, n = max(x, at), n + k
        return m + income(n, self.c) * max(t - at, 0)

    def _money(self, need):
        """모은 미네랄이 need 에 닿는 시각과 그때의 수입. 한 번에 8씩 들어오므로 8의 배수로 올린다."""
        need = self.start + 8 * math.ceil((need - self.start) / 8)
        at, m, n = self.base
        if m >= need:
            return at, 0.0
        for x, k in self.changes:
            r = income(n, self.c)
            if x > at:
                if r and m + r * (x - at) >= need:
                    return at + (need - m) / r, r
                m, at = m + r * (x - at), x
            n += k
        r = income(n, self.c)
        return (at + (need - m) / r, r) if r > 0 else (NEVER, 0.0)

    def add(self, a):
        """명령 a 를 가장 이른 시각에 내린다. 할 수 없으면 False."""
        c, at = self.c, (self.t[0] + 1, self.t[1])
        supply = 1 if a == 0 else 2 if a in (3, 7) else 0
        if supply:
            short = self.used + supply - 9
            if short > 0:
                k = math.ceil(short / 8)
                if k > len(self.pylons):
                    return False
                at = max(at, sorted(self.pylons)[k - 1])
        if a in (2, 6):
            k = next((i for i, room in enumerate(c["room"]) if room > len(self.gates) + (self.core is not None)), None)
            if k is None or k >= len(self.pylons):
                return False
            at = max(at, sorted(self.pylons)[k])
        if a in (3, 6, 7):
            if not self.gates:
                return False
            at = max(at, min(g[0] for g in self.gates))
        if a == 5 and self.gas is not None or a == 6 and self.core is not None or a == 7 and (self.core is None or self.gas is None):
            return False
        if a == 7:
            at = max(at, self.core, (self.gas[0] + c["gas_delay"] + (self.gas_spent + 50) / c["gas_rate"], self.gas[1]))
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
        if a == 0:
            self.nexus = max(t + c["latency"], self.nexus + 1) + c["probe"]
            self.workers += 1
            self._change(self.nexus + c["spawn_delay"], 1)
        elif a in (1, 2, 5, 6):
            kind = {1: "pylon", 2: "gateway", 5: "assimilator", 6: "core"}[a]
            done = t + c["travel"][kind] + c["build"][kind]
            self._change(t, -1)                                     # 가고, 돌아와, 새로 캐서 반납할 때까지 못 번다
            self._change(t + c["builder_away"], 1)
            if a == 1:
                self.pylons.append((done, r))
            elif a == 2:
                self.gates.append([(done, r), (-NEVER, 0.0)])
            elif a == 6:
                self.core = done, r
            else:
                self.gas = done, r
                self._change(done + c["gas_leave"], -3)
        else:
            starts = [max(g[0], (t + c["latency"], r), (g[1][0] + 1, g[1][1])) for g in self.gates]
            i = min(range(len(starts)), key=lambda i: starts[i][0])
            end = starts[i][0] + c["make"]["zealot" if a == 3 else "dragoon"], starts[i][1]
            self.gates[i][1] = end
            self.done = max(self.done, end)
            self.gas_spent += 50 if a == 7 else 0
        return True


def constants():
    return json.loads(CONST.read_text(encoding="utf-8"))


def resume(c, obs):
    """게임 중간의 관측(실행기의 Obs)에서 이어 가는 Plan. 본진 하나만 다룬다.
    일꾼이 왕복의 어디쯤인지는 관측에 없으므로 지금부터 평균 수입으로 번다고 본다."""
    x, s, t, build, walk = obs.extra, obs.state, float(obs.frame), c["build"], c["travel"]
    tech, p = x["tech"], Plan(c)
    if tech["nexus"]["ready"] != 1 or tech["nexus"]["building"] or tech["nexus"]["pending"]:
        raise ValueError("수식은 본진 하나에서 잰 상수를 쓴다. 넥서스가 둘이면 풀 수 없다")

    def left(kind, ready, building, pending):
        """건물마다 완성까지 남은 시간. 명령만 나간 건물은 일꾼이 가는 시간까지 센다."""
        return [0.0] * ready + list(building) + [max(walk[kind] - e, 0) + build[kind] for e in pending]
    pylons = left("pylon", 0, x["pylons_building"], x["pylons_pending_elapsed"])
    core = left("core", *(tech["core"][k] for k in ("ready", "building", "pending")))
    gas = left("assimilator", *(tech["assimilator"][k] for k in ("ready", "building", "pending")))
    waiting = [e for k in ("pylons_pending_elapsed", "gateways_pending_elapsed") for e in x[k]] + tech["core"]["pending"] + tech["assimilator"]["pending"]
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
    p.pylons = [(t, 0.0)] * ((s[3] - 9) // 8) + [(t + r, 0.0) for r in pylons]
    for q, r in zip(x["gate_queue"], x["gate_remaining"]):
        p.gates.append([(t, 0.0), (t + r + (q - 1) * c["make"]["zealot"] if q else -NEVER, 0.0)])
        p.done = max(p.done, p.gates[-1][1])
    p.gates += [[(t + r, 0.0), (-NEVER, 0.0)] for r in left("gateway", 0, x["gateways_building"], x["gateways_pending_elapsed"])]
    p.core = (t + core[0], 0.0) if core else None
    p.gas = (t + gas[0] - (c["gas_delay"] if tech["assimilator"]["ready"] else 0), 0.0) if gas else None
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


def neighbours(seq, d):
    """하나 넣기, 하나 빼기, 하나 바꾸기, 두 자리 맞바꾸기. 질럿과 드라군의 수는 그대로 둔다."""
    acts = (0, 1, 2, 5, 6) if d else (0, 1, 2)
    for i in range(len(seq) + 1):
        for a in acts:
            yield seq[:i] + (a,) + seq[i:]
    for i, x in enumerate(seq):
        if x not in (3, 7):
            yield seq[:i] + seq[i + 1:]
            for a in acts:
                if a != x:
                    yield seq[:i] + (a,) + seq[i + 1:]
        for j in range(i + 1, len(seq)):
            if seq[j] != x:
                s = list(seq)
                s[i], s[j] = s[j], x
                yield tuple(s)


def starts(z, d, p):
    """출발점: 파일런 앞 일꾼 a, 파일런 뒤 일꾼 b, 게이트 g, 그 뒤 일꾼 e. 인구가 막히면 파일런을 끼운다. p 에 이미 있는 건물은 뺀다."""
    have, gates = len(p.pylons), len(p.gates)
    tech = [a for a, x in ((5, p.gas), (6, p.core)) if d and x is None]
    for a in (0, 2, 4, 5):
        for b in (0, 1, 3, 5):
            for g in range(0 if gates else 1, max(min(z + d, 8) - gates, 0 if gates else 1) + 1):
                for e in (0, 3, 6, 12):
                    seq, cap, used, builds = [], 9 + 8 * have, p.used, gates + (p.core is not None)
                    tail = [2] * g + [0] * e + tech + [3] * z + [7] * d
                    for x in [0] * a + [1] * (not have) + [0] * b + tail:
                        need = 1 if x == 0 else 2 if x in (3, 7) else 0
                        if x == 1:
                            cap += 8
                        elif used + need > cap or x in (2, 6) and builds >= 4 * (have + seq.count(1)):
                            seq.append(1)
                            cap += 8
                        used += need
                        builds += x in (2, 6)
                        seq.append(x)
                    yield tuple(seq)


def T(z, d, c=None, climbs=6, start=None):
    """start 를 주면(resume) 그 상태에서 z 기, d 기를 더 뽑는다. (가장 빠른 완성 시각, 명령 순서). 출발점 가운데 좋은 climbs 개에서 한 군데씩 고쳐 더 나아지지 않을 때까지 간다."""
    seen, best = _search(z, d, c or constants(), climbs, start)
    return seen[best][0], best


def ranked(z, d, c=None, climbs=6, start=None):
    """T 를 찾으며 계산해 본 순서 가운데 할 수 있는 것을 빠른 순으로."""
    seen, _ = _search(z, d, c or constants(), climbs, start)
    return sorted((s for s in seen if seen[s][0] < NEVER), key=lambda s: (seen[s], s))


def _search(z, d, c, climbs, start):
    if z + d < 1:
        raise ValueError("유닛이 하나는 있어야 한다")
    seen = {}

    def value(s):
        if s not in seen:
            e = end_of(s, c, start=start)
            seen[s] = (e if e is not None else NEVER, len(s))
        return seen[s]
    first = sorted({s for s in starts(z, d, start or Plan(c))}, key=value)[:climbs]
    best = None
    for s in first:
        while True:
            n = min(neighbours(s, d), key=value)
            if value(n) >= value(s):
                break
            s = n
        if best is None or value(s) < value(best):
            best = s
    return seen, best


def text(seq):
    import itertools
    return " ".join(NAMES[a] + (f"×{n}" if n > 1 else "") for a, n in ((k, len(list(g))) for k, g in itertools.groupby(seq)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("zealots", type=int, nargs="?", default=0)
    ap.add_argument("dragoons", type=int, nargs="?", default=0)
    ap.add_argument("--table", action="store_true")
    a = ap.parse_args()
    c = constants()
    if a.table:
        print("| 질럿 \\ 드라군 | " + " | ".join(map(str, range(5))) + " |\n|---|" + "---|" * 5)
        for z in range(7):
            print(f"| {z} | " + " | ".join(f"{T(z, d, c, 3)[0]:.0f}" if z + d else "-" for d in range(5)) + " |", flush=True)
        return
    seq = T(a.zealots, a.dragoons, c)[1]
    e, sd = end_of(seq, c, spread=True)
    s = e * 0.042
    print(f"T({a.zealots}, {a.dragoons}) = {e:.0f} ± {sd:.0f} 프레임 ({int(s) // 60}:{int(s) % 60:02d}) | {text(seq)}")


if __name__ == "__main__":
    main()
