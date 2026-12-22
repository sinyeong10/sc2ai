"""스타1 경량 시뮬레이터 (sc1-python). OpenBW 엔진과 빌드 실행기의 규칙을 빌드 최적화에 필요한 만큼만 옮겼다.

일꾼을 한 기씩 사건 단위로 계산한다. 근거:
- 채취: third_party/openbw/bwgame.h 의 order_MoveToMinerals / MiningMinerals / ReturnMinerals.
  한 덩이는 한 번에 한 기. 도착했는데 차 있으면 8타일 안의 가장 가까운 빈 덩이로 옮기고 그 덩이를 계속 쓴다. 없으면 차례를 기다린다.
- 비용·생산 시간·인구: data/sc1_units.json (서브모듈의 UnitType.cpp 에서 추출).
- 이동 시간과 연출 시간: data/sc1_maps/<맵>.json (OpenBW 기록에서 측정, tools/calibrate_sc1.py).
- 명령 처리: bridge/cpp/src/BuildExecutor.cpp. 조건이 되는 첫 프레임에 한 프레임 한 명령, 건설 비용은 명령 때 예약,
  건설 일꾼은 미네랄을 들지 않은 것 중 기준점에 가장 가까운 것, 질럿은 생산을 가장 먼저 시작할 게이트(짓는 중 포함).

기존 sc1_sim.SC1Sim 과 같은 메서드(step, copy, lower_bound, end, times)를 가져 같은 탐색 함수에 넣을 수 있다.
표준 라이브러리만 쓴다.
"""
from __future__ import annotations

import copy
import heapq
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from env import BuildEnv, Obs  # noqa: E402
from sc1_config import DEFAULT_START_PLAYER, NO_CHANGE_FACTOR, map_name, profile_path  # noqa: E402

UNITS = json.loads((Path(__file__).resolve().parent / "data" / "sc1_units.json").read_text(encoding="utf-8"))["units"]
ACTIONS = {0: "probe", 1: "pylon", 2: "gateway", 3: "zealot"}
COST = {a: UNITS[n]["minerals"] for a, n in ACTIONS.items()}
START_MINERALS, START_WORKERS, TRIP, QUEUE = 50, 4, 8, 5
NO_CHANGE = int(max(UNITS[n]["time"] for n in ACTIONS.values()) * NO_CHANGE_FACTOR)   # 게이트 900 → 1350
FINISHED = "episode already finished"
SEARCH_RANGE = 8 * 32                     # 빈 덩이를 찾는 범위 (order_MoveToMinerals)
GO, MINE, BACK, BUILD = range(4)          # 일꾼 상태. MINE 은 차례를 기다리는 동안을 포함한다
ARRIVE, DELIVER, SPAWN, PLACED, CHECK = range(5)   # CHECK: 건물 완성·질럿 완성. 기다리던 명령의 조건을 다시 본다


class NoProfile(FileNotFoundError):
    """맵의 이동 시간 자료가 없다. 다른 맵의 자료로 대신하지 않는다."""


class Profile:
    """맵 자료 + 미리 계산한 값. 시뮬레이터 여럿이 함께 읽기만 한다."""

    def __init__(self, data):
        self.map = data["map"]
        self.go, self.ret, self.mine, self.spawn = data["go"], data["return"], data["mine"], data["spawn"]
        self.hop, self.start = data["hop"], data["start"]
        self.stand, self.drop, self.spawn_at = data["stand"], data["drop"], data["spawn_at"]
        self.place, self.back = data["place"], data["back"]
        self.pylon_at, self.gateway_at = data["pylon_at"], data["gateway_at"]
        self.pylon_anchor, self.gateway_anchor = data["pylon_anchor"], data["gateway_anchor"]
        self.latency = data["latency"]
        self.gateway_room = data["gateway_room"]        # 완성된 파일런이 1, 2, ... 개일 때 들어간 게이트의 최대 수
        self.no_change = NO_CHANGE
        self.logic = True                               # False 면 검증 모드: 논리 규칙은 적기만 하고 끝내지 않는다
        n = len(self.go)
        self.n = n
        unit, building = data["unit_extra"], data["building_extra"]
        self.probe, self.zealot = UNITS["probe"]["time"] + unit, UNITS["zealot"]["time"] + unit
        self.pylon, self.gateway = UNITS["pylon"]["time"] + building, UNITS["gateway"]["time"] + building
        self.warp = building
        xy = data["patches"]
        gap = lambda p, q: _edge_gap(self.stand[p], xy[q])  # noqa: E731
        self.near = [[q for q in sorted(range(n), key=lambda q: gap(p, q)) if q != p and gap(p, q) <= SEARCH_RANGE] for p in range(n)]
        nexus = data["nexus"]
        self.order = sorted(range(n), key=lambda p: (_dist(xy[p], nexus), p))   # 새 일꾼 배정에서 같은 수일 때의 순서
        self.trip = [self.go[p] + self.mine[p] + self.ret[p] for p in range(n)]
        self.rate = TRIP * n / sum(self.trip)                                   # 일꾼 한 기의 평균 수입 (겹침 없을 때)
        self.cap_rate = sum(TRIP / m for m in self.mine)                        # 덩이가 쉬지 않을 때의 한계 수입


