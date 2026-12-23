"""미네랄 덩이 하나하나의 남은 양으로 계산하는 수입. 멀티와 고갈을 다룬다. 난수가 없고 표준 라이브러리만 쓴다.

덩이 하나에 일꾼 k 기가 붙으면 프레임당 min(k x 한 기의 몫, 덩이의 한계) 를 번다. 한 기의 몫은 덩이마다 다르다(넥서스에서 멀수록 적다).
덩이는 하나씩 마른다. 마른 덩이의 일꾼은 같은 기지의 다른 덩이로 가고, 기지 사이에서는 실행기의 규칙(BuildExecutor::spreadWorkers)대로 옮긴다:
  1. 덩이마다 2기가 안 되는 기지를, 2기가 넘는 기지의 일꾼으로 채운다   2. 3기로 같은 일을 한다
새 일꾼(choosePatch)도 2기가 안 되는 기지, 3기가 안 되는 기지 순서로 간다. 옮기는 동안에는 벌지 못한다.
상수는 data/sc1_field.json (tools/measure_field.py 가 OpenBW 에서 잰다).
"""
from __future__ import annotations

import heapq
import json
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data" / "sc1_field.json"
WARP_NEXUS = 1800 + 71       # 넥서스 건설과 소환 마무리
SPEED = 4.92                 # 일꾼의 속도(픽셀/프레임)
INF = float("inf")


def load(start=0):
    d = json.loads(DATA.read_text(encoding="utf-8"))
    return {"cap": d["cap"], **d["starts"][start]}


class Base:
    __slots__ = ("site", "left", "share", "n", "rates", "total", "dry")

    def __init__(self, site, left, share, n=0):
        self.site, self.left, self.share, self.n = site, left, share, n       # n = 캐고 있는 일꾼

    def copy(self):
        o = Base.__new__(Base)
        o.site, o.left, o.share, o.n, o.rates, o.total, o.dry = self.site, self.left[:], self.share[:], self.n, self.rates, self.total, self.dry
        return o

    def refresh(self, cap):
        """덩이마다의 수입과, 다음 덩이가 마를 때까지의 시간"""
        k = len(self.left)
        if not k or not self.n:
            self.rates, self.total, self.dry = (0.0,) * k, 0.0, INF
            return
        q, r = divmod(self.n, k)
        self.rates = [min((q + (i < r)) * s, cap) for i, s in enumerate(self.share)]
        self.total = sum(self.rates)
        self.dry = min(x / v for x, v in zip(self.left, self.rates) if v > 0)


