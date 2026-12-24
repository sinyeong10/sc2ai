"""강화학습 코드 시험. 게임 파일이 필요 없다.

    .venv/Scripts/python.exe -X utf8 rl/test_rl.py
"""
import itertools
import json
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

import algos
import book
import climb
import formula
import macro
import mix_rl
from buildenv import ACTIONS, FAIL_FRAMES, INDEX, SCALE, BuildOrderEnv, goal_name, parse_goal, play, tidy
from env import Obs
from games import make_env, one
from sc1_tech import NAME, PARTS, UNITS, chain

sys.path.insert(0, str(Path(__file__).resolve().parent / "proof"))
import prove  # noqa: E402
from live import planner  # noqa: E402

fails = 0


def check(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"[{'OK' if ok else 'FAIL'}] {name}{' → ' + str(detail) if detail != '' else ''}", flush=True)


def random_game(goal, rng):
    env, total = BuildOrderEnv(*goal), 0.0
    while not env.done:
        assert env.mask().any() and env.obs().shape == (BuildOrderEnv.OBS,) and np.isfinite(env.obs()).all()
        total += env.step(rng.choice(list(np.flatnonzero(env.mask()))))[0]
    return env, total


def test_env():
    check("목표 이름", all(goal_name(*parse_goal(g)) == g for g in ("z3", "d1", "z2d2")))
    rng, games = random.Random(1), []
    for goal in ((3, 0), (0, 2), (2, 2)):
        games += [(goal, *random_game(goal, rng)) for _ in range(60)]
    check("보상 합 = -완성 시각", all(abs(total + (e.end if e.end is not None else max(FAIL_FRAMES, -total * SCALE)) / SCALE) < 1e-3 for _, e, total in games))
    done = [(g, e) for g, e, _ in games if e.end is not None]
    check("완성한 판은 명령열만으로 다시 나옴", all(play(g, e.seq)[0] == e.end for g, e in done), f"{len(done)}판")
    with make_env("sc1-python") as env:
        rec = [one(env, "sc1-python", g, e.seq, None) for g, e in done[:40]]
    check("기록 파일의 형식: 명령마다 상태 하나, 완성 시각이 같음",
          all(r["end"] == e.end and len(r["obs"]) == len(r["seq"]) + 1 and len(r["obs"][0][1]) == 10 for r, (_, e) in zip(rec, done)))
    check("고른 명령은 그때의 가능한 명령 안에 있음", all(a in o[2] for r in rec for a, o in zip(r["seq"], r["obs"])))
    a = BuildOrderEnv(0, 1)
    b = a.copy()
    b.step(INDEX[1])
    check("복사본을 움직여도 원본은 그대로", a.seq == [] and a.sim.n_pylon == 0 and a.mask()[INDEX[2]] == False)  # noqa: E712
    check("질럿만 목표면 가스·코어·드라군은 고르지 못함", not any(random_game((2, 0), rng)[0].seq.count(x) for x in (5, 6, 7)))
    s, e = tidy((1, 0), [1, 2, 0, 0, 0, 3])
    check("tidy 는 늦추지 않음", e <= play((1, 0), [1, 2, 0, 0, 0, 3])[0], s)


def test_algos():
    for name in algos.ALGOS:
        r, seen = algos.run(name, (1, 0), 0, 1500)
        spent = r["curve"][-1][0]
        ok = spent <= 1500 and r["best"] == play((1, 0), r["best_seq"])[0] and len(seen) == r["unique"] and all(a in ACTIONS for a in r["best_seq"])
        check(f"{name}: 예산을 지키고, 최고 판이 다시 나옴", ok, r["best"])
    x, y = (algos.run("reinforce", (2, 0), 3, 1500)[0] for _ in range(2))
    check("같은 시드는 같은 결과", x["best_seq"] == y["best_seq"] and x["greedy_seq"] == y["greedy_seq"] and x["games"] == y["games"])