def _dist(a, b):
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _edge_gap(unit, patch):
    """일꾼 중심에서 덩이(64×32) 가장자리까지."""
    return _dist((max(abs(unit[0] - patch[0]) - 32, 0), max(abs(unit[1] - patch[1]) - 16, 0)), (0, 0))


_profiles = {}


def load_profile(map=None) -> Profile:
    path = profile_path(map)
    if path not in _profiles:
        if not path.exists():
            name = map_name(map)
            raise NoProfile(f"맵 '{name}' 의 이동 시간 자료가 없다: {path}\nOpenBW 로 만든다:\n"
                            f'  python -X utf8 bridge/tools/record_sc1.py --map "{name}" --out build-openbw/records/map.jsonl\n'
                            f"  python -X utf8 bridge/tools/calibrate_sc1.py build-openbw/records/map.jsonl")
        _profiles[path] = Profile(json.loads(path.read_text(encoding="utf-8")))
    return _profiles[path]


class EngineSim:
    __slots__ = ("F", "target", "t", "end", "times", "error", "minerals", "events", "free_at", "patch", "phase", "since", "until",
                 "origin", "mined", "used", "nexus", "pylons", "gates", "making", "n_pylon", "n_gate", "n_zealot",
                 "changed", "stopped", "never")

    def __init__(self, profile: Profile, target: int):
        F = self.F = profile
        self.target = target
        self.t, self.end, self.times, self.error = -1, None, [], None
        self.minerals = START_MINERALS                    # 예약한 건설 비용을 뺀 값
        self.free_at = [0.0] * F.n                        # 덩이가 비는 시각
        # 일꾼별: 덩이, 상태, 지금 구간의 시작·끝 시각과 출발점, 이번 채취가 끝나는 시각
        self.patch = [p for p, _, _ in F.start]
        self.phase = [GO] * len(F.start)
        self.since = [2.0] * len(F.start)
        self.until = [float(a) for _, a, _ in F.start]
        self.origin = [(x, F.spawn_at[1]) for _, _, x in F.start]
        self.mined = [0.0] * len(F.start)
        self.events = [(a, i, ARRIVE) for i, a in enumerate(self.until)]
        heapq.heapify(self.events)
        self.used = START_WORKERS                         # 인구 (큐에 있는 유닛 포함)
        self.nexus = []                                   # 큐에 있는 일꾼의 완성 시각
        self.pylons = []                                  # 완성 시각 (놓인 뒤에 안다)
        self.gates = []                                   # [완성 시각, 질럿 완성 시각들]
        self.making = []                                  # 질럿 완성 시각
        self.n_pylon = self.n_gate = self.n_zealot = 0    # 명령한 수
        self.changed = 0.0                                # 유닛·건물이 마지막으로 바뀐 시각
        self.stopped = None                               # 명령이 동작하지 않아 끝난 프레임
        self.never = None                                 # 검증 모드: 논리 규칙이 불가능하다고 본 (이유, 프레임)

    def copy(self):
        o = EngineSim.__new__(EngineSim)
        o.F, o.target, o.t, o.end, o.error = self.F, self.target, self.t, self.end, self.error
        o.minerals, o.used = self.minerals, self.used
        o.changed, o.stopped, o.never = self.changed, self.stopped, self.never
        o.n_pylon, o.n_gate, o.n_zealot = self.n_pylon, self.n_gate, self.n_zealot
        for k in ("times", "events", "free_at", "patch", "phase", "since", "until", "origin", "mined", "nexus", "pylons", "making"):
            setattr(o, k, getattr(self, k)[:])
        o.gates = [[r, q[:]] for r, q in self.gates]
        return o

    # ---- 사건
    def _advance(self, t):
        """t 프레임까지의 사건을 처리한다."""
        ev, F = self.events, self.F
        while ev and ev[0][0] <= t:
            now, w, kind = heapq.heappop(ev)
            if kind >= SPAWN:
                self.changed = now
            if kind == ARRIVE:
                p = self.patch[w]
                if self.free_at[p] > now:
                    q = next((q for q in F.near[p] if self.free_at[q] <= now), None)
                    if q is not None:
                        self._go(w, q, now, F.hop[p][q], F.stand[p])
                        continue
                done = max(now, self.free_at[p]) + F.mine[p]
                self.free_at[p] = self.mined[w] = done
                self.phase[w], self.since[w], self.until[w] = MINE, now, done + F.ret[p]
                heapq.heappush(ev, (self.until[w], w, DELIVER))
            elif kind == DELIVER:
                self.minerals += TRIP
                p = self.patch[w]
                self._go(w, p, now, F.go[p], F.drop[p])
            elif kind == SPAWN:
                load = [0] * F.n
                for p in self.patch:
                    load[p] += 1
                p = min(F.order, key=lambda p: load[p])
                self.patch.append(p)
                self.mined.append(0.0)
                self.phase.append(GO)
                self.since.append(now)
                self.until.append(now + F.spawn[p])
                self.origin.append(F.spawn_at)
                heapq.heappush(ev, (now + F.spawn[p], len(self.patch) - 1, ARRIVE))
            elif kind == PLACED:                          # w 는 일꾼 번호, origin 에 건물 자리가 있다
                spot = self.origin[w]
                p = self.patch[w]
                self._go(w, p, now, F.back[0] + F.back[1] * _dist(spot, F.stand[p]), spot)

    def _go(self, w, p, now, dur, origin):
        self.patch[w], self.phase[w], self.origin[w] = p, GO, origin
        self.since[w], self.until[w] = now, now + dur
        heapq.heappush(self.events, (now + dur, w, ARRIVE))

    def _position(self, w, t):
        F, p = self.F, self.patch[w]
        a, b = self.origin[w], F.stand[p]
        if self.phase[w] == MINE:
            return b
        k = min(1.0, max(0.0, (t - self.since[w]) / max(self.until[w] - self.since[w], 1e-9)))
        return a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k

    def _send_builder(self, t, anchor, spot):
        """건설 일꾼을 보낸다. 놓이는 시각을 돌려준다. 모두 미네랄을 들고 있으면 None."""
        best, best_d, best_xy = None, 1e18, None
        for w, phase in enumerate(self.phase):
            if phase == BUILD or phase == MINE and self.mined[w] <= t:
                continue
            xy = self._position(w, t)
            d = _dist(xy, anchor)
            if d < best_d:
                best, best_d, best_xy = w, d, xy
        if best is None:
            return None
        if self.phase[best] == MINE and self.free_at[self.patch[best]] == self.mined[best]:
            self.free_at[self.patch[best]] = float(t)     # 캐던 덩이를 비운다
        self.events = [e for e in self.events if e[1] != best]
        placed = t + max(3.0, self.F.place[0] + self.F.place[1] * _dist(best_xy, spot))
        self.phase[best], self.origin[best], self.since[best], self.until[best] = BUILD, spot, t, placed
        self.events.append((placed, best, PLACED))
        heapq.heapify(self.events)
        return placed

    # ---- 명령
    def _refuse(self, why, t=None):
        """명령이 동작하지 않는다: 판을 끝낸다. 이 뒤의 명령은 받지 않는다."""
        self.error = why
        if self.stopped is None and self.end is None:
            self.stopped = max(self.t, 0) if t is None else t
        return None

    def wait(self, frames):
        """명령 없이 frames 만큼 보낸다 (행동 8). 도착한 프레임을 돌려준다."""
        self.t = max(self.t, self.end or 0, self.stopped or 0) + 1 + frames
        self._advance(self.t)
        return self.t

    def cap_at(self, t):
        return UNITS["nexus"]["supply_provided"] + UNITS["pylon"]["supply_provided"] * sum(1 for c in self.pylons if c <= t)

    def impossible(self, a, t):
        """논리적으로 불가능한 이유 또는 None. 이미 내린 명령이 모두 완성되고 미네랄이 얼마든지 모여도 조건이 채워지지 않는 명령이다.
        실행기의 BuildExecutor::impossible 과 같은 규칙. tools/verify_logic.py 로 10분 동안 변화가 없음을 확인한 것만 넣는다."""
        u = UNITS[ACTIONS[a]]
        total = min(200, 9 + 8 * self.n_pylon)
        if u["supply_required"] and self.used + u["supply_required"] > total:
            return "supply maxed (200)" if total >= 200 else "supply impossible (need pylon)"
        if a == 3 and not self.n_gate:
            return "requires Protoss_Gateway"
        if a == 2 and not self.n_pylon:
            return "no pylon"
        return None                                       # 파일런 둘레에 자리가 없는 경우는 논외로 둔다. 변화 없는 시간으로 끝난다

    def available(self):
        """지금 고를 수 있는 명령: 필요한 건물이 완성돼 있고, 인구가 남고, 생산 줄이 비어 있다. 미네랄은 따지지 않는다.
        짓는 중인 것은 아직 없는 것으로 본다. 실행기의 BuildExecutor::availableNow 와 같다."""
        if self.end is not None or self.stopped is not None:
            return []
        t = max(self.t, 0)
        room = self.cap_at(t) - self.used
        out = [1]
        if room >= UNITS["probe"]["supply_required"] and sum(1 for c in self.nexus if c > t) < QUEUE:
            out.insert(0, 0)
        if any(c <= t for c in self.pylons):
            out.append(2)
        if room >= UNITS["zealot"]["supply_required"] and any(r <= t and sum(1 for c in q if c > t) < QUEUE for r, q in self.gates):
            out.append(3)
        return out

    def ready(self):
        """available 중 기다림 없이 바로 다음 프레임에 실행되는 명령."""
        out, t = [], self.t + 1
        for a in self.available():
            if self.minerals + TRIP * len(self.patch) < COST[a]:
                continue
            s = self.copy()
            s._advance(t)
            if s.minerals >= COST[a] and s._issue(a, t):
                out.append(a)
        return out

    def step(self, a):
        """명령 a 를 실행하고 실행 프레임을 돌려준다. 동작하지 않으면 None 이고 판이 끝나며 error 에 이유가 남는다.

        기다리는 동안 NO_CHANGE 프레임(가장 긴 생산·건설 시간의 1.5배) 동안 유닛·건물에 변화가 없으면 동작하지 않는 것으로 본다.
        영영 불가능한 것이 분명하면 기다리지 않는다. 적이 없어 밖에서 상황이 바뀔 일도 없다."""
        F, name = self.F, ACTIONS.get(a)
        if self.end is not None or self.stopped is not None:
            return self._refuse(FINISHED)
        if name is None:
            return self._refuse(f"unknown action {a} (sc1-python 은 {sorted(ACTIONS)} 와 8, 9 만 안다)")
        u, cost = UNITS[name], COST[a]
        self.never = None
        asked = t = self.t + 1
        while True:                                       # 조건은 사건이 있을 때만 바뀐다. 일꾼이 있는 한 사건은 늘 남아 있다
            limit = max(self.changed, asked) + F.no_change
            if t >= limit:
                full = a == 2 and self.pylons and self.n_gate >= F.gateway_room[min(len(self.pylons), len(F.gateway_room)) - 1]
                return self._refuse(f"no change for {F.no_change} frames" + (" (waiting: no build tile)" if full else ""), _ceil(limit))
            self._advance(t)
            why = self.impossible(a, t)
            if why and F.logic:
                return self._refuse(why, None if t == asked else t)
            if why and self.never is None:
                self.never = (why, t)
            late = False
            if self.minerals >= cost and (not u["supply_required"] or self.used + u["supply_required"] <= self.cap_at(t)):
                if self._issue(a, t):
                    break
            while self.minerals < cost and t < limit:                   # 돈이 모일 때까지는 다른 조건을 볼 필요가 없다
                t = max(t + 1, _ceil(self.events[0][0]))
                self._advance(t)
                late = True
            if not late:
                t = max(t + 1, _ceil(self.events[0][0]))
        self.minerals -= cost
        self.used += u["supply_required"]
        self.t = t
        self.times.append(t)
        return t

    def _issue(self, a, t):
        F = self.F
        if a == 0:
            self.nexus = [c for c in self.nexus if c > t]
            if len(self.nexus) >= QUEUE:
                return False
            done = max(t + F.latency, self.nexus[-1] + 1 if self.nexus else 0) + F.probe
            self.nexus.append(done)
            heapq.heappush(self.events, (done, -1, SPAWN))
            return True
        if a == 1:
            spot = F.pylon_at[min(self.n_pylon, len(F.pylon_at) - 1)]
            placed = self._send_builder(t, F.pylon_anchor[1 if any(c - F.pylon <= t for c in self.pylons) else 0], spot)
            if placed is None:
                return False
            self.n_pylon += 1
            self.pylons.append(placed + F.pylon)
            heapq.heappush(self.events, (placed + F.pylon, -1, CHECK))
            return True
        if a == 2:
            ready = sum(1 for c in self.pylons if c <= t)
            if not ready:
                return False
            if self.n_gate >= F.gateway_room[min(ready, len(F.gateway_room)) - 1]:
                return False
            placed = self._send_builder(t, F.gateway_anchor, F.gateway_at[min(self.n_gate, len(F.gateway_at) - 1)])
            if placed is None:
                return False
            self.n_gate += 1
            self.gates.append([placed + F.gateway, []])
            heapq.heappush(self.events, (placed + F.gateway, -1, CHECK))
            return True
        # 질럿: 완성된 게이트가 하나는 있어야 하고, 생산을 가장 먼저 시작할 게이트가 아직 짓는 중이면 기다린다
        best, best_key = None, None
        for i, (ready, queue) in enumerate(self.gates):
            if ready <= t:
                wait = [c for c in queue if c > t]
                # 앞 질럿이 막 나온 프레임에는 다음 것이 아직 시작 전이라 남은 시간이 0 으로 읽힌다. 실행기는 이때 줄이 있는
                # 게이트도 바로 쓸 수 있다고 본다 (OpenBW 기록에서 확인). 좋은 규칙은 아니지만 실행기를 그대로 따른다.
                # 명령 직후 F.latency 프레임도 시작 전이지만 이때는 생산 시간 전체가 남은 것으로 읽힌다
                now = wait[0] - t if wait and wait[0] - F.zealot <= t + F.latency else 0
                key = (now + max(len(wait) - 1, 0) * UNITS["zealot"]["time"], 0, i)
            elif ready - F.gateway <= t:                  # 놓인 뒤부터 유닛으로 보인다. 연출 시간은 남은 시간에 들지 않는다
                key = (max(0, ready - F.warp - t), 1, i)
            else:
                continue
            if best is None or key < best_key:
                best, best_key = self.gates[i], key
        if best is None or best_key[1] == 1 or not any(r <= t for r, _ in self.gates):
            return False
        queue = best[1]
        if sum(1 for c in queue if c > t) >= QUEUE:
            return False
        done = max(t + F.latency, queue[-1] + 1 if queue else 0) + F.zealot
        queue.append(done)
        self.making.append(done)
        heapq.heappush(self.events, (done, -1, CHECK))
        heapq.heappush(self.events, (done + 1, -1, CHECK))
        self.n_zealot += 1
        if self.n_zealot >= self.target:
            self.end = _ceil(sorted(self.making)[self.target - 1])
        return True

    # ---- 탐색용 하한 (sc1_sim.SC1Sim.lower_bound 와 같은 뜻)
    def minerals_at(self, t):
        if t <= self.t:
            return self.minerals
        o = self.copy()
        o._advance(t)
        return o.minerals

    def lower_bound(self, strict=False, extra_gates=0):
        """strict=True 는 게이트 처리량만 본 참 하한. 아니면 지금 수입으로 본 미네랄 항을 더한 추정치(빔 순위용)."""
        left = self.target - self.n_zealot
        if left <= 0:
            return self.end
        t, F = max(self.t, 0), self.F
        busy = [max(r, q[-1] + 1 if q else 0, t + F.latency) for r, q in self.gates]
        busy += [t + F.gateway] * (max(extra_gates, 0) if (busy or extra_gates > 0) else 1)
        heapq.heapify(busy)
        last = t
        for _ in range(left):
            last = heapq.heappop(busy) + F.zealot
            heapq.heappush(busy, last + 1)
        if strict:
            return last
        need = left * COST[3] - self.minerals
        rate = min(F.rate * len(self.patch), F.cap_rate)
        return max(last, t + max(need, 0) / rate + F.zealot)