class Field:
    """t 프레임까지 캔 미네랄 mined. bases = 완성된 기지. 일꾼은 기지마다의 수로만 다룬다."""
    __slots__ = ("F", "t", "mined", "bases", "coming")

    def __init__(self, F, t=0.0):
        self.F, self.t, self.mined, self.bases, self.coming = F, float(t), 0.0, [], []   # coming = [(도착 시각, 기지 자리)]

    def copy(self):
        o = Field.__new__(Field)
        o.F, o.t, o.mined, o.bases, o.coming = self.F, self.t, self.mined, [b.copy() for b in self.bases], self.coming[:]
        return o

    def open(self, site, n=0, left=None):
        """기지가 완성됐다. left = 덩이마다 남은 양 (가까운 순). 없으면 새 기지"""
        s = self.F["sites"][site]
        left = [float(s["amount"])] * len(s["share"]) if left is None else list(map(float, left))
        share = s["share"][len(s["share"]) - len(left):] if len(left) < len(s["share"]) else s["share"]
        keep = [(x, v) for x, v in zip(left, share) if x > 0]
        b = Base(site, [x for x, _ in keep], [v for _, v in keep], n)
        b.refresh(self.F["cap"])
        self.bases.append(b)
        self.spread()

    def _away(self, site):
        return sum(1 for _, s in self.coming if s == site)

    def travel(self, a, b):
        """기지 사이를 걷는 시간. 본진에서 나가는 길은 언덕을 돌아가므로 넥서스를 지으러 간 시간에서 잰 값을 쓴다
        (앞마당까지 직선으로는 265, 실제로는 600쯤. 2026-12-23: 본진이 마를 때 일꾼 20기가 옮겨 가는 시간을 절반으로 보았다)"""
        if a != b and 0 in (a, b):
            return max(self.F["sites"][a or b]["nexus"] - WARP_NEXUS, 0)
        p, q = self.F["sites"][a]["at"], self.F["sites"][b]["at"]
        return self.F["detour"] * ((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2) ** 0.5 * 32 / SPEED

    def join(self, took=0.0, near=0):
        """새 일꾼이 took 프레임 뒤부터 캔다. near = 태어난 넥서스의 자리"""
        live = [b for b in self.bases if b.left]
        if not live:
            return
        def key(b):
            n = b.n + self._away(b.site)
            return 0 if n < 2 * len(b.left) else 1 if n < 3 * len(b.left) else 2, self.travel(near, b.site)
        b = min(live, key=key)
        heapq.heappush(self.coming, (self.t + took + self.travel(near, b.site), b.site))

    def leave(self, k=1, site=None):
        """일꾼 k 기가 캐기를 그만둔다(건설, 가스). site 가 없으면 일꾼이 가장 많은 기지에서"""
        for _ in range(k):
            live = [b for b in self.bases if b.n and (site is None or b.site == site)] or [b for b in self.bases if b.n]
            if not live:
                return
            b = max(live, key=lambda b: b.n)
            b.n -= 1
            b.refresh(self.F["cap"])

    def spread(self):
        live = [b for b in self.bases if b.left]
        if not live:
            return
        def send(a, b, k):
            a.n -= k
            for _ in range(k):
                heapq.heappush(self.coming, (self.t + self.travel(a.site, b.site), b.site))
            a.refresh(self.F["cap"])
        for a in self.bases:                                     # 다 마른 기지의 일꾼은 하나씩 자리를 찾아간다
            while a.n and not a.left:
                a.n -= 1
                self.join(near=a.site)
        if len(live) < 2:
            return
        for m in (2, 3):
            for b in live:
                while b.n + self._away(b.site) < m * len(b.left):
                    a = max((x for x in live if x is not b and x.n > m * len(x.left)), key=lambda x: x.n, default=None)
                    if a is None:
                        break
                    send(a, b, 1)

    @property
    def rate(self):
        return sum(b.total for b in self.bases)

    def _next(self):
        """다음 사건까지의 시각: 덩이가 마르거나 일꾼이 닿는다"""
        t = min((b.dry for b in self.bases), default=INF) + self.t
        return min(t, self.coming[0][0]) if self.coming else t

    def _run(self, t):
        d = t - self.t
        if d > 0:
            for b in self.bases:
                if b.total:
                    b.left = [x - v * d for x, v in zip(b.left, b.rates)]
                    b.dry -= d
                    self.mined += b.total * d
            self.t = t

    def _event(self):
        moved = False
        while self.coming and self.coming[0][0] <= self.t + 1e-9:
            _, site = heapq.heappop(self.coming)
            b = next(b for b in self.bases if b.site == site)
            b.n += 1
            b.refresh(self.F["cap"])
            moved = moved or not b.left
        for b in self.bases:
            if b.left and b.dry <= 1e-6:
                keep = [(x, v) for x, v in zip(b.left, b.share) if x > 1e-3]
                b.left, b.share = [x for x, _ in keep], [v for _, v in keep]
                b.refresh(self.F["cap"])
                moved = True
        if moved:
            self.spread()

    def advance(self, t):
        while self._next() <= t:
            self._run(self._next())
            self._event()
        self._run(t)

    def when(self, need, limit=INF):
        """캔 양이 need 에 닿는 시각까지 간다. 다 말라 닿을 수 없으면 INF"""
        while self.mined < need:
            r, t = self.rate, self._next()
            hit = self.t + (need - self.mined) / r if r else INF
            if min(hit, t) > limit or min(hit, t) == INF:
                return INF
            if hit <= t:
                self._run(hit)
                break
            self._run(t)
            self._event()
        return self.t
