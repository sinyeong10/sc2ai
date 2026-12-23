"""rl/formula.py 의 상수를 재고, 수식을 OpenBW 와 견준다.

    .venv/Scripts/python.exe -X utf8 rl/formula_check.py --measure   # 상수를 다시 잰다 → rl/formula.json (1분)
    .venv/Scripts/python.exe -X utf8 rl/formula_check.py             # 점검 → rl/results/formula/check.json (1분)

재는 데 쓰는 것: OpenBW 에서 일꾼 4~28기의 수입, build-openbw/records/rl.jsonl 의 "fit" 판(bridge/tools/record_sc1.py 가 만든다).
점검에 쓰는 것: rl/runs/main/openbw.jsonl 의 판과, 수식이 고른 순서를 OpenBW 에서 새로 돌린 판. 둘 다 상수를 재는 데 쓰지 않았다.
"""
import argparse
import collections
import json
import math
import statistics as st
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

import formula
from buildenv import HERE_RUNS, ROOT, es, goal_name, text
from games import make_env, openbw, read

RECORDS = ROOT / "build-openbw" / "records" / "rl.jsonl"
OUT = ROOT / "rl" / "results" / "formula"
FRAME, ID, TYPE, DONE, ORDER, TARGET, CARRY = range(7)
PROBE, BUILDINGS, PLACE = 64, {156: 1, 160: 2, 157: 5, 164: 6}, 30
KINDS = {1: "pylon", 2: "gateway", 5: "assimilator", 6: "core"}


def normality(x):
    """평균 0 으로 맞춘 편차가 정규분포에 얼마나 가까운가. ks 는 누적분포의 최대 차이, limit 은 5% 기준."""
    z = np.sort((np.asarray(x, float) - np.mean(x)) / np.std(x))
    n, cdf = len(z), np.array([.5 * (1 + math.erf(v / 2 ** .5)) for v in z])
    return {"n": n, "sd": round(float(np.std(x)), 2), "skew": round(float(np.mean(z ** 3)), 2),
            "ks": round(float(max(np.max(np.arange(1, n + 1) / n - cdf), np.max(cdf - np.arange(n) / n))), 3), "limit": round(1.36 / n ** .5, 3),
            "within1sd": round(float(np.mean(abs(z) < 1)), 3), "within2sd": round(float(np.mean(abs(z) < 2)), 3)}


def measure_income(seeds=(12345, 1, 2, 3), windows=16, frames=250):
    """일꾼 수마다 {일꾼: [1000 프레임당 미네랄, ...]}. 일꾼을 다 뽑고 1800 프레임 뒤부터 4 × frames 프레임씩 잰다."""
    jobs, lock, got = iter([(n, s) for n in range(4, 29) for s in seeds]), threading.Lock(), collections.defaultdict(list)

    def work(_):
        with make_env("sc1-openbw") as env:
            while True:
                with lock:
                    j = next(jobs, None)
                if j is None:
                    return
                n, seed = j
                env.reset(1, seed=seed)
                cap = 9
                for w in range(4, n):
                    if cap - w <= 2 and cap < n:
                        env.step(1)
                        cap += 8
                    env.step(0)
                o = env.step(8, frames=1800)
                seen = [(o.frame, o.state[0], o.state[4])]
                for _ in range(windows):
                    o = env.step(8, frames=frames)
                    seen.append((o.frame, o.state[0], o.state[4]))
                if seen[0][2] != n:
                    raise RuntimeError(f"일꾼 {n}기를 다 뽑지 못했다: {seen[0]}")
                with lock:
                    got[n] += [(b[1] - a[1]) / (b[0] - a[0]) * 1000 for a, b in zip(seen[::4], seen[4::4])]
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(work, range(8)))
    return dict(sorted(got.items()))


def deliveries(trace):
    """({일꾼: [(반납 프레임, 1 미네랄 | 2 가스)]}, {일꾼: 태어난 프레임}, {일꾼: 건설하러 간 프레임들}, {종류: 놓인 프레임들})"""
    carry, out, born, build = {}, collections.defaultdict(list), {}, collections.defaultdict(list)
    placed = {}
    for r in trace:
        if not isinstance(r, list):
            continue
        if r[TYPE] in BUILDINGS and r[ID] not in placed:
            placed[r[ID]] = (r[FRAME], BUILDINGS[r[TYPE]])
        if r[TYPE] != PROBE:
            continue
        i, c = r[ID], r[CARRY]
        if r[DONE] == 1:
            born.setdefault(i, r[FRAME])
        if carry.get(i) and not c:
            out[i].append((r[FRAME], carry[i]))
        carry[i] = c
        if r[ORDER] == PLACE:
            build[i].append(r[FRAME])
    kinds = collections.defaultdict(list)
    for f, k in sorted(placed.values()):
        kinds[k].append(f)
    return out, born, build, kinds


