"""OpenBW 기록에서 맵별 이동 시간 자료를 만든다. sc1_engine_sim.py 가 읽는다.

    python -X utf8 bridge/tools/record_sc1.py    --map "(2)Astral Balance.scm" --out build-openbw/records/astral.jsonl
    python -X utf8 bridge/tools/calibrate_sc1.py build-openbw/records/astral.jsonl

"set" 이 "fit" 인 판만 쓴다. "check" 판은 정확도 확인용이라 읽지 않는다.
맵 자료는 실행기의 기본 규칙(rules="all")으로 기록한 것이다. 실행기의 규칙을 바꾸면 다시 만든다.
엔진 소스에 있는 값(채취 75프레임, 1회 8미네랄, 생산 시간)은 여기서 재지 않는다. 재는 것은 맵에 달린 이동 시간과,
소스에 숫자로 적혀 있지 않은 연출 시간이다.
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "bridge"))
from sc1_config import profile_path  # noqa: E402

UNITS = json.loads((ROOT / "bridge" / "data" / "sc1_units.json").read_text(encoding="utf-8"))["units"]
KIND = {UNITS[k]["id"]: k for k in UNITS}
ACTION = {"pylon": 1, "gateway": 2, "assimilator": 5, "core": 6}
MOVE, WAIT, RETURN, PLACE = 85, 86, 90, 30     # BWAPI Orders: MoveToMinerals, WaitForMinerals, ReturnMinerals, PlaceBuilding
GAS_WAIT, GAS_IN = 82, 83                      # WaitForGas, HarvestGas
FRAME, ID, TYPE, DONE, ORDER, TARGET, CARRY, X, Y = range(9)


def line_fit(points):
    """시간 = 상수 + 거리 / 속도. (상수, 프레임/픽셀)."""
    n, sx, sy = len(points), sum(p[0] for p in points), sum(p[1] for p in points)
    sxx, sxy = sum(p[0] ** 2 for p in points), sum(p[0] * p[1] for p in points)
    slope = (n * sxy - sx * sy) / (n * sxx - sx * sx)
    return [round((sy - slope * sx) / n, 3), round(slope, 5)]


def dist(a, b):
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def only(counter, what):
    """판마다 같아야 하는 값. 다르면 모형이 틀린 것이므로 멈춘다."""
    if len(counter) != 1:
        raise SystemExit(f"{what} 이 일정하지 않다: {counter.most_common(5)}")
    return next(iter(counter))


def gateway_room(rows):
    """완성된 파일런 수별로 들어간 게이트의 최대 수. 짓는 순서에 따라 이보다 적게 들어갈 수도 있다."""
    if not rows:
        raise SystemExit("게이트 자리 기록(set=room)이 없다. record_sc1.py 를 다시 돌린다")
    most, out = 0, []
    for p in range(1, max(r["pylons"] for r in rows) + 1):
        most = max([most] + [r["gates"] for r in rows if r["pylons"] == p])
        out.append(most)
    return out


def all_sites(played, rows):
    """지은 순서 → 마지막 건물의 자리. 여러 명령이 섞인 판(played)의 자리를 먼저 쓰고, 거기 없는 순서는 순서를 모두 돌린 판(set=site)에서 채운다."""
    more = defaultdict(Counter)
    for r in rows:
        for order, x, y in r.get("sites", []):
            more[order][x, y] += 1
    best = lambda c: list(c.most_common(1)[0][0])  # noqa: E731
    both = [k for k in played if k in more]
    print(f"건물 자리: 섞인 판 {len(played)}가지, 순서를 모두 돌린 판 {len(more)}가지. 겹치는 {len(both)}가지 중 같은 자리 {sum(best(played[k]) == best(more[k]) for k in both)}")
    return {k: best(played[k] if k in played else more[k]) for k in sorted({*played, *more}, key=lambda k: (len(k), k))}


def calibrate(rows, site_rows):
    trips, early = [], []                                 # 일꾼의 왕복 기록 (scan_worker)
    sites, spots = defaultdict(Counter), defaultdict(Counter)
    place, extra, latency, spawn_at = defaultdict(list), defaultdict(Counter), Counter(), Counter()
    gas = defaultdict(list)
    for r in rows:
        head = r["trace"][0]
        patches = [d for d in r["trace"][1:] if isinstance(d, dict)]
        pid = {d["id"]: d["patch"] for d in patches}
        per = defaultdict(list)
        for x in r["trace"]:
            if isinstance(x, list):
                per[x[ID]].append(x)
        placed, refinery = defaultdict(list), None
        for v in per.values():
            first, kind = v[0], KIND.get(v[0][TYPE])
            done = next((x[FRAME] for x in v if x[DONE]), None)
            if first[FRAME] > 0 and done is not None:
                extra[kind if kind in ACTION else "unit"][done - first[FRAME] - UNITS[kind]["time"]] += 1
                refinery = done if kind == "assimilator" else refinery
            if kind in ACTION:
                placed[kind].append((first[FRAME], (first[X], first[Y])))
        for v in per.values():
            if KIND.get(v[0][TYPE]) == "probe":
                mark = len(trips)
                scan_worker(v, pid, trips, early, spawn_at)
                for t in trips[mark:]:
                    t["gas_on"] = refinery is not None and t["held"] > refinery if "held" in t else False
                scan_gas(v, refinery, gas)
        order, count = "", Counter()
        for a, asked in zip(r["seq"], r["frames"]):
            kind = next((k for k, n in ACTION.items() if n == a), None)
            if kind is None:
                continue
            spot = sorted(placed[kind])[count[kind]] if count[kind] < len(placed[kind]) else None
            count[kind] += 1
            if kind != "assimilator":                     # 가스 건물은 자리가 정해져 있고 다른 건물의 자리에 영향을 주지 않는다
                order += str(a)
            if spot is None:
                continue
            if kind != "assimilator":
                sites[order][spot[1]] += 1
            spots[kind][spot[1]] += 1
            for v in per.values():                        # 명령을 받은 일꾼은 명령 다음 프레임에 PlaceBuilding 을 시작한다
                hit = [y for x, y in zip(v, v[1:]) if y[ORDER] == PLACE and x[ORDER] != PLACE and y[FRAME] - 1 == asked]
                if hit and any(z[ORDER] == PLACE and asked < z[FRAME] <= spot[0] for z in v):
                    end = next((x for x, y in zip(v, v[1:]) if x[ORDER] == PLACE and y[ORDER] != PLACE and y[FRAME] > asked), None)
                    place["gas" if kind == "assimilator" else "other"].append((dist((hit[0][X], hit[0][Y]), spot[1]), spot[0] - asked, spot[1]))
                    if kind == "assimilator" and end:
                        gas["left_at"].append((end[X], end[Y]))
        made = sorted(v[0][FRAME] for v in per.values() if KIND.get(v[0][TYPE]) in ("zealot", "dragoon"))
        asked = [f for a, f in zip(r["seq"], r["frames"]) if a in (3, 7)]
        if len(asked) > 1:                                # 마지막 명령의 응답은 완성 때 오므로 두 기 이상일 때만 잰다
            latency[made[0] - asked[0]] += 1

    n = len(patches)
    ways = Ways(trips, n)
    gx, gy = max(spots["assimilator"], key=spots["assimilator"].get)
    common = lambda c: list(c.most_common(1)[0][0])  # noqa: E731
    walk = line_fit(place["other"])
    late = defaultdict(list)
    for d, t, spot in place["other"]:
        late[f"{spot[0]},{spot[1]}"].append(t - walk[0] - walk[1] * d)
    more = {k: round(median(v), 1) for k, v in sorted(late.items()) if len(v) >= 3}
    return {
        "map": rows[0]["map"], "episodes": len(rows), "nexus": head["nexus"],
        "patches": [[d["x"], d["y"]] for d in patches], "distance": [d["distance"] for d in patches],
        "ways": ways.table(),                                # 덩이마다, 길마다 왕복 시간 (class Ways)
        "spawn": ways.after("spawn"),                        # 새 일꾼: 덩이마다 [완성 → 도착, 길]
        "bounce": [w[1] for w in ways.after("bounce")],      # 차 있던 덩이를 기다린 뒤의 길
        "early": round(mean(early), 2),                      # 덩이가 차 있는지는 도착보다 이만큼 먼저 본다
        "poll": 14,                                          # 차 있으면 이 간격으로 다시 본다 (lock 규칙: 엔진의 옆 덩이 이동을 되돌리는 주기)
        "spawn_at": common(spawn_at),
        "start": ways.start({t["x"] for t in trips if t["how"] == "start"}),
        "place": walk, "place_more": more,                    # 건설 일꾼: 명령 → 놓음 (거리의 일차식 + 자리별 차이)
         "back": line_fit(ways.back), "back_way": ways.returns(),   # 덩이마다 [지은 자리 x, y, 길, 걸린 시간]
        "gas": {"at": [gx, gy], "place": line_fit(place["gas"]), "left_at": [round(mean(c[i] for c in gas["left_at"]), 1) for i in (0, 1)],
                "leave": round(mean(gas["leave"]), 2),       # 완성 → 일꾼이 떠남
                "first": line_fit([(dist(xy, (gx, gy)), t) for xy, t in gas["first"]]),   # 떠남 → 도착
                "enter": round(mean(gas["enter"]), 2), "inside": round(mean(gas["inside"]), 2),
                "return": round(mean(gas["ret"]), 2), "go": round(mean(gas["go"]), 2)},
        "sites": all_sites(sites, site_rows),   # 지은 순서 → 마지막 건물의 자리
        "latency": only(latency, "명령 지연"), "unit_extra": only(extra["unit"], "유닛 추가 시간"),
        "building_extra": {k: only(extra[k], f"{k} 완성 연출 시간") for k in ACTION},
    }


class Ways:
    """일꾼이 덩이를 오가는 길. 길 = (서는 자리, 반납하는 자리). 같은 덩이라도 길에 따라 시간이 다르고, 한번 정해진 길은 대체로 이어진다."""

    def __init__(self, trips, n, least=25, most=24):
        self.trips, self.n = [t for t in trips if "drop" in t], n      # 반납까지 마친 왕복
        for t in self.trips:
            t["way"] = (*t["at"], *t["drop"])
        seen = Counter((t["patch"], t["way"]) for t in self.trips)
        self.ways = []
        for q in range(n):
            own = [(way, c) for (p, way), c in seen.most_common() if p == q]
            if not own:
                raise SystemExit(f"덩이 {q} 의 왕복 기록이 없다. record_sc1.py --fit 을 늘린다")
            self.ways.append([way for i, (way, c) in enumerate(own) if i == 0 or c >= least][:most])
        self.back = [(dist(t["from"], t["at"]), t["took"]) for t in self.trips if t["how"] == "back"]

    def index(self, p, way):
        return min(range(len(self.ways[p])), key=lambda i: sum((a - b) ** 2 for a, b in zip(self.ways[p][i], way)))

    def table(self):
        """덩이마다, 길마다 [서는 x, y, 채취, 반납, 되돌아오기, 다음 길, 반납하는 x, y]."""
        got = defaultdict(lambda: defaultdict(list))
        for t in self.trips:
            g = got[t["patch"], self.index(t["patch"], t["way"])]
            g["ret"].append(t["ret"])
            if "mine" in t:
                g["mine"].append(t["mine"])
            then = t.get("then")
            if then and "way" in then:
                g["go"].append(then["took"])
                if "mine" in t:
                    g["round"].append(t["mine"] + t["ret"] + then["took"])
                g["next"].append(self.index(t["patch"], then["way"]))
        out = []
        for p in range(self.n):
            out.append([])
            for i, way in enumerate(self.ways[p]):
                g = {f: got[p, i][f] or [v for (q, _), d in got.items() if q == p for v in d[f]] for f in ("mine", "ret", "go")}
                follow = Counter(got[p, i]["next"]).most_common(1)[0][0] if got[p, i]["next"] else 0
                whole = got[p, i]["round"]                # 한 바퀴의 중앙값에 맞춘다. 구간마다 평균을 내면 1~3프레임씩 짧아져 쌓인다
                k = mean(whole) / sum(mean(g[f]) for f in g) if len(whole) >= 5 else 1.0
                out[p].append([*way[:2], *(round(mean(g[f]) * k, 2) for f in ("mine", "ret", "go")), follow, *way[2:]])
            # 가스를 캐는 동안: 가스 일꾼의 길과 겹치는 덩이는 가끔 먼 길로 밀려나 돌아오지 않는다. 그 동안의 평균 한 바퀴를 마지막 줄에 둔다
            g = defaultdict(list)
            for t in self.trips:
                if t["patch"] == p and t["gas_on"] and "mine" in t and "way" in t.get("then", {}):
                    for f, v in (("mine", t["mine"]), ("ret", t["ret"]), ("go", t["then"]["took"])):
                        g[f].append(v)
            base = self.usual(p, [t for t in self.trips if t["patch"] == p and t["gas_on"]])
            row = out[p][base]
            out[p].append([*row[:2], *(round(mean(g[f]), 2) for f in ("mine", "ret", "go")), len(self.ways[p]), *row[6:]] if len(g["go"]) >= 25 else row)
        return out

    def usual(self, p, trips):
        return Counter(self.index(p, t["way"]) for t in trips).most_common(1)[0][0] if trips else 0

    def returns(self):
        """건설을 마치고 돌아온 뒤의 길: 덩이마다 [지은 자리 x, y, 길, 걸린 시간]. 어느 쪽에서 오느냐로 갈린다."""
        out = []
        for p in range(self.n):
            groups = defaultdict(list)
            for t in self.trips:
                if t["patch"] == p and t["how"] == "back":
                    groups[tuple(32 * round(c / 32) for c in t["from"])].append(t)
            out.append([[*xy, self.usual(p, v), round(median(t["took"] for t in v), 1)] for xy, v in sorted(groups.items())])
        return out

    def after(self, how):
        """덩이마다 [도착까지 걸린 시간, 길]."""
        out = []
        for p in range(self.n):
            t = [t for t in self.trips if t["patch"] == p and t["how"] == how]
            took = [x["took"] for x in t if x["took"] is not None]
            out.append([round(mean(took), 2) if took else None, self.usual(p, t)])
        return out

    def start(self, xs):
        """시작 일꾼: [덩이, 도착 프레임, 처음 x, 길, 첫 미네랄을 반납한 프레임]."""
        out = []
        for x in sorted(xs):
            t = [t for t in self.trips if t["how"] == "start" and t["x"] == x]
            p = only(Counter(k["patch"] for k in t), "시작 일꾼의 첫 덩이")
            out.append([p, round(mean(k["took"] for k in t), 1), x, self.usual(p, t), round(mean(k["held"] + k["ret"] for k in t), 1)])
        return out


def scan_worker(v, pid, trips, early, spawn_at):
    """한 일꾼의 기록을 왕복으로 나눈다. how: 어디서 왔나 (start, spawn, back 건설 뒤, go 반납 뒤, bounce 기다린 뒤)."""
    since = ("start", 0, None) if v[0][FRAME] == 0 else None
    mine, bounced, now, last = [], False, None, None
    for a, b in zip(v, v[1:]):
        p, q = pid.get(b[TARGET]), pid.get(a[TARGET])
        if b[DONE] and not a[DONE]:
            since = ("spawn", b[FRAME], None)
            spawn_at[(b[X], b[Y])] += 1
        if a[ORDER] == PLACE and b[ORDER] != PLACE:
            since = ("back", a[FRAME], (a[X], a[Y]))
        if b[ORDER] in (PLACE, GAS_WAIT):
            since = now = last = None
        if b[ORDER] == MOVE and a[ORDER] == MOVE and q is not None and p is not None and p != q:
            if not bounced and since and since[0] == "go" and last and last["patch"] == q:
                last["bounce"] = b[FRAME] - since[1]
            bounced = True
        if b[ORDER] == WAIT and p is not None:
            at = (b[X], b[Y])
            if since:
                now = {"patch": p, "at": at, "how": "bounce" if bounced else since[0], "took": None if bounced else b[FRAME] - since[1], "from": since[2]}
                if since[0] == "start":
                    now["x"] = v[0][X]
                if since[0] == "go" and not bounced and last and last["patch"] == p:
                    last["then"] = now
                mine.append(now)
                now["began"] = b[FRAME]
            since, bounced = None, False
        if a[ORDER] == WAIT and b[FRAME] - a[FRAME] > 1 and now:
            now["began"] = None                           # 덩이가 비기를 기다린 판은 채취 시간에서 뺀다
        if b[CARRY] == 1 and not a[CARRY] and now:
            if now["began"] is not None:
                now["mine"] = b[FRAME] - now["began"]
            now["held"] = b[FRAME]
        if a[CARRY] == 1 and not b[CARRY] and p is not None:
            if now and "held" in now and now["patch"] == p:
                now["ret"], now["drop"] = b[FRAME] - now["held"], (b[X], b[Y])
            last, now = now, None
            since, bounced = ("go", b[FRAME], None), False
    # 차 있는 것을 본 때와 도착한 때의 차이: 같은 길의 왕복끼리 비교한다
    usual, key = defaultdict(list), lambda t: (t["patch"], t["at"], t.get("drop"))
    for t in mine:
        if "then" in t:
            usual[key(t)].append(t["then"]["took"])
    early += [mean(usual[key(t)]) - t["bounce"] for t in mine if "bounce" in t and usual[key(t)]]
    trips += mine


def scan_gas(v, done, gas):
    i = next((i for i, x in enumerate(v) if x[ORDER] == GAS_WAIT), None)
    if i is None or done is None:
        return
    j = next((j for j in range(i, 0, -1) if v[j][ORDER] != v[i][ORDER] and v[j - 1][ORDER] in (MOVE, WAIT, 87, 150, 81) and v[j][FRAME] <= v[i][FRAME]
              and v[j - 1][TARGET] != v[j][TARGET] and v[j][ORDER] == 79), i)
    lead = v[j]                                           # MoveToGas(79/81) 로 바뀐 순간
    if not any(x[CARRY] for x in v if done <= x[FRAME] <= lead[FRAME]):
        gas["leave"].append(lead[FRAME] - done)
    gas["first"].append(((lead[X], lead[Y]), v[i][FRAME] - lead[FRAME]))
    arrived = entered = out = back = None
    for a, b in zip(v[i - 1:], v[i:]):
        f = b[FRAME]
        if b[ORDER] == GAS_WAIT and a[ORDER] != GAS_WAIT:
            if back is not None:
                gas["go"].append(f - back)
            arrived = f
        if b[ORDER] == GAS_IN and a[ORDER] != GAS_IN:
            if arrived is not None and f - arrived <= 5:
                gas["enter"].append(f - arrived)
            entered = f
        if b[CARRY] == 2 and a[CARRY] != 2:
            if entered is not None:
                gas["inside"].append(f - entered)
            out = f
        if a[CARRY] == 2 and b[CARRY] != 2:
            if out is not None:
                gas["ret"].append(f - out)
            back = f


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("records", type=Path)
    args = ap.parse_args()
    rows = [json.loads(x) for x in args.records.read_text(encoding="utf-8").splitlines()]
    fit = [r for r in rows if r["set"] == "fit" and r["end"] is not None]
    if len({r["map"] for r in fit}) != 1:
        raise SystemExit("맵이 섞여 있거나 fit 판이 없다")
    prof = {**calibrate(fit, [r for r in rows if r["set"] == "site"]), "gateway_room": gateway_room([r for r in rows if r["set"] == "room"])}
    out = profile_path(prof["map"])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(prof, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(out)
    print(json.dumps(prof, ensure_ascii=False))


if __name__ == "__main__":
    main()
