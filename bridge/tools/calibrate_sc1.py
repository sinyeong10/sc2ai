"""OpenBW 기록에서 맵별 이동 시간 자료를 만든다. sc1_engine_sim.py 가 읽는다.

    python -X utf8 bridge/tools/record_sc1.py    --map "(2)Astral Balance.scm" --out build-openbw/records/astral.jsonl
    python -X utf8 bridge/tools/calibrate_sc1.py build-openbw/records/astral.jsonl

"set" 이 "fit" 인 판만 쓴다. "check" 판은 정확도 확인용이라 읽지 않는다.
엔진 소스에 있는 값(채취 75프레임, 1회 8미네랄, 생산 시간)은 여기서 재지 않는다. 재는 것은 맵에 달린 이동 시간과,
소스에 숫자로 적혀 있지 않은 연출 시간이다.
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "bridge"))
from sc1_config import profile_path  # noqa: E402

UNITS = json.loads((ROOT / "bridge" / "data" / "sc1_units.json").read_text(encoding="utf-8"))["units"]
PROBE, ZEALOT, PYLON, GATEWAY = (UNITS[k]["id"] for k in ("probe", "zealot", "pylon", "gateway"))
MOVE, WAIT, RETURN, PLACE = 85, 86, 90, 30     # BWAPI Orders: MoveToMinerals, WaitForMinerals, ReturnMinerals, PlaceBuilding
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


def calibrate(rows):
    go, mine, ret, spawn = (defaultdict(list) for _ in range(4))
    stand, drop, hop = defaultdict(list), defaultdict(list), defaultdict(list)
    tiles, start = defaultdict(Counter), defaultdict(list)
    place, back_raw, latency, extra = [], [], Counter(), defaultdict(Counter)
    spawn_at = Counter()
    for r in rows:
        head = r["trace"][0]
        patches = [d for d in r["trace"][1:] if isinstance(d, dict)]
        pid = {d["id"]: d["patch"] for d in patches}
        per = defaultdict(list)
        for x in r["trace"]:
            if isinstance(x, list):
                per[x[ID]].append(x)
        placed = {PYLON: [], GATEWAY: []}
        for v in per.values():
            first, kind = v[0], v[0][TYPE]
            done = next((x[FRAME] for x in v if x[DONE]), None)
            if first[FRAME] > 0 and done is not None and kind in (PROBE, ZEALOT, PYLON, GATEWAY):
                name = {PROBE: "probe", ZEALOT: "zealot", PYLON: "pylon", GATEWAY: "gateway"}[kind]
                extra["unit" if kind in (PROBE, ZEALOT) else "building"][done - first[FRAME] - UNITS[name]["time"]] += 1
            if kind in placed:
                placed[kind].append((first[FRAME], (first[X], first[Y])))
            if kind == PROBE:
                scan_worker(v, pid, go, mine, ret, spawn, stand, drop, hop, start, back_raw, spawn_at)
        for a, kind, tag in ((1, PYLON, "pylon"), (2, GATEWAY, "gateway")):
            asked = [f for x, f in zip(r["seq"], r["frames"]) if x == a]
            spots = sorted(placed[kind])
            for i, (_, xy) in enumerate(spots):
                tiles[f"{tag}{i}"][xy] += 1
            # 명령을 받은 일꾼이 누구였는지는 기록의 PlaceBuilding 시작(명령 다음 프레임)으로 안다
            for v in per.values():
                for x, y in zip(v, v[1:]):
                    if y[ORDER] == PLACE and x[ORDER] != PLACE and y[FRAME] - 1 in asked:
                        hit = next((s for s in spots if any(z[ORDER] == PLACE and z[FRAME] >= s[0] - 2 and dist((z[X], z[Y]), s[1]) < 120
                                                            for z in v if y[FRAME] <= z[FRAME] <= s[0] + 1)), None)
                        if hit:
                            place.append((dist((y[X], y[Y]), hit[1]), hit[0] - (y[FRAME] - 1)))
        zealots = sorted((v[0][FRAME] for v in per.values() if v[0][TYPE] == ZEALOT))
        first_z = next(f for a, f in zip(r["seq"], r["frames"]) if a == 3) if r["target"] > 1 else None
        if first_z is not None:
            latency[zealots[0] - first_z] += 1

    n = len(patches)
    at = [[round(mean(c[i] for c in stand[p]), 1) for i in (0, 1)] for p in range(n)]
    back = [(dist(xy, at[p]), t) for xy, p, t in back_raw]
    hops = line_fit([(dist(at[a], at[b]), t) for (a, b), v in hop.items() for t in v])
    tile = lambda k: Counter(tiles[k]).most_common(1)[0][0]  # noqa: E731
    count = lambda tag: len([k for k in tiles if k.startswith(tag)])  # noqa: E731
    nt, et = head["nexus_tile"], head["enemy_tile"]
    sign = [(e > t) - (e < t) for e, t in zip(et, nt)]
    pylon0 = tile("pylon0")
    avg = lambda d, p, what: round(mean(d[p]), 2) if d[p] else missing(what, p)  # noqa: E731
    return {
        "map": rows[0]["map"], "episodes": len(rows), "nexus": head["nexus"],
        "patches": [[d["x"], d["y"]] for d in patches],
        "go": [avg(go, p, "이동") for p in range(n)],            # 반납 → 덩이 도착
        "mine": [avg(mine, p, "채취") for p in range(n)],        # 도착 → 미네랄을 듦 (엔진의 75프레임 + 도는 시간)
        "return": [avg(ret, p, "반납") for p in range(n)],       # 듦 → 반납
        "spawn": [avg(spawn, p, "새 일꾼") for p in range(n)],   # 완성 → 첫 덩이 도착
        "spawn_at": list(spawn_at.most_common(1)[0][0]),
        "stand": at, "drop": [[round(mean(c[i] for c in drop[p]), 1) for i in (0, 1)] for p in range(n)],
        "hop": [[round(mean(hop[a, b]), 1) if len(hop[a, b]) >= 5 else round(hops[0] + hops[1] * dist(at[a], at[b]), 1)
                 for b in range(n)] for a in range(n)],          # 차 있는 덩이 a → 빈 덩이 b
        "start": sorted([only(Counter(p for p, _ in v), "시작 일꾼의 첫 덩이"), round(mean(t for _, t in v), 1), x] for x, v in start.items()),
        "place": line_fit(place), "back": line_fit(back),        # 건설 일꾼: 명령 → 놓음, 놓음 → 덩이 도착 (거리의 일차식)
        "pylon_at": [tile(f"pylon{i}") for i in range(count("pylon"))],
        "gateway_at": [tile(f"gateway{i}") for i in range(count("gateway"))],
        "pylon_anchor": [[(nt[i] + sign[i] * d) * 32 for i in (0, 1)] for d in (5, 7)],  # 실행기가 일꾼을 고르는 기준점
        "gateway_anchor": [pylon0[0] - 32, pylon0[1] - 32],
        "latency": only(latency, "명령 지연"), "unit_extra": only(extra["unit"], "유닛 추가 시간"),
        "building_extra": only(extra["building"], "건물 완성 연출 시간"),
    }


def missing(what, p):
    raise SystemExit(f"덩이 {p} 의 {what} 기록이 없다. record_sc1.py --fit 을 늘린다")


def scan_worker(v, pid, go, mine, ret, spawn, stand, drop, hop, start, back_raw, spawn_at):
    if v[0][FRAME] == 0:
        i = next((i for i, x in enumerate(v) if x[ORDER] == WAIT), None)
        if i is not None:
            start[v[0][X]].append((pid[v[i][TARGET]], v[i][FRAME]))
    left = came = None    # 마지막으로 반납한 프레임, 건설을 마친 (프레임, 자리)
    took = None
    arrived = None
    fresh = None
    for a, b in zip(v, v[1:]):
        p = pid.get(b[TARGET])
        if b[DONE] and not a[DONE]:
            fresh = b[FRAME]
            spawn_at[(b[X], b[Y])] += 1
        if a[ORDER] == PLACE and b[ORDER] != PLACE:
            came, left, fresh = (a[FRAME], (a[X], a[Y])), None, None
        if b[ORDER] == MOVE and a[ORDER] == MOVE and pid.get(a[TARGET]) is not None and p is not None and a[TARGET] != b[TARGET]:
            left = fresh = came = None
            arrived = (pid[a[TARGET]], b[FRAME])
            continue
        if b[ORDER] == WAIT and p is not None:
            if left is not None and left[1] == p:
                go[p].append(b[FRAME] - left[0])
            elif fresh is not None:
                spawn[p].append(b[FRAME] - fresh)
            elif came is not None:
                back_raw.append((came[1], p, b[FRAME] - came[0]))
            elif arrived is not None:
                hop[arrived[0], p].append(b[FRAME] - arrived[1])
            took = (b[FRAME], p)
            stand[p].append((b[X], b[Y]))
            left = fresh = came = arrived = None
        if a[ORDER] == WAIT and b[FRAME] - a[FRAME] > 1:
            took = None                                   # 덩이가 비기를 기다린 판은 채취 시간에서 뺀다
        if b[CARRY] and not a[CARRY]:
            if took:
                mine[took[1]].append(b[FRAME] - took[0])
            carried = b[FRAME]
        if a[CARRY] and not b[CARRY] and p is not None:
            ret[p].append(b[FRAME] - carried)
            drop[p].append((b[X], b[Y]))
            left = (b[FRAME], p)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("records", type=Path)
    args = ap.parse_args()
    rows = [json.loads(x) for x in args.records.read_text(encoding="utf-8").splitlines()]
    fit = [r for r in rows if r["set"] == "fit" and r["end"] is not None]
    if len({r["map"] for r in fit}) != 1:
        raise SystemExit("맵이 섞여 있거나 fit 판이 없다")
    prof = {**calibrate(fit), "gateway_room": gateway_room([r for r in rows if r["set"] == "room"])}
    out = profile_path(prof["map"])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(prof, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(out)
    print(json.dumps(prof, ensure_ascii=False))


if __name__ == "__main__":
    main()
