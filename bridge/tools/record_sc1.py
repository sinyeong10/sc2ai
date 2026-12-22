"""OpenBW 로 명령열을 돌려 유닛 단위 기록을 모은다. calibrate_sc1.py 와 비교 시험이 읽는다.

    python -X utf8 bridge/tools/record_sc1.py --map "(2)Astral Balance.scm" --out build-openbw/records/astral.jsonl

한 줄 = 한 판: {"map", "set": "fit"|"check"|"room", "target", "seq", "frames", "end", "trace": [...]}.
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


def make_sequences(count, seed):
    """실행 가능한 명령열. 일꾼 0~12, 파일런 1~3, 게이트 1~4, 질럿 1~8. 순서도 섞는다."""
    rng, out, seen = random.Random(seed), [], set()
    while len(out) < count:
        target, workers, gates = rng.randint(1, 8), rng.randint(0, 12), rng.randint(1, 4)
        left = {0: workers, 2: gates, 3: target, 1: 0}
        seq, cap, used, pylons = [], 9, 4, 0
        while left[3] > 0:
            can = [a for a in (0, 2, 3) if left[a] > 0 and not (a == 2 and pylons == 0) and not (a == 3 and 2 not in seq)
                   and not (a == 0 and used + 1 > cap) and not (a == 3 and used + 2 > cap)]
            need = used + left[0] + 2 * left[3] > cap
            if need and (not can or pylons == 0 and rng.random() < 0.3 or cap - used <= 2 or rng.random() < 0.08):
                a = 1
            elif not can:
                a = 1
            else:
                a = rng.choices(can, [{0: 5, 2: 3, 3: 2}[x] for x in can])[0]
            seq.append(a)
            if a == 1:
                pylons += 1
                cap += 8
            else:
                left[a] -= 1
                used += {0: 1, 2: 0, 3: 2}[a]
        if tuple(seq) not in seen and len(seq) <= 32:
            seen.add(tuple(seq))
            out.append((target, seq))
    return out


def record(jobs, map_, seed=None):
    rows = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        path = Path(d) / "trace.jsonl"
        with make_env("sc1-openbw", map=map_, seed=seed, trace=str(path)) as env:
            for kind, target, seq in jobs:
                end, obs = run_sequence(env, target, seq)
                if end is None:
                    rows.append({"map": env.info["map"], "set": kind, "target": target, "seq": seq, "end": None, "error": obs[-1].error})
                    continue
                trace = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
                rows.append({"map": env.info["map"], "set": kind, "target": target, "seq": seq,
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


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--map", help="기본 " + map_name())
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--fit", type=int, default=120)
    ap.add_argument("--check", type=int, default=120)
    ap.add_argument("--seq-seed", type=int, default=20261222, help="명령열을 만드는 난수. 새 검증 판을 만들 때 바꾼다")
    ap.add_argument("--jobs", type=int, default=4, help="동시에 띄울 게임 수")
    args = ap.parse_args()
    seqs = make_sequences(args.fit + args.check, args.seq_seed)
    jobs = [("fit" if i < args.fit else "check", t, s) for i, (t, s) in enumerate(seqs)]
    with ThreadPoolExecutor(args.jobs) as ex:
        rows = [r for part in ex.map(lambda k: record(jobs[k::args.jobs], args.map), range(args.jobs)) for r in part]
        if args.fit:
            rows += [r for part in ex.map(lambda k: record_room(room_sequences()[k::args.jobs], args.map), range(args.jobs)) for r in part]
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