def test_optimum():
    """작은 문제는 모두 세어 본 최적과 같아야 한다."""
    best = min(e for n in range(3, 7) for s in itertools.product((0, 1, 2, 3), repeat=n)
               if s.count(3) == 1 and s[-1] == 3 and (e := play((1, 0), s)[0]) is not None)
    check("질럿 1기: 빔 탐색 = 전수 탐색 (명령 6개까지)", algos.run("beam", (1, 0), 0, 3000)[0]["best"] == best, best)


def test_formula():
    """수식 T(z, d). 정확도는 formula_check.py 가 OpenBW 로 잰다. 여기서는 식이 뜻대로 움직이는지만 본다."""
    c = formula.constants()
    r = [formula.income(n, c) for n in range(33)]
    gain = [b - a for a, b in zip(r, r[1:])]
    check("수입: 3배수(24기)를 넘으면 늘지 않고, 2배수를 넘으면 크게 꺾임", max(gain[24:]) < 1e-12 and max(gain[16:24]) < 0.5 * min(gain[:16]))
    p = formula.Plan(c)
    check("게이트 없이 질럿, 파일런 없이 게이트는 안 됨", not p.copy().add(3) and not p.copy().add(2) and p.t[0] == -1)
    check("파일런 하나로 인구 17 을 넘지 못함", formula.end_of((1, 2) + (0,) * 13 + (3,), c) is None and formula.end_of((1, 2) + (0,) * 11 + (3,), c) is not None)
    # 건설 일꾼이 자리를 비우면 모으는 시각이 늦어진다
    away = formula.end_of((1, 2, 3), {**c, "builder_away": 0.0})
    check("이동하는 동안 못 캐는 몫이 들어 있음", formula.end_of((1, 2, 3), c) > away + 10, f"{formula.end_of((1, 2, 3), c) - away:.0f}프레임")
    check("질럿 1기의 답은 파일런, 게이트, 질럿", formula.T(1, 0, c)[1] == (1, 2, 3))
    t = {(z, d): formula.T(z, d, c, 3)[0] for z in range(4) for d in range(3) if z + d}
    check("유닛을 더 뽑으면 더 늦음", all(t[z, d] < t[g] for z, d in t for g in ((z + 1, d), (z, d + 1)) if g in t))


def test_units():
    """프로토스의 모든 유닛의 계획. 실제로 그렇게 되는지는 unit_check.py 와 bridge/test_sc1_backends.py units 가 OpenBW 로 잰다."""
    c, bad, plans = formula.constants(), [], {}
    for a in UNITS:
        end, seq = plans[a] = formula.solve({a: 1}, c, 1)
        need = chain([a]) | {1}
        if not need <= set(seq) or set(seq) - need - {0, a, PARTS.get(a)} or seq.count(a) != 1 or seq[-1] != a or abs(formula.end_of(seq, c) - end) > 0.01:
            bad.append((NAME[a], formula.text(seq)))
    check(f"유닛 {len(UNITS)}종: 필요한 건물이 다 있고 쓸모없는 건물은 없음. 처음부터 다시 계산해도 같은 시각", not bad, bad or "")
    check("선행 건물이 많은 유닛이 더 늦음", plans[3][0] < plans[7][0] < plans[24][0] < plans[25][0] and plans[27][0] < plans[29][0] and plans[12][0] < plans[31][0])
    fits = lambda n, s: formula.fits(c, n, s)
    check("파일런 하나: 작은 건물 둘 뒤에는 큰 건물이 하나 더 들어감", [fits(1, s) for s in ("BSSB", "BSSSB", "BBS", "BBSSS", "BSBSS", "SB", "BSSSSS")] == [True, True, True, False, False, True, False])
    check("파일런이 없으면 못 짓고, 늘면 더 들어감", not fits(0, "B") and fits(2, "BBSSS") and not fits(1, "B" * 5) and fits(2, "B" * 5))
    p = formula.Plan(c)
    done = [p.add(a) for a in (0, 0, 0, 1, 2, 5, 6, 18, 20, 21, 28)]
    check("커세어: 로보틱스와 옵저버토리 뒤에도 파일런 하나로 스타게이트를 지음", all(done) and p.laid == "BSSSB")
    q = formula.Plan(c)
    check("템플러 둘이 있어야 아콘", all(q.add(a) for a in (0, 0, 0, 1, 2, 5, 6, 1, 10, 11, 12)) and not q.copy().add(31) and q.add(12) and q.add(31) and not q.copy().add(31) and q.parts[12] == [])