def measure():
    F, P = es.load_profile(), 8
    by = measure_income()
    # 꺾인 직선 맞추기: 1배수, 2배수, 3배수 구간의 기울기. 4배수 구간은 0 인지 확인만 한다
    X = [[min(max(n - P * i, 0), P) for i in range(4)] for n in by for _ in by[n]]
    y = [v for n in by for v in by[n]]
    slope = np.linalg.lstsq(np.array(X, float), np.array(y), rcond=None)[0]
    rate = np.linalg.lstsq(np.array(X, float)[:, :3], np.array(y), rcond=None)[0]
    mean = {n: st.mean(v) for n, v in by.items()}
    parts = {f"{P * i + 1}~{P * i + P}": normality([v - mean[n] for n in by if P * i < n <= P * i + P for v in by[n]]) for i in range(4)
             if any(P * i < n <= P * i + P for n in by)}
    trip, first, first0, away, travel = [], [], [], [], collections.defaultdict(list)
    gas_first, gas_gap = [], []
    fit = [g for g in read(RECORDS) if g["set"] == "fit" and g.get("trace") and g.get("end")]
    for g in fit:
        out, born, build, placed = deliveries(g["trace"])
        for i, v in out.items():
            m, gas = [f for f, k in v if k == 1], [f for f, k in v if k == 2]
            if m:
                (first0 if born[i] <= 1 else first).append(m[0] - born[i])
            for a, b in zip(m, m[1:]):
                if any(a < f < b for f in gas):
                    continue
                (away if any(a <= f <= b for f in build[i]) else trip).append(b - a)
        for k in KINDS:
            told = [f for a, f in zip(g["seq"], g["frames"]) if a == k]
            travel[k] += [b - a for a, b in zip(told, placed[k])]
        gas = sorted(f for v in out.values() for f, k in v if k == 2)
        if len(gas) > 6 and placed[5]:
            ready = placed[5][0] + F.build[5]
            gap = (gas[-1] - gas[0]) / (len(gas) - 1)
            gas_gap.append(gap)
            gas_first.append(gas[0] - ready)
    t = st.mean(trip)
    c = {"map": F.map, "patches": P, "start_workers": 4, "income": [],
         "start_delay": round(st.mean(first0) - t / 2, 1), "spawn_delay": round(st.mean(first) - t / 2, 1),
         "builder_away": round(st.mean(away) - t, 1), "gas_leave": 0.0, "travel": {KINDS[k]: round(st.mean(v), 1) for k, v in travel.items()},
         "build": {KINDS[k]: F.build[k] for k in KINDS}, "probe": F.probe, "latency": F.latency,
         "gas_delay": round(st.mean(gas_first) - st.mean(gas_gap), 1), "gas_rate": round(8 / st.mean(gas_gap), 5), "room": F.gateway_room, "sd_minerals": 0.0}
    # 빌드 중의 채취량에 맞추는 값은 셋뿐이다: 처음 4기의 몫, 5~8기의 몫, 가스 일꾼이 빠지는 시점(들고 있던 미네랄은 반납하고 간다).
    # 건설 일꾼이 비우는 시간(builder_away)은 잰 값 그대로 쓴다. 함께 맞추면 수입의 몫과 섞여 뜻 없는 값이 나온다.
    data, full = [(g, deliveries(g["trace"])) for g in fit], P * (rate[0] + rate[1]) / 1000    # full: 2배수까지 찼을 때의 수입
    x = np.array([rate[0], rate[0], 50.0])

    def put(x):
        a, b = x[0] / 1000, x[1] / 1000
        c["income"] = [[4, a], [P - 4, b], [P, (full - 4 * a - (P - 4) * b) / P], [P, rate[2] / 1000]]
        c["gas_leave"] = float(x[2])
        return np.array([e for g, d in data for e in mined_error(g, c, d)])
    for _ in range(6):
        e = put(x)
        J = np.stack([(put(x + h) - e) / h.sum() for h in np.diag([0.3, 0.3, 5.0])], 1)
        x = x - np.linalg.lstsq(J, e, rcond=None)[0]
    dev = put(x)
    c["income"] = [[n, round(float(r), 6)] for n, r in c["income"]]
    c["gas_leave"] = round(c["gas_leave"], 1)
    c["sd_minerals"] = round(float(np.std(dev)), 2)
    old = formula.constants()                    # 테크 건물과 아콘의 상수(calibrate_units.py)는 그대로 둔다
    c = {**old, **c, "travel": {**old["travel"], **c["travel"]}}
    formula.CONST.write_text(json.dumps(c, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    OUT.mkdir(parents=True, exist_ok=True)
    info = {"income_per_1000": {n: round(m, 1) for n, m in mean.items()}, "slope_per_worker": [round(float(s), 1) for s in slope], "income_deviation": parts,
            "fit_games": len(fit), "mined_mean_error_on_fit": round(float(np.mean(dev)), 2)}
    (OUT / "measure.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(c, ensure_ascii=False)); print(json.dumps(info, ensure_ascii=False))


def mined_error(g, c, seen=None):
    """실제로 명령이 내려진 시각을 그대로 넣었을 때, 500 프레임마다 (실제로 모은 미네랄 - 수식의 평균). 가스가 완성된 뒤도 넣는다."""
    out, born, build, placed = seen or deliveries(g["trace"])
    p = formula.Plan(c)
    for f in born.values():
        if f > 1:
            p._change(f + c["spawn_delay"], 1)
    for k in KINDS:
        for a, f in zip(g["seq"], g["frames"]):
            if a == k:
                p._change(f, -1)
                p._change(f + c["builder_away"], 1)
    if placed[5]:
        p._change(placed[5][0] + c["build"]["assimilator"] + c["gas_leave"], -3)
    got = sorted(f for v in out.values() for f, k in v if k == 1)
    return [50 + 8 * sum(f <= t for f in got) - p.mined(t) for t in range(500, g["end"], 500)]


def check():
    c, OUT_ = formula.constants(), {}
    recs = [g for g in read(RECORDS) if g["set"] == "check" and g.get("trace") and g.get("end")]
    dev = [x for g in recs for x in mined_error(g, c)]
    OUT_["mined"] = {"games": len(recs), "mean_error": round(float(np.mean(dev)), 2), **normality(dev)}
    print("모은 미네랄 (실제 - 수식):", OUT_["mined"])
    # 1. 순서가 정해졌을 때의 완성 시각
    rows, errs, zs = {}, collections.defaultdict(list), []
    for r in read(HERE_RUNS / "main" / "openbw.jsonl"):
        rows.setdefault((tuple(r["goal"]), tuple(r["seq"])), []).append(r["end"])
    for (goal, seq), ends in rows.items():
        e, sd = formula.end_of(seq, c, spread=True)
        x = st.mean(ends) - e
        errs[goal].append((x, st.mean(ends), e))
        if sd:
            zs.append(x / sd)
    al = [x for v in errs.values() for x in v]
    OUT_["given_order"] = {"orders": len(al), "mean_error": round(st.mean(x[0] for x in al), 1), "mean_abs_error": round(st.mean(abs(x[0]) for x in al), 1),
                           "mean_abs_percent": round(100 * st.mean(abs(x[0]) / x[1] for x in al), 2), "deviation": normality([x[0] for x in al]),
                           "within1sd_predicted": round(float(np.mean(np.abs(zs) < 1)), 3), "within2sd_predicted": round(float(np.mean(np.abs(zs) < 2)), 3)}
    print("순서가 정해졌을 때:", OUT_["given_order"])
    # 2. T(z, d): 풀어 본 목표와 한 번도 풀지 않은 목표
    best = json.loads((HERE_RUNS / "main" / "verify.json").read_text(encoding="utf-8"))
    known = {tuple(v["goal"]): st.mean(v["openbw"]) for v in best.values()}
    goals = [*known, (1, 1), (2, 1), (1, 2), (3, 1), (3, 2), (0, 4), (6, 0), (4, 2), (8, 0)]
    found = {g: formula.T(*g, c) for g in goals}
    played = openbw([(g, tuple(s), k) for g, (_, s) in found.items() for k in (12345, 1, 2)], 8)
    OUT_["T"] = []
    for g, (e, s) in found.items():
        real = [played[g, tuple(s), k]["end"] for k in (12345, 1, 2)]
        sd = formula.end_of(s, c, spread=True)[1]
        row = {"goal": goal_name(*g), "formula": round(e), "sd": round(sd, 1), "openbw_same_order": real, "best_known": round(known[g]) if g in known else None, "order": text(s)}
        OUT_["T"].append(row)
        print(row)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "check.json").write_text(json.dumps(OUT_, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--measure", action="store_true")
    measure() if ap.parse_args().measure else check()