def _ceil(x):
    n = int(x)
    return n if n == x else n + 1


def simulate(seq, profile, target):
    """(명령 실행 프레임, 종료 프레임 또는 None). sc1_sim.simulate 와 같은 꼴."""
    sim = EngineSim(profile, target)
    for a in seq:
        if sim.step(a) is None or sim.end is not None:
            break
    return sim.times, sim.end


class EngineBackend(BuildEnv):
    """make_env("sc1-python"). 관측 꼴과 마지막 질럿의 응답 시점은 실행기(sc1-openbw)와 같다."""

    def __init__(self, map=None, start_player=None, no_change_frames=None, logic=True):
        player = DEFAULT_START_PLAYER if start_player is None else int(start_player)
        if player != DEFAULT_START_PLAYER:
            raise NoProfile(f"시작 자리 {player} 의 자료가 없다. {DEFAULT_START_PLAYER} 번 자리만 측정했다")
        self.profile = load_profile(map)
        if no_change_frames is not None:
            self.profile = copy.copy(self.profile)
            self.profile.no_change = int(no_change_frames)
        if not logic:
            self.profile = copy.copy(self.profile)
            self.profile.logic = False
        self.sim = None
        self.info = {"game": "bw", "backend": "sc1-python", "map": self.profile.map, "start_player": player}

    def reset(self, target, **kw):
        """seed 등은 받되 쓰지 않는다. 이 시뮬레이터에는 난수가 없다."""
        self.sim = EngineSim(self.profile, target)
        return self._obs(0)

    def _obs(self, t, accepted=True):
        s = self.sim
        s._advance(t)
        made = sum(1 for c in s.making if c <= t)
        ready = sum(1 for r, _ in s.gates if r <= t)
        placed = sum(1 for r, _ in s.gates if r - s.F.gateway <= t)
        # 게임의 화면 값에 맞춘다: 건물 비용은 놓일 때 빠지고, 인구는 생산을 시작한 유닛만 센다 (큐의 첫 유닛은 명령 즉시)
        held = sum(COST[2] for r, _ in s.gates if r - s.F.gateway > t) + sum(COST[1] for c in s.pylons if c - s.F.pylon > t)
        waiting = max(sum(1 for c in s.nexus if c > t) - 1, 0) * UNITS["probe"]["supply_required"]
        waiting += sum(max(sum(1 for c in q if c > t) - 1, 0) for _, q in s.gates) * UNITS["zealot"]["supply_required"]
        state = [int(s.minerals + held), 0, int(s.used - waiting), int(s.cap_at(t)), len(s.patch), 1, 0, placed, made, t]
        extra = {"map": self.profile.map, "start_player": self.info["start_player"], "gateways_ready": ready,
                 "pylons_ready": sum(1 for c in s.pylons if c <= t), "zealots_in_production": len(s.making) - made,
                 "available": s.available() if accepted else [], "ready": s.ready() if accepted else []}
        if s.never:
            extra["logic"], extra["logic_frame"] = s.never
        return Obs(t, t, state, accepted, s.end is not None or s.stopped is not None, s.end, None if accepted else s.error, extra)

    def step(self, action, frames=200):
        """0~3 은 명령, 8 은 frames 만큼 기다림, 9 는 그만하기. 의미는 bridge/protocol.md 와 같다."""
        s = self.sim
        if s is None:
            raise RuntimeError("reset 먼저")
        if action == 8:
            return self._obs(s.wait(int(frames)))
        t = s._refuse(FINISHED if s.end is not None or s.stopped is not None else "ended by agent") if action == 9 else s.step(action)
        if t is None:
            return self._obs(max(s.t, s.stopped or 0, s.end or 0), accepted=False)
        return self._obs(t if s.end is None else s.end)