def test_checks():
    """커밋된 점검 결과가 앞뒤가 맞는가."""
    small = json.loads((prove.ROOT / "rl" / "results" / "small-check.json").read_text(encoding="utf-8"))["rows"]
    closed = [r for r in small if r["state"] == "closed"]
    check("증명된 최적보다 빠른 계획은 없고, 증명은 탐색이 다룬 시각 안에 있음",
          len(closed) >= 30 and all(r["bound"] == r["best"] <= prove.HORIZON and all((r[m]["openbw"] or 1e9) >= r["best"] for m in ("live", "formula", "expsim", "engine")) for r in closed), len(closed))
    for path in sorted((prove.ROOT / "rl" / "results").glob("unit-check*.json")):
        rows = json.loads(path.read_text(encoding="utf-8"))["rows"]
        check(f"{path.name}: 모든 유닛이 있고, 찾은 최고보다 빠른 계획은 없음", {r["unit"] for r in rows} == {NAME[a] for a in UNITS} and all(not r["formula"] or r["formula"] >= r["best"] for r in rows), len(rows))


def test_resume():
    """게임 중간의 관측에서 이어 가는 수식과, 라이브 계획기가 그것을 고르는 조건."""
    c, off = formula.constants(), []
    for r in json.loads((Path(__file__).resolve().parent / "test_states.json").read_text(encoding="utf-8")):    # OpenBW 에서 받아 둔 관측과 완성 시각
        o = Obs(r["frame"], r["frame"], r["state"], extra=r["extra"])
        off.append(round(100 * abs(formula.end_of(r["seq"], c, start=formula.resume(c, o)) / r["openbw"] - 1), 1))
    check("중간에서 이어 간 예상 시각이 OpenBW 와 3% 안", max(off) < 3, off)
    x = {**o.extra, "buildings": {k: {"ready": n, "building": [], "pending": []} for k, n in (("nexus", 1), ("pylon", 1), ("gateway", 2), ("core", 1), ("citadel", 1), ("assimilator", 1))}, "pylons_building": [], "pylons_pending_elapsed": [], "gateways_building": [], "gateways_pending_elapsed": [], "lines": {"gateway": [0, 0], "robotics": [], "stargate": []}}
    at = lambda **kw: formula.resume(c, Obs(o.frame, o.frame, [*o.state[:3], 17, *o.state[4:]], extra={**x, **kw}))
    check("지은 순서를 알면 기록보관소가 들어가고, 모르면 자리가 없다고 봄", at(laid="BSSB").add(11) and not at().add(11))
    making = {**x["lines"], "stargate": [2400]}
    one = lambda units: formula.solve({3: 1}, c, start=at(lines=making, units=units))[0] - o.frame
    check("다른 유닛을 만드는 중이어도 그것을 기다리지 않음", one({"arbiter": {"in_production": 1, "last": 2400}}) < 1500, one({"arbiter": {"in_production": 1, "last": 2400}}))
    check("같은 유닛을 만드는 중이면 그것까지 나와야 끝남", one({"zealot": {"in_production": 1, "last": 2400}}) == 2400)
    o.extra.update(nexus_queue=3, supply_issued=20)
    o.state[2] = 18
    sim = planner.ee.exp_from_snapshot(dict(planner.ee.ss.DEFAULT_PARAMS), o, "zealot", 1)
    check("넥서스 대기열의 인구를 한 번만 셈", sim.supply_used == formula.resume(c, o).used == 20, sim.supply_used)
    one_base = {"bases": [{"done": True, "patches": 8}], "buildings": {"nexus": {"ready": 1}, "assimilator": {"ready": 1, "left": [4000]}}}
    two = {"bases": one_base["bases"] * 2, "buildings": {"nexus": {"ready": 2}}}
    dry = {"bases": one_base["bases"], "buildings": {"nexus": {"ready": 1}, "assimilator": {"ready": 1, "left": [0]}}}
    check("수식은 자원이 남은 본진 하나에서만, 모든 유닛에 씀", [planner.formula_applies(*x, c) for x in ((one_base, "dragoon"), (two, "zealot"), (dry, "dragoon"), (one_base, "dark_templar"))]
          == [True, False, False, True])


