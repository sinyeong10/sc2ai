"""학습에서 나온 모든 명령열을 시뮬레이터에서 다시 돌려, 명령마다의 상태와 완성 시각을 파일로 쓴다.

    .venv/Scripts/python.exe -X utf8 rl/dataset.py --name main

→ rl/runs/<이름>/dataset/<목표>.jsonl.gz   한 줄 = 한 판. 같은 목표의 같은 명령열은 한 번만 적는다. OpenBW 판(openbw.jsonl)과 형식이 같다.
"""
import argparse
import gzip
import json
import multiprocessing as mp
import time

from buildenv import HERE_RUNS, goal_name


def replay(a):
    from games import make_env, one
    goal, seqs = a
    with make_env("sc1-python") as env:
        return "".join(json.dumps(one(env, "sc1-python", goal, s, None), ensure_ascii=False, separators=(",", ":")) + "\n" for s in seqs)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", default="main")
    ap.add_argument("--jobs", type=int, default=7)
    a = ap.parse_args()
    from games import groups
    base, t = HERE_RUNS / a.name, time.time()
    (base / "dataset").mkdir(exist_ok=True)
    pool = {}
    for p in sorted((base / "jobs").glob("*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        pool.setdefault(tuple(r["goal"]), {}).update((s, e) for s, e in r["seen"])
    with mp.Pool(a.jobs) as workers:
        for goal, seen in pool.items():
            seqs = [tuple(map(int, s)) for s in sorted(seen)]
            path = base / "dataset" / f"{goal_name(*goal)}.jsonl.gz"
            with gzip.open(path, "wt", encoding="utf-8", compresslevel=5) as f:
                for part in workers.imap(replay, ((goal, g) for g in groups(seqs, 500))):
                    f.write(part)
            print(f"[{time.time() - t:.0f}s] {goal_name(*goal)}: {len(seqs)}판, 완성 {sum(e is not None for e in seen.values())} → {path.name} {path.stat().st_size / 1e6:.1f}MB", flush=True)


if __name__ == "__main__":
    main()
