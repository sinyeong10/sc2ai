"""덩이마다의 수입을 OpenBW 에서 재어 data/sc1_field.json 에 쓰고, 다 마를 때까지의 판으로 모델(sc1_field.py)을 점검한다. 1분쯤.

    .venv/Scripts/python.exe -X utf8 bridge/tools/measure_field.py            # 재고 점검한다
    .venv/Scripts/python.exe -X utf8 bridge/tools/measure_field.py --check    # 점검만

판 = 일꾼과 넥서스 수를 달리해 기지 1~5곳을 펴고, 더는 명령하지 않고 맵이 마를 때까지 둔 것. 한 판을 재는 데 쓰면 점검에는 쓰지 않는다.
"""
import argparse
import collections
import json
import statistics as st
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sc1_field as sf  # noqa: E402
from env import make_env  # noqa: E402

# (멀티 수, 첫 멀티 뒤의 일꾼, 마지막 일꾼, 파일런)
FIT = [(4, 2, 0, 0), (4, 6, 10, 0), (4, 8, 30, 4), (1, 6, 6, 1), (2, 4, 14, 2)]
CHECK = [(4, 4, 4, 0), (4, 8, 20, 3), (0, 4, 8, 1), (1, 8, 14, 2), (2, 8, 4, 1), (3, 6, 20, 3)]


def game(job):
    start, (bases, first, more, pylons) = job
    rec, trips = [], {}

    def placed(o):
        """명령부터 완성까지. 놓이기 전에는 명령한 프레임, 놓인 뒤에는 -(걸린 시간)"""
        for b in o.extra["bases"]:
            if not b["done"] and trips.get((b["x"], b["y"]), 0) > 0:
                trips[b["x"], b["y"]] -= o.frame + b["remaining"]
    with make_env("sc1-openbw", start_player=start) as env:
        o = env.reset(1000, seed=1)
        for a in [0] * 4 + [1] + [0] * 4 + [4] * (bases > 0) + [0] * first + [1] + [4] * (bases > 1) + [0] * 2 + [4] * (bases > 2) + [1] * (1 + pylons) + [4] * (bases > 3) + [0] * more:
            o = env.step(a)
            if not o.accepted:
                raise RuntimeError(f"{job}: {o.error}")
            for w in o.extra["watches"] if a == 4 else ():
                if "Nexus" in w["type"]:
                    trips.setdefault((w["tx"], w["ty"]), o.frame)
            placed(o)
        while not o.extra["watches"] == [] or o.extra["nexus_queue"]:
            o = env.step(8, frames=50)
            placed(o)
        while len(rec) < 400:
            rec.append((o.frame, o.state[0], [{k: b[k] for k in ("x", "y", "done", "remaining", "left", "on", "geysers")} for b in o.extra["bases"]]))
            if all(b["done"] and not sum(b["left"]) for b in o.extra["bases"]):
                break
            o = env.step(8, frames=250)
            if o.done:
                break
    return rec, {k: -v for k, v in trips.items() if v < 0}


def play(kinds):
    jobs = [(s, k) for k in kinds for s in (0, 1)]
    with ThreadPoolExecutor(10) as ex:
        return list(zip(jobs, ex.map(game, jobs)))


def fit(games):
    rate, full, amount, order, trip, gas = collections.defaultdict(list), [], {}, {0: [], 1: []}, collections.defaultdict(list), {}
    for (s, _), (rec, took) in games:
        for at, x in took.items():
            trip[s, at].append(x)
        for _, _, bases in rec:
            for b in bases:
                if (b["x"], b["y"]) not in order[s]:
                    order[s].append((b["x"], b["y"]))
                gas[b["x"], b["y"]] = b["geysers"]
                if b["done"]:
                    amount[b["x"], b["y"]] = max(amount.get((b["x"], b["y"]), []), b["left"], key=len)
        for (t0, _, a), (t1, _, c) in zip(rec, rec[1:]):
            for x, y in zip(a, c):
                if not x["done"] or len(x["left"]) != len(y["left"]) or len(x["left"]) != len(amount[x["x"], x["y"]]):
                    continue
                for p, (l0, l1, n0, n1) in enumerate(zip(x["left"], y["left"], x["on"], y["on"])):
                    if n0 == n1 == 2:
                        rate[x["x"], x["y"], p].append((l0 - l1) / (t1 - t0) / 2)
                    elif n0 == n1 and n0 >= 3:
                        full.append((l0 - l1) / (t1 - t0))
    out = {"map": "(2)Astral Balance.scm", "cap": round(st.mean(full), 5), "starts": []}
    for s in (0, 1):
        sites = [{"at": list(at), "amount": 1500, "geysers": gas[at], "nexus": round(st.mean(trip[s, at])) if (s, at) in trip else 0, "share": [round(st.mean(rate[(*at, p)]), 5) for p in range(len(amount[at]))]} for at in order[s]]
        out["starts"].append({"detour": 1.15, "sites": sites})
    sf.DATA.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print("한계", out["cap"], "| 2기를 잰 구간", sum(map(len, rate.values())), "| 3기 이상", len(full))


def model(start, rec):
    """첫 기록의 상태에서 시작해, 기록과 같은 프레임마다 캔 양"""
    F, (t, _, bases) = sf.load(start), rec[0]
    f, at, wait = sf.Field(F, t), [tuple(s["at"]) for s in F["sites"]], []
    f.bases = []
    for b in bases:
        if b["done"]:
            i = at.index((b["x"], b["y"]))
            f.bases.append(sf.Base(i, list(map(float, b["left"])), F["sites"][i]["share"][:len(b["left"])], sum(b["on"])))
            f.bases[-1].refresh(F["cap"])
        else:
            wait.append((t + b["remaining"], at.index((b["x"], b["y"]))))
    f.spread()
    out = []
    for frame, _, _ in rec:
        while wait and min(wait)[0] <= frame:
            w = min(wait)
            wait.remove(w)
            f.advance(w[0])
            f.open(w[1])
        f.advance(frame)
        out.append((f.mined, sum(len(b.left) for b in f.bases)))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    if not a.check:
        fit(play(FIT))
    rows = []
    print("| 자리 | 기지 | 일꾼 | 기간 | 캔 양 | 모델의 오차, 가장 큰 때 | 전체의 % | 절반을 캔 시각의 차이 | 마지막 덩이가 마른 시각의 차이 |\n|---|---|---|---|---|---|---|---|---|")
    for (s, kind), (rec, _) in play(CHECK):
        got, real = model(s, rec), [r[1] - rec[0][1] for r in rec]
        off = [g[0] - r for g, r in zip(got, real)]
        worst = max(off, key=abs)
        first = lambda xs, ok: next((rec[i][0] for i, x in enumerate(xs) if ok(x)), rec[-1][0])
        half = first(got, lambda g: g[0] >= real[-1] / 2) - first(real, lambda r: r >= real[-1] / 2)
        dry = first(got, lambda g: g[1] == 0 or g[0] >= real[-1]) - first(real, lambda r: r >= real[-1])
        rows.append(abs(worst) / real[-1])
        print(f"| P{s + 1} | {len(rec[0][2])} | {sum(sum(b['on']) for b in rec[0][2])} | {rec[0][0]}~{rec[-1][0]} | {real[-1]} | {worst:+.0f} | {100 * worst / real[-1]:+.1f}% | {half:+d} | {dry:+d} |")
    print(f"가장 큰 오차의 평균 {100 * st.mean(rows):.1f}%, 최대 {100 * max(rows):.1f}%")


if __name__ == "__main__":
    main()