def test_field():
    """덩이마다의 남은 양으로 계산하는 수입(bridge/sc1_field.py)."""
    F = macro.sf.load(0)
    f = macro.sf.Field(F)
    for i in range(5):
        f.open(i, 18 if i < 3 else 0)
    rates, whole = [], sum(len(s["share"]) * s["amount"] for s in F["sites"])
    for t in range(0, 60001, 500):
        g = f.copy()
        f.advance(t)
        g.advance(t - 250)
        g.advance(t)
        rates.append(f.rate)
        assert abs(f.mined - g.mined) < 1e-6 and abs(sum(sum(b.left) for b in f.bases) + f.mined - whole) < 1, t
    check("캔 양 + 남은 양 = 맵의 미네랄. 다 마르면 수입이 0", abs(f.mined - whole) < 1 and rates[-1] == 0 and whole == 51000, round(f.mined))
    steps = [r for r, before in zip(rates[10:], rates[9:]) if r < before - 1e-9]
    check("기지와 덩이가 하나씩 마르며 수입이 여러 단계로 줄어듦", len(steps) > 5 and rates[10] > 2 * rates[40] > 0, [round(r, 2) for r in rates[::5]][:14])
    one = macro.sf.Field(F)
    one.open(0, 24)
    check("덩이 8개의 수입은 일꾼 3배수에서 한계에 닿음", abs(one.rate - 8 * F["cap"]) < 1e-9)
    dry = macro.sf.Field(F)
    dry.open(0, 16, [20] * 8)
    dry.open(1)
    dry.advance(2000)
    check("마른 본진의 일꾼이 모두 앞마당으로 감", [b.n for b in dry.bases] == [0, 16] and dry.rate > 0.6, [b.n for b in dry.bases])


