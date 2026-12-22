"""OpenBW 로 명령열을 돌려 유닛 단위 기록을 모은다. calibrate_sc1.py 와 비교 시험이 읽는다.

    python -X utf8 bridge/tools/record_sc1.py --map "(2)Astral Balance.scm" --out build-openbw/records/astral.jsonl

한 줄 = 한 판: {"map", "set": "fit"|"check"|"room"|"site", "target", "dragoons", "seq", "frames", "end", "trace": [...]}.
명령열은 고정된 난수로 만든다. fit 은 이동 시간 자료를 만드는 데만, check 는 정확도를 재는 데만 쓴다. 겹치는 명령열은 없다.
"""
import argparse
import json
import random
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "bridge"))
from env import make_env, run_sequence  # noqa: E402
from sc1_config import map_name  # noqa: E402

UNITS = json.loads((ROOT / "bridge" / "data" / "sc1_units.json").read_text(encoding="utf-8"))["units"]


def make_sequences(count, seed):
    """실행 가능한 명령열. 질럿 0~5, 드라군 0~3, 일꾼 0~14, 게이트 1~4. 순서도 섞는다. (질럿, 드라군, 명령열)의 목록."""
    rng, out, seen = random.Random(seed), [], set()
    while len(out) < count:
        z, d = (rng.randint(1, 5), 0) if rng.random() < 0.4 else (rng.randint(0, 3), rng.randint(1, 3))
        left = {0: rng.randint(0, 14), 1: 0, 2: rng.randint(1, min(4, z + d + 1)), 3: z, 5: int(d > 0), 6: int(d > 0), 7: d}
        seq, cap, used = [], 9, 4
        while left[3] + left[7] > 0:
            need = {0: 1, 3: 2, 7: 2}
            can = [a for a in (0, 2, 3, 5, 6, 7) if left[a] > 0 and used + need.get(a, 0) <= cap]
            can = [a for a in can if not (a == 2 and 1 not in seq or a in (3, 6) and 2 not in seq or a == 7 and not (5 in seq and 6 in seq))]
            short = used + left[0] + 2 * (left[3] + left[7]) > cap
            if not can or short and (1 not in seq and rng.random() < 0.3 or cap - used <= 2 or rng.random() < 0.08):
                a = 1
            else:
                a = rng.choices(can, [{0: 6, 2: 3, 3: 2, 5: 2, 6: 3, 7: 2}[x] for x in can])[0]
            seq.append(a)
            if a == 1:
                cap += 8
            else:
                left[a] -= 1
                used += need.get(a, 0)
        if tuple(seq) not in seen and len(seq) <= 36:
            seen.add(tuple(seq))
            out.append((z, d, seq))
    return out


def record(jobs, map_, seed=None):
    rows = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        path = Path(d) / "trace.jsonl"
        with make_env("sc1-openbw", map=map_, seed=seed, trace=str(path)) as env:
            for kind, zealots, dragoons, seq in jobs:
                end, obs = run_sequence(env, zealots, seq, dragoons=dragoons)
                target = zealots
                if end is None:
                    rows.append({"map": env.info["map"], "set": kind, "target": target, "dragoons": dragoons, "seq": seq, "end": None, "error": obs[-1].error})
                    continue
                trace = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
                rows.append({"map": env.info["map"], "set": kind, "target": target, "dragoons": dragoons, "seq": seq,
                             "frames": [o.frame for o in obs[1:]], "end": end, "trace": trace})
    return rows


def room_sequences(most=7, gates=16):
    """게이트를 더 놓을 자리가 없을 때까지 짓는 명령열. 파일런을 먼저 지을 때와 게이트 사이에 지을 때 들어가는 수가 다르다."""
    return [(p, [0, 0] + [1] * p + [2] * gates) for p in range(1, most + 1)] \
        + [(p, [0, 0, 1, 2, 2, 2] + [1] * (p - 1) + [2] * gates) for p in range(2, most + 1)]


