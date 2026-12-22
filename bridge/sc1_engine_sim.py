"""스타1 경량 시뮬레이터 (sc1-python). OpenBW 엔진과 빌드 실행기의 규칙을 빌드 최적화에 필요한 만큼만 옮겼다.

일꾼을 한 기씩 사건 단위로 계산한다. 실행기의 기본 규칙(rules="all")을 따른다. 근거:
- 채취: third_party/openbw/bwgame.h 의 order_MoveToMinerals / MiningMinerals / ReturnMinerals.
  한 덩이는 한 번에 한 기. 일꾼은 배정된 덩이만 캔다. 도착했는데 차 있으면 실행기가 옆 덩이로 가려는 일꾼을 되돌리며 14프레임마다 다시 본다.
- 가스: 간헐천에도 한 번에 한 기(37프레임). 완성되면 정해진 일꾼 3기가 옮겨 가고, 든 미네랄은 먼저 반납한다.
- 건물 자리: 지은 순서로 정해진다(기록에서 읽은 표).
- 비용·생산 시간·인구: data/sc1_units.json (서브모듈의 UnitType.cpp 에서 추출).
- 이동 시간과 연출 시간: data/sc1_maps/<맵>.json (OpenBW 기록에서 측정, tools/calibrate_sc1.py).
- 명령 처리: bridge/cpp/src/BuildExecutor.cpp. 조건이 되는 첫 프레임에 한 프레임 한 명령, 건설 비용은 명령 때 예약,
  건설 일꾼은 미네랄을 들지 않은 것 중 지을 자리에 가장 가까운 것, 질럿과 드라군은 생산을 가장 먼저 시작할 게이트(짓는 중 포함).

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
ACTIONS = {0: "probe", 1: "pylon", 2: "gateway", 3: "zealot", 5: "assimilator", 6: "core", 7: "dragoon"}
COST = {a: UNITS[n]["minerals"] for a, n in ACTIONS.items()}
GAS = {a: UNITS[n]["gas"] for a, n in ACTIONS.items()}
SUPPLY = {a: UNITS[n]["supply_required"] for a, n in ACTIONS.items()}
START_MINERALS, START_WORKERS, TRIP, QUEUE = 50, 4, 8, 5
NO_CHANGE = int(max(UNITS[n]["time"] for n in ACTIONS.values()) * NO_CHANGE_FACTOR)   # 게이트 900 → 1350
FINISHED = "episode already finished"
GO, MINE, BACK, BUILD, GAS_TRIP, GAS_BACK = range(6)   # 일꾼 상태. MINE 은 차례를 기다리는 동안을 포함한다. GAS_BACK 은 가스를 든 것
# 사건. CHECK: 건물이나 유닛의 완성. 기다리던 명령의 조건을 다시 본다
ARRIVE, DELIVER, POLL, GAS_AT, GAS_HOME, SPAWN, PLACED, CHECK, REFINERY = range(9)
INF = float("inf")


class NoProfile(FileNotFoundError):
    """맵의 이동 시간 자료가 없다. 다른 맵의 자료로 대신하지 않는다."""


class Profile:
    """맵 자료 + 미리 계산한 값. 시뮬레이터 여럿이 함께 읽기만 한다."""

    def __init__(self, data):
        self.map = data["map"]
        self.ways = data["ways"]                    # 덩이마다, 길마다 [서는 x, y, 채취, 반납, 되돌아오기, 다음 길, 반납하는 x, y]
        self.start, self.spawn, self.spawn_at = data["start"], data["spawn"], tuple(data["spawn_at"])
        self.bounce, self.back_way = data["bounce"], data["back_way"]
        self.place, self.back, self.gas = data["place"], data["back"], data["gas"]
        self.place_more = {tuple(map(int, k.split(","))): v for k, v in data["place_more"].items()}
        self.early, self.poll, self.latency = data["early"], data["poll"], data["latency"]
        self.sites = {k: tuple(v) for k, v in data["sites"].items()}
        self._near = {}                                 # 기록에 없는 순서 → 대신 쓰는 자리. 측정값과 섞지 않는다
        self.gateway_room = data["gateway_room"]        # 완성된 파일런이 1, 2, ... 개일 때 들어간 게이트(코어 포함)의 최대 수
        self.no_change = NO_CHANGE
        self.logic = True                               # False 면 검증 모드: 논리 규칙은 적기만 하고 끝내지 않는다
        n = len(self.ways)
        self.n = n
        warp = data["building_extra"]
        self.probe = UNITS["probe"]["time"] + data["unit_extra"]
        self.make = {a: UNITS[ACTIONS[a]]["time"] + data["unit_extra"] for a in (3, 7)}
        self.zealot = self.make[3]
        self.build = {a: UNITS[ACTIONS[a]]["time"] + warp[ACTIONS[a]] for a in (1, 2, 5, 6)}
        self.pylon, self.gateway = self.build[1], self.build[2]
        self.warp = warp["gateway"]
        self.distance = data["distance"]                                        # 넥서스와 덩이의 거리
        self.first_pick = sorted(range(n), key=lambda p: (self.distance[p], data["patches"][p]))   # 붙은 일꾼 수가 같을 때의 배정 순서
        self.mine = [s[0][2] for s in self.ways]
        self.trip = [sum(s[0][2:5]) for s in self.ways]
        self.rate = TRIP * n / sum(self.trip)                                   # 일꾼 한 기의 평균 수입 (겹침 없을 때)
        self.cap_rate = sum(TRIP / m for m in self.mine)                        # 덩이가 쉬지 않을 때의 한계 수입

    def site(self, order):
        """지은 순서(예: "1226")의 마지막 건물이 놓이는 자리. 기록에 없는 순서면 같은 건물이 비슷한 차례에 지어진
        기록의 자리를 쓴다. 답은 측정값만 보고 정하므로 앞서 무엇을 물었는지와 상관없이 늘 같다."""
        spot = self.sites.get(order) or self._near.get(order)
        if spot is None:
            kind, count = order[-1], order.count(order[-1])
            same = [k for k in self.sites if k[-1] == kind]
            best = min(same, key=lambda k: (abs(k.count(kind) - count), abs(len(k) - len(order)), k))
            spot = self._near[order] = self.sites[best]
        return spot


def _dist(a, b):
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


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
    """목표: 질럿 target 기와 드라군 dragoons 기가 모두 완성되는 것."""
    __slots__ = ("F", "target", "dragoons", "t", "end", "times", "error", "minerals", "vespene", "events", "free_at", "busy_from", "patch", "way",
                 "phase", "since", "until", "origin", "aim", "mined", "first", "used", "nexus", "pylons", "gates", "cores", "refinery", "gas_free",
                 "to_gas", "order", "making", "n_pylon", "n_gate", "n_zealot", "n_dragoon", "changed", "stopped", "never")

    def __init__(self, profile: Profile, target: int, dragoons: int = 0):
        F = self.F = profile
        self.target, self.dragoons = target, dragoons
        self.t, self.end, self.times, self.error = -1, None, [], None
        self.minerals, self.vespene = START_MINERALS, 0   # 예약한 비용을 뺀 값
        self.free_at = [0.0] * F.n                        # 덩이가 비는 시각과 지금 캐는 일꾼이 시작한 시각
        self.busy_from = [0.0] * F.n
        # 일꾼별: 덩이(가스 일꾼은 -1), 상태, 지금 구간의 시작·끝 시각과 출발점·도착점, 이번 채취가 끝나는 시각
        n = len(F.start)
        self.patch = [s[0] for s in F.start]              # 실행기는 시작 일꾼을 왼쪽부터 센다
        self.way = [s[3] for s in F.start]              # 덩이를 오가는 길
        self.phase, self.since = [GO] * n, [2.0] * n
        self.until = [float(s[1]) for s in F.start]
        self.origin = [(s[2], F.spawn_at[1]) for s in F.start]
        self.aim = [F.ways[p][k][:2] for p, k in zip(self.patch, self.way)]
        self.mined = [0.0] * n
        self.first = [s[4] for s in F.start]              # 첫 미네랄을 반납하는 프레임. 첫 길만 달라서 따로 쟀다
        self.events = [(a, i, ARRIVE) for i, a in enumerate(self.until)]
        heapq.heapify(self.events)
        self.used = START_WORKERS                         # 인구 (큐에 있는 유닛 포함)
        self.nexus = []                                   # 큐에 있는 일꾼의 완성 시각
        self.pylons, self.cores = [], []                  # 완성 시각 (놓인 뒤에 안다)
        self.refinery, self.gas_free = None, 0.0          # 가스 건물의 완성 시각, 간헐천이 비는 시각
        self.to_gas = set()                               # 든 미네랄을 반납한 뒤 가스로 갈 일꾼
        self.gates = []                                   # [완성 시각, 유닛 완성 시각들]
        self.order = ""                                   # 지은 순서 (자리 표의 열쇠)
        self.making = []                                  # (완성 시각, 행동 3 또는 7)
        self.n_pylon = self.n_gate = self.n_zealot = self.n_dragoon = 0    # 명령한 수
        self.changed = 0.0                                # 유닛·건물이 마지막으로 바뀐 시각
        self.stopped = None                               # 명령이 동작하지 않아 끝난 프레임
        self.never = None                                 # 검증 모드: 논리 규칙이 불가능하다고 본 (이유, 프레임)

    def copy(self):
        o = EngineSim.__new__(EngineSim)
        for k in ("F", "target", "dragoons", "t", "end", "error", "minerals", "vespene", "used", "refinery", "gas_free", "order", "changed",
                  "stopped", "never", "n_pylon", "n_gate", "n_zealot", "n_dragoon"):
            setattr(o, k, getattr(self, k))
        for k in ("times", "events", "free_at", "busy_from", "patch", "way", "phase", "since", "until", "origin", "aim", "mined", "first", "nexus", "pylons",
                  "cores", "making"):
            setattr(o, k, getattr(self, k)[:])
        o.to_gas = set(self.to_gas)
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
                p, look = self.patch[w], now - F.early
                self.phase[w], self.since[w], self.mined[w] = MINE, now, INF
                if self.busy_from[p] <= look < self.free_at[p]:
                    self.way[w] = F.bounce[p]
                    heapq.heappush(ev, (look + F.poll * _ceil((self.free_at[p] - look) / F.poll), w, POLL))
                else:
                    self._mine(w, p, max(now, self.free_at[p]))
            elif kind == POLL:
                p = self.patch[w]
                if self.free_at[p] > now:
                    heapq.heappush(ev, (now + F.poll * _ceil((self.free_at[p] - now) / F.poll), w, POLL))
                else:
                    self._mine(w, p, now)
            elif kind == DELIVER:
                self.minerals += TRIP
                p = self.patch[w]
                _, _, _, _, go, following, *drop = F.ways[p][self.way[w]]
                if self.refinery is not None and self.refinery <= now:
                    following = -1                        # 가스를 캐는 동안의 평균 길 (Ways.table)
                if w in self.to_gas:
                    self.to_gas.discard(w)
                    self._leave_for_gas(w, now, drop)
                else:
                    self._go(w, p, now, go, drop, following)
            elif kind == GAS_AT:
                out = max(now, self.gas_free) + F.gas["enter"] + F.gas["inside"]
                self.gas_free = out
                self.phase[w] = GAS_BACK
                heapq.heappush(ev, (out + F.gas["return"], w, GAS_HOME))
            elif kind == GAS_HOME:
                self.vespene += TRIP
                self.phase[w] = GAS_TRIP
                heapq.heappush(ev, (now + F.gas["go"], w, GAS_AT))
            elif kind == SPAWN:
                load = [0] * F.n
                for p in self.patch:
                    if p >= 0:
                        load[p] += 1
                p = min(F.first_pick, key=load.__getitem__)
                self.patch.append(p)
                self.mined.append(0.0)
                self.phase.append(GO)
                self.since.append(now)
                took, k = F.spawn[p]
                self.until.append(now + took)
                self.origin.append(F.spawn_at)
                self.way.append(k)
                self.aim.append(F.ways[p][k][:2])
                heapq.heappush(ev, (now + took, len(self.patch) - 1, ARRIVE))
            elif kind == PLACED:                          # w 는 일꾼 번호, origin 에 건물 자리가 있다
                spot = self.origin[w]
                p = self.patch[w]
                k, took = 0, None
                if F.back_way[p]:
                    x, y, k, took = min(F.back_way[p], key=lambda b: _dist(spot, b))
                if took is None or _dist(spot, (x, y)) > 48:
                    took = F.back[0] + F.back[1] * _dist(spot, F.ways[p][k])
                self._go(w, p, now, took, spot, k)
            elif kind == REFINERY:
                self._staff_gas(now)

    def _mine(self, w, p, start):
        _, _, mine, ret, *_ = self.F.ways[p][self.way[w]]
        self.busy_from[p], self.free_at[p] = start, start + mine
        self.mined[w] = self.free_at[p]
        self.until[w] = self.mined[w] + ret
        if w < len(self.first) and self.first[w] is not None:
            if start == self.since[w]:
                self.until[w] = self.first[w]
                self.mined[w] = self.free_at[p] = self.first[w] - ret
            self.first[w] = None
        heapq.heappush(self.events, (self.until[w], w, DELIVER))

    def _go(self, w, p, now, dur, origin, way):
        self.patch[w], self.phase[w], self.origin[w], self.way[w], self.aim[w] = p, GO, origin, way, self.F.ways[p][way][:2]
        self.since[w], self.until[w] = now, now + dur
        heapq.heappush(self.events, (now + dur, w, ARRIVE))

    def _leave_for_gas(self, w, now, origin):
        g = self.F.gas
        self.patch[w], self.phase[w] = -1, GAS_TRIP
        heapq.heappush(self.events, (now + g["first"][0] + g["first"][1] * _dist(origin, g["at"]), w, GAS_AT))

    def _staff_gas(self, now):
        """가스 건물이 완성됐다. 여러 기가 붙은 덩이, 먼 덩이의 일꾼부터 3기를 보낸다 (실행기의 gas 규칙)."""
        F, load = self.F, {}
        free = [w for w, ph in enumerate(self.phase) if ph != BUILD]
        for w in free:
            load[self.patch[w]] = load.get(self.patch[w], 0) + 1
        for _ in range(min(3, len(free))):
            w = min(free, key=lambda w: (-load[self.patch[w]], -F.distance[self.patch[w]], w))
            p = self.patch[w]
            free.remove(w)
            load[p] -= 1
            if self.phase[w] == MINE and self.mined[w] <= now:
                self.to_gas.add(w)
                continue
            xy = self._position(w, now)
            self._drop_work(w, now)
            self._leave_for_gas(w, now + F.gas["leave"], xy)

    def _drop_work(self, w, t):
        """하던 채취를 그만둔다. 캐던 덩이는 빈다."""
        p = self.patch[w]
        if self.phase[w] == MINE and self.free_at[p] == self.mined[w]:
            self.free_at[p] = float(t)
        self.events[:] = [e for e in self.events if e[1] != w]   # _advance 가 같은 목록을 읽는 중일 수 있다
        heapq.heapify(self.events)

    def _position(self, w, t):
        a, b = self.origin[w], self.aim[w]
        if self.phase[w] == MINE:
            return b
        k = min(1.0, max(0.0, (t - self.since[w]) / max(self.until[w] - self.since[w], 1e-9)))
        return a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k

    def _send_builder(self, t, spot, line, left_at=None):
        """건설 일꾼을 보낸다. 놓이는 시각을 돌려준다. 모두 자원을 들고 있거나 바쁘면 None."""
        best, best_d = None, INF
        for w, phase in enumerate(self.phase):
            if phase >= BUILD or phase == MINE and self.mined[w] <= t or w in self.to_gas:
                continue
            d = _dist(self._position(w, t), spot)
            if d < best_d:
                best, best_d = w, d
        if best is None:
            return None
        self._drop_work(best, t)
        placed = t + max(3.0, line[0] + line[1] * best_d)
        self.phase[best], self.origin[best], self.since[best], self.until[best] = BUILD, left_at or spot, t, placed
        heapq.heappush(self.events, (placed, best, PLACED))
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
        if a in (3, 6, 7) and not self.n_gate:
            return "requires Protoss_Gateway"
        if a == 7 and not self.cores:
            return "requires Protoss_Cybernetics_Core"
        if a == 2 and not self.n_pylon:
            return "no pylon"
        if a == 7 and self.refinery is None:
            return "needs gas (no assimilator)"
        if a == 5 and self.refinery is not None:
            return "no free geyser"
        return None                                       # 파일런 둘레에 자리가 없는 경우는 논외로 둔다. 변화 없는 시간으로 끝난다

    def available(self):
        """지금 고를 수 있는 명령: 시키면 실행된다. 짓는 중인 건물도 있는 것으로 보고, 완성과 미네랄은 기다린다."""
        if self.end is not None or self.stopped is not None:
            return []
        return [a for a in ACTIONS if self.impossible(a, max(self.t, 0)) is None]

    def ready(self):
        """available 중 기다림 없이 바로 다음 프레임에 실행되는 명령."""
        out, t = [], self.t + 1
        for a in self.available():
            supply = UNITS[ACTIONS[a]]["supply_required"]
            if self.minerals + TRIP * len(self.patch) < COST[a] or supply and self.used + supply > self.cap_at(t):
                continue
            if self.vespene + TRIP * 3 < GAS[a]:
                continue
            s = self.copy()
            s._advance(t)
            if s.minerals >= COST[a] and s.vespene >= GAS[a] and s._issue(a, t):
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
        u, cost, gas = UNITS[name], COST[a], GAS[a]
        self.never = None
        asked = t = self.t + 1
        while True:                                       # 조건은 사건이 있을 때만 바뀐다. 일꾼이 있는 한 사건은 늘 남아 있다
            limit = max(self.changed, asked) + F.no_change
            if t >= limit:
                full = a in (2, 6) and self.pylons and self.n_gate + len(self.cores) >= F.gateway_room[min(len(self.pylons), len(F.gateway_room)) - 1]
                return self._refuse(f"no change for {F.no_change} frames" + (" (waiting: no build tile)" if full else ""), _ceil(limit))
            self._advance(t)
            why = self.impossible(a, t)
            if why and F.logic:
                return self._refuse(why, None if t == asked else t)
            if why and self.never is None:
                self.never = (why, t)
            late = False
            if self.minerals >= cost and self.vespene >= gas and (not u["supply_required"] or self.used + u["supply_required"] <= self.cap_at(t)):
                if self._issue(a, t):
                    break
            while (self.minerals < cost or self.vespene < gas) and t < limit:                   # 돈이 모일 때까지는 다른 조건을 볼 필요가 없다
                t = max(t + 1, _ceil(self.events[0][0]))
                self._advance(t)
                late = True
            if not late:
                t = max(t + 1, _ceil(self.events[0][0]))
        self.minerals -= cost
        self.vespene -= gas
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
        if a in (1, 2, 6):
            order = self.order + str(a)
            if a != 1:
                ready = sum(1 for c in self.pylons if c <= t)
                if not ready or a == 6 and not any(r <= t for r, _ in self.gates):
                    return False
                if self.n_gate + len(self.cores) >= F.gateway_room[min(ready, len(F.gateway_room)) - 1]:
                    return False
            spot = F.site(order)
            placed = self._send_builder(t, spot, (F.place[0] + F.place_more.get(spot, 0.0), F.place[1]))
            if placed is None:
                return False
            self.order, done = order, placed + F.build[a]
            if a == 1:
                self.n_pylon += 1
                self.pylons.append(done)
            elif a == 2:
                self.n_gate += 1
                self.gates.append([done, []])
            else:
                self.cores.append(done)
            heapq.heappush(self.events, (done, -1, CHECK))
            return True
        if a == 5:
            placed = self._send_builder(t, F.gas["at"], F.gas["place"], F.gas["left_at"])
            if placed is None:
                return False
            self.refinery = placed + F.build[5]
            heapq.heappush(self.events, (self.refinery, -1, REFINERY))
            return True
        # 유닛: 완성된 게이트가 하나는 있어야 하고, 생산을 가장 먼저 시작할 게이트가 아직 짓는 중이면 기다린다
        if a == 7 and not any(c <= t for c in self.cores):
            return False
        best, best_key = None, None
        for i, (ready, queue) in enumerate(self.gates):
            if ready <= t:
                key = (max(queue[-1] - t, 0) if queue else 0, 0, i)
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
        done = max(t + F.latency, queue[-1] + 1 if queue else 0) + F.make[a]
        queue.append(done)
        self.making.append((done, a))
        heapq.heappush(self.events, (done, -1, CHECK))
        heapq.heappush(self.events, (done + 1, -1, CHECK))
        if a == 3:
            self.n_zealot += 1
        else:
            self.n_dragoon += 1
        if self.n_zealot >= self.target and self.n_dragoon >= self.dragoons and self.target + self.dragoons > 0:
            last = [sorted(d for d, k in self.making if k == kind)[need - 1] for kind, need in ((3, self.target), (7, self.dragoons)) if need]
            self.end = _ceil(max(last))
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


def simulate(seq, profile, target, dragoons=0):
    """(명령 실행 프레임, 종료 프레임 또는 None). sc1_sim.simulate 와 같은 꼴."""
    sim = EngineSim(profile, target, dragoons)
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
        """dragoons 는 목표 드라군 수. seed 등은 받되 쓰지 않는다. 이 시뮬레이터에는 난수가 없다."""
        self.sim = EngineSim(self.profile, target, int(kw.get("dragoons", 0)))
        return self._obs(0)

    def _obs(self, t, accepted=True):
        s = self.sim
        s._advance(t)
        made = {k: sum(1 for c, kind in s.making if kind == k and c <= t) for k in (3, 7)}
        ready = sum(1 for r, _ in s.gates if r <= t)
        placed = sum(1 for r, _ in s.gates if r - s.F.gateway <= t)
        # 게임의 화면 값에 맞춘다: 건물 비용은 놓일 때 빠지고, 인구는 생산을 시작한 유닛만 센다 (큐의 첫 유닛은 명령 즉시)
        held = sum(COST[a] for a, done in ((2, [r for r, _ in s.gates]), (1, s.pylons), (6, s.cores), (5, [s.refinery] if s.refinery else []))
                   for c in done if c - s.F.build[a] > t)
        waiting = max(sum(1 for c in s.nexus if c > t) - 1, 0) * UNITS["probe"]["supply_required"]
        waiting += sum(max(sum(1 for c in q if c > t) - 1, 0) for _, q in s.gates) * UNITS["zealot"]["supply_required"]
        state = [int(s.minerals + held), int(s.vespene), int(s.used - waiting), int(s.cap_at(t)), len(s.patch), 1, sum(1 for c in s.cores if c <= t), placed,
                 made[3], t]
        extra = {"map": self.profile.map, "start_player": self.info["start_player"], "gateways_ready": ready,
                 "pylons_ready": sum(1 for c in s.pylons if c <= t), "zealots_in_production": len(s.making) - made[3] - made[7],
                 "zealots_completed": made[3], "dragoons_completed": made[7], "gas": int(s.vespene),
                 "available": s.available() if accepted else [], "ready": s.ready() if accepted else []}
        if s.never:
            extra["logic"], extra["logic_frame"] = s.never
        return Obs(t, t, state, accepted, s.end is not None or s.stopped is not None, s.end, None if accepted else s.error, extra)

    def step(self, action, frames=200):
        """0~3, 5~7 은 명령, 8 은 frames 만큼 기다림, 9 는 그만하기. 의미는 bridge/protocol.md 와 같다."""
        s = self.sim
        if s is None:
            raise RuntimeError("reset 먼저")
        if action == 8:
            return self._obs(s.wait(int(frames)))
        t = s._refuse(FINISHED if s.end is not None or s.stopped is not None else "ended by agent") if action == 9 else s.step(action)
        if t is None:
            return self._obs(max(s.t, s.stopped or 0, s.end or 0), accepted=False)
        return self._obs(t if s.end is None else s.end)