def test_macro():
    """멀티까지 고르는 계획(macro.py). 게임 중간의 관측은 OpenBW 에서 받아 둔 것이다."""
    c, F = formula.constants(), macro.sf.load(0)
    off = []
    for goal in ({3: 4}, {7: 5}, {3: 10}):
        end, seq = formula.solve(goal, c)
        off.append(round(100 * (macro.end_of(seq, c, F) / end - 1), 1))
    check("본진 하나에서는 수식과 3% 안에서 같음", max(map(abs, off)) < 3, off)
    x = {"workers": 32, "nexus": [11], "makers": {2: 7}, "rank": {}, "first": 8, "step": 2, "gas": [12], "tech": 10, "spare": 4, "ahead": 1.5, "eco": 1}
    for goal in ({3: 40}, {7: 30}, {29: 4}, {31: 3}, {3: 10, 7: 10}):
        end, seq = macro.build(goal, x, c, F)
        assert all(seq.count(a) == n for a, n in goal.items()) and seq.count(4) == 1 and macro.end_of(seq, c, F) == end < macro.NEVER, goal
    check("방침이 만든 순서는 목표만큼 뽑고, 순서만으로 같은 시각이 다시 나옴", True)
    solo = [macro.build({7: 70}, {**x, "nexus": [11, 20][:k], "gas": [12, 24][:max(k, 1)]}, c, F)[0] for k in (0, 1, 2)]
    check("드라군 70기는 본진의 12,000으로는 모자라고, 기지 셋이 둘보다 빠름", solo[2] < solo[1] < solo[0] == macro.NEVER, [round(t) for t in solo])
    p = macro.Grow(c, F)
    check("멀티는 넷까지. 건물 없이는 유닛도 못 뽑음", p.ready(3) >= macro.NEVER and all(p.add(4) for _ in range(4)) and not p.add(4))
    rows = json.loads((Path(__file__).resolve().parent / "test_macro_states.json").read_text(encoding="utf-8"))
    off, picks = [], []
    for r in rows:
        o, G = Obs(r["frame"], r["frame"], r["state"], extra=r["extra"]), macro.sf.load(r["start"])
        at = macro.resume(c, G, o)
        off.append(round(100 * ((macro.end_of(r["seq"], c, G, at) - o.frame) / (r["openbw"] - o.frame) - 1), 1))
        snap = {**r["extra"], "frame": r["frame"], "state": r["state"], "map": "(2)Astral Balance.scm", "supply_in_use": r["extra"]["supply_issued"], "supply_total": r["state"][3]}
        plan = planner.plan_goal(planner.ee.ss.DEFAULT_PARAMS, snap, "zealot", 10, {"seconds": 0.5})
        more = planner.plan_goal(planner.ee.ss.DEFAULT_PARAMS, snap, "zealot", 10, {"seconds": 0.5, "expand": 1})
        picks.append((plan.reason.split(",")[0], plan.actions.count(3), plan.actions.count(4), more.actions.count(4) <= 1))
        assert planner.macro_start({**snap, "map": "(4)Lost Temple.scm"}) is None
    check("덩이가 마르는 중간에서 이어 간 예상 시간이 OpenBW 와 평균 5%, 최대 12% 안", sum(map(abs, off)) / len(off) < 5 and max(map(abs, off)) < 12, off)
    check("라이브 계획기는 덩이가 곧 마르거나 멀티가 있으면 macro 를 쓰고, 시키지 않으면 새 멀티를 펴지 않음", all(p == ("macro", 10, 0, True) for p in picks), picks)


def test_mix():
    """여러 종류를 함께 뽑는 목표: 순서 다듬기(macro.polish)와 강화학습 환경(mix_rl.MixEnv)."""
    c, F, rng = formula.constants(), macro.sf.load(0), random.Random(3)
    goal = {3: 6, 7: 6, 12: 2}
    x = {"workers": 28, "nexus": [14], "makers": {2: 5}, "rank": {3: 0.2, 7: 0.1, 12: 0.5}, "first": 8, "step": 2, "gas": [12], "tech": 10, "spare": 4, "ahead": 1, "eco": 1}
    end, seq = macro.build(goal, x, c, F)
    better, other, n = macro.polish(seq, end, c, F, rng, time.time() + 1.5)
    check("다듬은 순서는 더 늦지 않고, 유닛과 넥서스의 수가 그대로이며, 처음부터 다시 계산해도 같은 시각", better < end and all(other.count(a) == seq.count(a) for a in (3, 4, 7, 12))
          and abs(macro.end_of(other, c, F) - better) < 1e-6, [round(end), round(better), n])
    rows = macro.search((goal, 1, 0, 2, 1))
    check("search 는 빠른 순서로, 다듬기 전의 계획도 함께 돌려줌", len(rows) > 1 and [r[0] for r in rows] == sorted(r[0] for r in rows) and all(r[1].count(a) == k for r in rows for a, k in goal.items()))
    env = mix_rl.MixEnv({7: 2, 31: 1}, c, F)
    can = lambda: {a for a, ok in zip(env.actions, env.mask) if ok}
    check("처음에는 일꾼, 파일런, 넥서스만 고를 수 있음", can() == {0, 1, 4}, can())
    while not env.done:
        for a in [1, 2] if len(env.seq) < 2 else [rng.choice(sorted(can()))]:
            env.step(env.index[a])
    check("아콘은 하이템플러 둘을 먼저 뽑아야 함", env.left0 == {7: 2, 31: 1, 12: 2})
    total, bad, done = 0.0, 0, 0
    for _ in range(60):
        env.reset()
        total = 0.0
        while not env.done:
            i = int(rng.choice(np.flatnonzero(env.mask)))
            total += env.step(i)
            bad += len(env.seq) == 0
        if env.end:
            done += 1
            bad += abs(total + env.end / mix_rl.SCALE) > 1e-6 or abs(macro.end_of(env.seq, c, F) - env.end) > 1e-6
    check("한 판의 보상 합 = -완성 시각/1000, 순서만으로 같은 시각이 다시 나옴", done > 5 and not bad, [done, bad])


