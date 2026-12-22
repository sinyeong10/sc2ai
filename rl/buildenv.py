"""강화학습 환경: 게임 시작부터 질럿 z 기와 드라군 d 기가 모두 완성될 때까지 가장 빨리 가는 명령열을 찾는 문제.

한 걸음 = 명령 하나. 기다림은 명령이 아니다(실행기와 시뮬레이터가 조건이 되는 첫 프레임까지 기다린다).
보상 = -(이번 걸음에서 흐른 프레임) / 1000, 할인 없음. 한 판의 보상 합은 -완성 프레임 / 1000 이다. 실패한 판은 더 뺀다.
계산은 경량 시뮬레이터(sc1-python)로 하고, 찾은 명령열은 OpenBW 로 확인한다(verify.py).
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
HERE_RUNS = ROOT / "rl" / "runs"
sys.path.insert(0, str(ROOT / "bridge"))
import sc1_engine_sim as es  # noqa: E402

ACTIONS = (0, 1, 2, 3, 5, 6, 7)          # 일꾼 파일런 게이트 질럿 가스 코어 드라군 (행동 번호는 실행기와 같다)
NAMES = {0: "일꾼", 1: "파일런", 2: "게이트", 3: "질럿", 5: "가스", 6: "코어", 7: "드라군"}
INDEX = {a: i for i, a in enumerate(ACTIONS)}
N_ACTIONS = len(ACTIONS)
SCALE = 1000.0
FAIL_FRAMES = 12000                      # 실패하거나 너무 긴 판은 이 프레임에 끝난 것으로 친다
MAX_WORKERS, MAX_GATES, MAX_PYLONS, MAX_STEPS = 20, 5, 4, 45


def parse_goal(text):
    """"z3" → (3, 0), "d1" → (0, 1), "z2d2" → (2, 2)."""
    import re
    m = re.fullmatch(r"(?:z(\d+))?(?:d(\d+))?", text)
    if not m or not any(m.groups()):
        raise ValueError(f"목표는 z3, d1, z2d2 처럼 적는다: {text}")
    return int(m.group(1) or 0), int(m.group(2) or 0)


def goal_name(z, d):
    return (f"z{z}" if z else "") + (f"d{d}" if d else "")


def goal_text(z, d):
    return " + ".join(x for x in (f"질럿 {z}기" if z else "", f"드라군 {d}기" if d else "") if x)


class BuildOrderEnv:
    """상태 = 시뮬레이터 전체. 관측은 그중 게임 화면에서도 알 수 있는 값이다(실행기의 관측으로 똑같이 만들 수 있다)."""
    OBS = 34

    def __init__(self, zealots, dragoons, map=None):
        self.z, self.d = zealots, dragoons
        self.F = es.load_profile(map)
        self.max_gates = min(MAX_GATES, zealots + dragoons)
        self.reset()

    def reset(self):
        self.sim = es.EngineSim(self.F, self.z, self.d)
        self.seq = []
        self.t = 0
        self.done, self.end = False, None
        self._mask = None
        return self

    def copy(self):
        o = object.__new__(BuildOrderEnv)
        o.z, o.d, o.F, o.max_gates = self.z, self.d, self.F, self.max_gates
        o.sim, o.seq, o.t, o.done, o.end = self.sim.copy(), self.seq[:], self.t, self.done, self.end
        o._mask = self._mask
        return o

    def mask(self):
        """지금 고를 수 있는 명령(실행기의 available 과 같은 규칙)에서 목표에 쓸모없는 것을 뺀다. 모든 방법론에 똑같이 적용한다."""
        if self._mask is not None:
            return self._mask
        s, out = self.sim, np.zeros(N_ACTIONS, bool)
        ok = set(s.available())
        for i, a in enumerate(ACTIONS):
            out[i] = a in ok
        out[INDEX[0]] &= len(s.patch) + len([c for c in s.nexus if c > s.t]) < MAX_WORKERS
        out[INDEX[1]] &= s.n_pylon < MAX_PYLONS
        # 파일런 하나에 건물 4개까지 들어간다(실측). 자리가 없는 게이트·코어는 기다려도 되지 않는다
        room = s.n_gate + len(s.cores) < self.F.gateway_room[min(max(s.n_pylon, 1), len(self.F.gateway_room)) - 1]
        out[INDEX[2]] &= s.n_gate < self.max_gates and room
        out[INDEX[3]] &= s.n_zealot < self.z
        out[INDEX[5]] &= self.d > 0
        out[INDEX[6]] &= self.d > 0 and not s.cores and room
        out[INDEX[7]] &= s.n_dragoon < self.d
        self._mask = out
        return out

    def step(self, i):
        """행동 색인 i 를 실행하고 (보상, 끝남) 을 돌려준다."""
        s = self.sim
        t = s.step(ACTIONS[i])
        self._mask = None
        self.seq.append(ACTIONS[i])
        if s.end is not None:
            now, self.done, self.end = s.end, True, s.end
        elif t is None or len(self.seq) >= MAX_STEPS or t >= FAIL_FRAMES or not self.mask().any():
            now, self.done = max(FAIL_FRAMES, self.t), True
        else:
            now = t
        reward = -(now - self.t) / SCALE
        self.t = now
        return reward, self.done

    def obs(self):
        s, F, t = self.sim, self.F, max(self.sim.t, 0)
        x = np.zeros(self.OBS, np.float32)
        workers = len(s.patch)
        nexus = [c - t for c in s.nexus if c > t]
        pylons = sorted(max(c - t, 0) for c in s.pylons)
        gates = sorted(max(max(r - t, 0), (q[-1] - t) if q else 0) for r, q in s.gates)
        left_z, left_d = self.z - s.n_zealot, self.d - s.n_dragoon
        total = s.cap_at(1e9)
        x[0] = s.minerals / 200
        x[1] = s.vespene / 100
        x[2] = workers / 12
        x[3] = sum(p >= 0 for p in s.patch) / 12
        x[4] = len(nexus) / 5
        x[5] = (nexus[0] / 300) if nexus else 0
        x[6] = (total - s.used) / 10
        x[7] = (s.cap_at(t) - s.used) / 10
        x[8] = s.n_pylon / 4
        x[9] = float(not s.n_pylon)
        x[10] = (pylons[0] / 500) if pylons else 1.5
        x[11] = (pylons[-1] / 500) if pylons else 1.5
        x[12] = s.n_gate / 4
        x[13] = float(not s.n_gate)
        for k in range(4):                                   # 게이트마다 다음 유닛을 시작할 수 있을 때까지
            x[14 + k] = gates[k] / 1000 if k < len(gates) else 2.0
        x[18] = float(s.refinery is not None)
        x[19] = max(s.refinery - t, 0) / 700 if s.refinery is not None else 1.5
        x[20] = float(bool(s.cores))
        x[21] = max(s.cores[0] - t, 0) / 1000 if s.cores else 1.5
        x[22], x[23] = left_z / 5, left_d / 3
        x[24], x[25] = float(left_z == 1), float(left_d == 1)
        x[26] = (left_z * 100 + left_d * 125 - s.minerals) / 500
        x[27] = (left_d * 50 - s.vespene) / 100
        x[28] = (2 * (left_z + left_d) - (total - s.used)) / 10
        x[29] = t / 5000
        x[30] = float(workers >= 8)
        x[31] = float(self.z > 0)
        x[32] = float(self.d > 0)
        x[33] = 1.0
        return x

    def key(self):
        """표 형식 방법의 상태. 게임은 결정론이라 명령열이 곧 상태지만, 그러면 겹치는 상태가 없어 배우지 못한다. 개수와 거친 시각으로 묶는다."""
        s, t = self.sim, max(self.sim.t, 0)
        gates_ready = sum(r <= t for r, _ in s.gates)
        return (len(s.patch) + sum(c > t for c in s.nexus), s.n_pylon, s.n_gate, gates_ready, s.n_zealot, s.n_dragoon, s.refinery is not None,
                bool(s.cores), min(int(s.minerals) // 50, 6), t // 300)


def play(goal, seq, map=None):
    """명령열(행동 번호)을 시뮬레이터에서 돌려 (종료 프레임 또는 None, 명령마다의 프레임)."""
    times, end = es.simulate(seq, es.load_profile(map), *goal)
    return end, times


def tidy(goal, seq):
    """완성 시각을 늦추지 않으면서 뺄 수 있는 명령(남는 일꾼 등)을 뒤에서부터 뺀다. 사람이 읽을 결과용."""
    best, _ = play(goal, seq)
    seq = list(seq)
    for i in range(len(seq) - 1, -1, -1):
        short = seq[:i] + seq[i + 1:]
        end, times = play(goal, short)
        if end is not None and end <= best and len(times) == len(short):
            seq, best = short, end
    return seq, best


def text(seq):
    import itertools
    return " ".join(NAMES[a] + (f"×{n}" if n > 1 else "") for a, n in ((k, len(list(g))) for k, g in itertools.groupby(seq)))