def record_room(jobs, map_, seed=None):
    rows = []
    with make_env("sc1-openbw", map=map_, seed=seed) as env:
        for pylons, seq in jobs:
            _, obs = run_sequence(env, 5, seq)
            rows.append({"map": env.info["map"], "set": "room", "pylons": pylons, "seq": seq, "error": obs[-1].error,
                         "gates": sum(1 for a, o in zip(seq, obs[1:]) if a == 2 and o.accepted)})
    return rows


def site_orders(pylons=4, gates=5, cores=1, room=(4, 7, 9, 12)):
    """파일런·게이트·코어를 짓는 순서 전부. 앞부분이 같은 짧은 순서는 이 안에 들어 있다. room: 파일런 수별로 들어가는 건물 수."""
    out = []

    def grow(order, left):
        if not any(left.values()):
            out.append(order)
            return
        for a, n in left.items():
            if not n or a != 1 and not order or a == 6 and 2 not in order:
                continue
            if a != 1 and len(order) - order.count(1) >= room[min(order.count(1), len(room)) - 1]:
                continue
            grow(order + [a], {**left, a: n - 1})

    grow([], {1: pylons, 2: gates, 6: cores})
    return out


def site_sequence(order):
    """건물 하나마다 일꾼을 하나씩 뽑고, 마지막에 질럿 하나로 판을 끝낸다."""
    seq, used, cap = [0, 0], 6, 9
    for a in order:
        seq.append(a)
        cap += 8 * (a == 1)
        if used + 3 <= cap:
            seq.append(0)
            used += 1
    return seq + [3]


def record_sites(orders, map_, seed=None):
    """순서마다 건물이 실제로 놓인 자리. 유닛 기록은 커서 자리만 남긴다."""
    rows = []
    kinds = {UNITS[k]["id"]: a for k, a in (("pylon", 1), ("gateway", 2), ("core", 6))}
    for r in record([("site", 1, 0, site_sequence(o)) for o in orders], map_, seed):
        if r["end"] is not None:
            placed, seen, order, r["sites"] = {1: [], 2: [], 6: []}, set(), "", []
            for x in r.pop("trace"):                      # [프레임, 유닛 번호, 종류, ..., x, y]. 처음 보일 때가 놓인 때다
                if isinstance(x, list) and x[2] in kinds and x[1] not in seen:
                    seen.add(x[1])
                    placed[kinds[x[2]]].append(x[-2:])
            for a in (a for a in r["seq"] if a in placed):
                order += str(a)
                r["sites"].append([order, *placed[a].pop(0)])
        rows.append(r)
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--map", help="기본 " + map_name())
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--fit", type=int, default=240)
    ap.add_argument("--check", type=int, default=120)
    ap.add_argument("--seq-seed", type=int, default=20261222, help="명령열을 만드는 난수. 새 검증 판을 만들 때 바꾼다")
    ap.add_argument("--jobs", type=int, default=6, help="동시에 띄울 게임 수")
    args = ap.parse_args()
    seqs = make_sequences(args.fit + args.check, args.seq_seed)
    jobs = [("fit" if i < args.fit else "check", z, d, s) for i, (z, d, s) in enumerate(seqs)]
    with ThreadPoolExecutor(args.jobs) as ex:
        rows = [r for part in ex.map(lambda k: record(jobs[k::args.jobs], args.map), range(args.jobs)) for r in part]
        if args.fit:
            rows += [r for part in ex.map(lambda k: record_room(room_sequences()[k::args.jobs], args.map), range(args.jobs)) for r in part]
            orders = site_orders()
            rows += [r for part in ex.map(lambda k: record_sites(orders[k::args.jobs], args.map), range(args.jobs)) for r in part]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    bad = [r for r in rows if r["set"] != "room" and r["end"] is None]
    print(f"{args.out}: {len(rows)}판, 끝나지 않은 판 {len(bad)}")
    for r in bad[:5]:
        print("  ", r["seq"], r["error"])


if __name__ == "__main__":
    main()