def test_climb():
    """실측으로 다듬기(climb.py)의 계산 부분. 게임은 띄우지 않는다."""
    rng, seq = random.Random(4), (0, 0, 1, 4, 2, 0, 3, 7, 7, 3)
    rows = [climb.edit(seq, rng) for _ in range(300)]
    check("고친 순서도 유닛의 수는 그대로, 넥서스와 가스는 넣고 뺄 수 있음", all(r.count(a) == seq.count(a) for r in rows for a in (3, 7)) and {r.count(4) for r in rows} >= {0, 1, 2})
    old = [100, 110, 120, 130, 140, 150]
    check("같은 시드끼리 빼서 견줌", climb.paired(old, [x - 5 for x in old]) == (-5.0, 0.0, 6) and climb.paired([10, None], [7, 5]) == (-3.0, 0.0, 1))
    check("흔들림보다 큰 차이만 나아진 것이고, 실패한 판이 있으면 아님", climb.better(old, [x - 5 for x in old]) and not climb.better(old, [90, 125, 100, 140, 130, 149]) and not climb.better(old, [1, 1, 1, 1, 1, None]))


def test_book():
    """빌드 책에서 지금 위치를 찾는 규칙과, 라이브 계획기가 책을 쓰는 조건."""
    pages = {"map": "m", "starts": {"8,82": {"z2": {"seq": "0120033", "frames": [0, 700, 1500, 1501, 1700, 2500, 2600], "end": 3200}}}}
    ask = lambda have, frame, start="8,82", goal="z2": book.find(pages, start, goal, have, frame)
    check("처음에는 책 전체", ask([0] * 7, 3) == ([0, 1, 2, 0, 0, 3, 3], [0, 700, 1500, 1501, 1700, 2500, 2600], 3200))
    check("중간에는 나머지", ask([2, 1, 1, 0, 0, 0, 0], 1600) == ([0, 3, 3], [1700, 2500, 2600], 3200))
    check("늦음, 수가 다름, 자리나 목표가 다름이면 책을 쓰지 않음", [ask([2, 1, 1, 0, 0, 0, 0], 1749), ask([0, 1, 0, 0, 0, 0, 0], 800), ask([0] * 7, 3, "1,1"), ask([0] * 7, 3, goal="z3")]
          == [None] * 4 and ask([2, 1, 1, 0, 0, 0, 0], 1748))
    snap = {"frame": 1600, "map": "m", "state": [0, 0, 0, 0, 5, 1, 0, 0, 0, 1600], "bases": [{"done": True, "patches": 8, "x": 8, "y": 82, "queue": 1}],
            "buildings": {"nexus": {"ready": 1}, "pylon": {"ready": 1}, "gateway": {"pending": [20]}}, "units": {}}
    plan = lambda **kw: planner.plan_book({**snap, **kw}, "zealot", 2, 0, pages)
    check("라이브 스냅샷에서 책을 이어 감", plan() and plan().actions == [0, 3, 3] and plan().end_frame == 3200 and plan().reason == "book")
    check("다른 맵, 예비 자원, 사람이 지은 건물이면 책을 쓰지 않음", [plan(map="other"), plan(reserve_minerals=100), plan(buildings={**snap["buildings"], "forge": {"ready": 1}}),
          plan(buildings={**snap["buildings"], "gateway": {"ready": 2}})] == [None] * 4)
    c = formula.constants()
    check("ranked 의 첫째 = T", formula.ranked({3: 3}, c, 3)[0] == formula.T(3, 0, c, 3)[1])


def test_proof():
    """최적 증명의 도구. 증명 자체는 rl/proof/prove.py 가 OpenBW 로 한다."""
    trace = [{"patch": 0, "id": 9, "x": 1, "y": 2}, [0, 5, 64, 1, 85, 9, 0, 10, 10], [50, 5, 64, 1, 87, 9, 0, 20, 10], [130, 5, 64, 1, 90, 9, 1, 20, 10],
             [160, 5, 64, 1, 85, 9, 0, 10, 10], [200, 7, 156, 0, 0, -1, 0, 30, 30]]
    line = prove.encode("13", [170, 700], 1500, trace)
    seq, frames, minerals, gas, built, workers = prove.decode(line)
    check("기록 줄을 쓰고 다시 읽으면 같음", (seq, frames, minerals, gas, built) == ("13", [170, 700], [160], [], [(1, 200)]) and len(workers[0][1]) == 4)
    late = [x if not isinstance(x, list) or x[0] != 160 else [161, *x[1:]] for x in trace]
    other = prove.encode("12", [170, 800], 1600, late)
    check("앞부분이 같은데 다르게 흐른 판을 찾아냄", prove.prefix_conflicts([line, line])[1] == [] and len(prove.prefix_conflicts([line, other])[1]) > 0)
    done = json.loads(prove.RESULT.read_text(encoding="utf-8"))
    check("증명 결과: 닫힌 목표의 하한 = 최고 기록", all((r["bound"] == r["best"]) == (r["state"] == "closed") and r["bound"] <= r["best"] for r in done), len(done))
    if not shutil.which("g++"):
        print("[건너뜀] 탐색 프로그램 시험: g++ 가 PATH 에 없다")
        return
    # 하한은 엔진 상수만으로 정해진다. 상수를 적어 넣고, 앞의 판에서 일꾼의 반납을 앞당기면 점검이 잡아내는지 본다
    head = "1280 67 1.002195 9 252 2621 388 2723 324 2452 444 2532 " + "84 2612 171 2667 " * 8 + "301 601 751 520 970 670 970\n9 9 99999 25 6 7\n"
    game = lambda back: prove.encode("1", [900], None, [{"patch": 0, "id": 9, "x": 128, "y": 2640}, [0, 5, 64, 1, 85, 9, 0, 252, 2640], [40, 5, 64, 1, 86, 9, 0, 171, 2640],
                                                        [41, 5, 64, 1, 87, 9, 0, 171, 2640], [123, 5, 64, 1, 90, 9, 1, 171, 2640], [back, 5, 64, 1, 85, 9, 0, 252, 2640]])
    with tempfile.TemporaryDirectory() as d:
        exe = Path(d) / "search.exe"
        subprocess.run(["g++", "-std=c++17", "-O1", "-static", str(prove.HERE / "search.cpp"), "-o", str(exe)], check=True)
        codes = [subprocess.run([str(exe), "audit"], input=head + game(b), capture_output=True, text=True).returncode for b in (165, 135)]
    check("하한보다 빠른 반납이 있으면 점검이 실패함", codes == [0, 1], codes)


if __name__ == "__main__":
    test_env()
    test_formula()
    test_units()
    test_checks()
    test_resume()
    test_field()
    test_macro()
    test_mix()
    test_climb()
    test_book()
    test_proof()
    test_algos()
    test_optimum()
    print("실패", fails)
    sys.exit(1 if fails else 0)
