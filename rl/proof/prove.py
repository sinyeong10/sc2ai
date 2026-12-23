"""최고 기록보다 빠른 명령열이 하나도 없음을 확인한다. 방법과 전제는 docs/스타1-최적증명.md 에 있다.

    python -X utf8 rl/proof/prove.py z1 z2 d1            # 목표마다, 시드마다 증명을 시도한다
    python -X utf8 rl/proof/prove.py --audit             # 하한이 실제 기록보다 늦은 곳이 있는지 점검한다

g++ 가 PATH 에 있어야 한다. 실행 파일과 돌린 판은 rl/runs/proof/ 에 쌓이고(커밋하지 않는다), 결과는 rl/results/proof.json 에 남는다.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path[:0] = [str(ROOT / "rl"), str(ROOT / "bridge")]
from buildenv import MAX_GATES, MAX_PYLONS, MAX_WORKERS, parse_goal  # noqa: E402
from env import make_env  # noqa: E402
from sc1_config import map_name  # noqa: E402

WORK = ROOT / "rl" / "runs" / "proof"
RESULT = ROOT / "rl" / "results" / "proof.json"
RECORDS = ROOT / "build-openbw" / "records"
PROBE, BUILDINGS = 64, {156: 1, 160: 2, 157: 5, 164: 6}
RESET_PHASE = 9          # 명령 타이머가 다시 매겨지는 프레임: 150 으로 나눈 나머지
SEEDS = (12345, 1, 2)
HORIZON = 7500           # search.cpp 는 이 프레임까지만 계산한다 (H - 1500). 최고 기록이 이보다 늦으면 증명할 수 없다


def compile_(name, flags):
    src, exe = HERE / f"{name}.cpp", WORK / f"{name}.exe"
    if not exe.exists() or exe.stat().st_mtime < src.stat().st_mtime:
        WORK.mkdir(parents=True, exist_ok=True)
        subprocess.run(["g++", "-std=c++17", "-static", *flags, str(src), "-o", str(exe)], check=True)
    return exe


def facts():
    """엔진에서 읽은 상수를 탐색 프로그램의 첫 줄로 만든다."""
    out = WORK / "facts.json"
    exe = compile_("facts", ["-O1", "-w", "-include", "cstdint", "-I", str(ROOT / "third_party" / "openbw")])
    if not out.exists() or out.stat().st_mtime < exe.stat().st_mtime:
        game = ROOT / "StarCraft"
        maps = [p for p in game.rglob("*.sc[mx]") if p.name == map_name()]
        text = subprocess.run([str(exe), f"{game.as_posix()}/", maps[0].as_posix(), "320", "2672"], check=True, capture_output=True, text=True).stdout
        out.write_text(text, encoding="utf-8")
    f = json.loads(out.read_text(encoding="utf-8"))
    f["patch_at"] = {(p["x"], p["y"]): p["border"] for p in f["patches"]}
    return f


def header(f, patches):
    """patches: 실행기가 매긴 순서대로 (x, y)"""
    n = [f["top_speed"], f["acceleration"], f["direction_norm"], RESET_PHASE, *f["nexus"], *f["refinery"]]
    for p in patches:
        n += f["patch_at"][p]
    n += [f["train"][k] for k in ("64", "65", "66")]
    n += [f["build"][k] - 1 for k in ("156", "160", "157", "164")]   # 놓인 프레임에 건물이 이미 한 번 처리됐을 수 있어 1 을 뺀다
    return " ".join(map(str, n))


def decode(line):
    """encode 의 반대: (명령열, 명령 시각, 미네랄 반납, 가스 반납, 건물, 일꾼마다의 사건)"""
    seq, *n = line.split(" ")
    n, i = list(map(int, n)), 1

    def take(width=1):
        nonlocal i
        size = n[i] * width
        i += 1 + size
        return n[i - size:i]

    frames, minerals, gas, built, workers = take(), take(), take(), take(2), []
    i += 1
    while i < len(n):
        done = n[i]
        i += 2
        ev = take(6)
        workers.append((done, [tuple(ev[j:j + 6]) for j in range(0, len(ev), 6)]))
    return seq, frames, minerals, gas, list(zip(built[::2], built[1::2])), workers


def prefix_conflicts(lines):
    """앞부분이 같은 두 판은 다음 명령이 나가기 전까지 완전히 같아야 한다. (견준 쌍, 다른 쌍)을 돌려준다."""
    first, pairs, bad = {}, 0, []

    def until(g, t):
        seq, frames, minerals, gas, built, workers = g
        return ([x for x in frames if x < t], [x for x in minerals if x < t], [x for x in gas if x < t], [b for b in built if b[1] < t],
                sorted([e for e in ev if e[0] < t] for done, ev in workers if done < t))

    for g in map(decode, lines):
        for k in range(len(g[1])):
            h = first.setdefault(g[0][:k], g)
            if h is not g:
                pairs += 1
                t = min(g[1][k], h[1][k])
                if until(g, t) != until(h, t):
                    bad.append((g[0], h[0], k))
    return pairs, bad


def patches_of(trace):
    return tuple((x["x"], x["y"]) for x in sorted((x for x in trace if isinstance(x, dict) and "patch" in x), key=lambda x: x["patch"]))


def encode(seq, frames, end, trace):
    """유닛 기록에서 탐색에 필요한 것만 뽑아 한 줄로 만든다."""
    rank = {x["id"]: x["patch"] for x in trace if isinstance(x, dict) and "patch" in x}
    minerals, gas, built, seen, workers, carry = [], [], [], set(), {}, {}
    for x in trace:
        if not isinstance(x, list):
            continue
        frame, unit, kind, done, order, target, c, px, py = x
        if kind in BUILDINGS and unit not in seen:
            seen.add(unit)
            built.append((BUILDINGS[kind], frame))
        if kind != PROBE or not done:
            continue
        if carry.get(unit) == 1 and c == 0:
            minerals.append(frame)
        if carry.get(unit) == 2 and c == 0:
            gas.append(frame)
        carry[unit] = c
        workers.setdefault(unit, []).append((frame, order, rank.get(target, -1), c, px, py))
    n = ["".join(map(str, seq)), end or -1, len(frames), *frames, len(minerals), *minerals, len(gas), *gas, len(built)]
    for b in built:
        n += b
    n.append(len(workers))
    for ev in workers.values():
        own = next((e[2] for e in ev if e[2] >= 0), -1)
        n += [ev[0][0], own, len(ev)]
        for e in ev:
            n += e
    return " ".join(map(str, n))


class Player:
    """OpenBW 를 여러 개 띄워 두고 명령열을 나란히 돌린다."""

    def __init__(self, goal, seed, jobs):
        self.goal, self.seed, self.jobs = goal, seed, jobs
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.envs = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        for env, _ in self.envs:
            env.close()
        self.dir.cleanup()

    def one(self, env, path, seq):
        """(명령열, 완성 프레임 또는 None, 오류, 마지막 프레임, 받아들여진 명령 수, 기록 줄, 덩이 순서)"""
        o, frames = env.reset(self.goal[0], dragoons=self.goal[1], seed=self.seed), []
        for a in map(int, seq):
            o = env.step(a)
            if not o.accepted:
                break
            frames.append(o.frame)
            if o.done:
                break
        text, given = path.read_text(encoding="utf-8"), len(frames)
        trace = [json.loads(x) for x in text[:text.rfind("\n")].split("\n")]
        if not o.end_frame:      # 끝나지 않은 판은 기록의 끝부분이 아직 파일에 없다. 기록이 있는 데까지만 쓴다
            frames = [t for t in frames if t < trace[-1][0]]
        return seq, o.end_frame, o.error, o.frame, given, encode(seq[:len(frames)], frames, o.end_frame, trace), patches_of(trace)

    def play(self, seqs):
        n = min(self.jobs, len(seqs))
        while len(self.envs) < n:
            path = Path(self.dir.name) / f"{len(self.envs)}.jsonl"
            # 자원이 느리게 모이는 판도 끝까지 본다
            self.envs.append((make_env("sc1-openbw", trace=str(path), no_change_frames=6000), path))
        left, lock, out = iter(seqs), threading.Lock(), []

        def work(k):
            while True:
                with lock:
                    seq = next(left, None)
                if seq is None:
                    return
                out.append(self.one(*self.envs[k], seq))

        with ThreadPoolExecutor(n) as ex:
            list(ex.map(work, range(n)))
        return out


def prove(name, seed, seconds, jobs, scratch=False, log=print, prefix="", first=()):
    with Player(parse_goal(name), seed, jobs) as player:
        return prove_with(player, name, seed, seconds, scratch, log, prefix, first)


def prove_with(player, name, seed, seconds, scratch, log, prefix="", first=()):
    """한 목표, 한 시드. 돌린 판을 파일에 쌓으므로 멈췄다가 이어서 할 수 있다.
    prefix 를 주면 그 명령열을 실행한 중간 상태에서의 증명이다. 처음 돌릴 명령열 first(prefix 로 시작하는 것)도 준다."""
    goal, t0 = parse_goal(name), time.time()
    exe, f = compile_("search", ["-O2"]), facts()
    path = WORK / f"{name}-{seed}{'-scratch' * scratch}{'-at-' * bool(prefix)}{prefix}.txt"
    lines, best, dead = [], (99999, None), []
    patches = None

    def add(rows):
        nonlocal best, patches
        with open(path, "a", encoding="utf-8", newline="\n") as fp:
            for row in rows:
                fp.write(json.dumps(row) + "\n")
                take(*row)

    def take(seq, end, error, frame, given, line, at):
        nonlocal best, patches
        patches = tuple(map(tuple, at))
        lines.append(line)
        if end:
            best = min(best, (end, seq))
        else:
            dead.append((seq[:given + 1], error, frame))

    if path.exists():
        for x in path.read_text(encoding="utf-8").splitlines():
            take(*json.loads(x))
    if prefix:
        have = {line.split(" ", 1)[0] for line in lines} | {p for p, _, _ in dead}
        fresh = [s for s in dict.fromkeys(first) if s not in have and not any(s.startswith(p) for p, _, _ in dead)]
        if fresh:
            add(player.play(fresh))
    elif not lines:
        slow = "0012" + "56" * (goal[1] > 0) + "3" * goal[0] + "7" * goal[1]
        slow = slow.replace("33", "313", 1) if sum(goal) > 2 else slow
        known = json.loads((ROOT / "rl" / "runs" / "main" / "verify.json").read_text(encoding="utf-8"))
        add(player.play([slow] if scratch else start_orders(known, name)))
    gates = max(min(MAX_GATES, sum(goal)), prefix.count("2"))
    state, left = "closed", 0
    while True:
        for p, error, frame in dead:      # 못 하는 명령이거나, 최고 기록이 지나도록 안 된 명령만 버릴 수 있다
            if frame < best[0] and any(w in (error or "minerals") for w in ("minerals", "waiting", "timeout")):
                raise RuntimeError(f"{name} {seed}: {p} 가 왜 멈췄는지 모른다: {error} ({frame})")
        if best[0] > HORIZON:
            state, out = "far", []
            break
        text = "\n".join([header(f, patches), f"{goal[0]} {goal[1]} {best[0]} {MAX_WORKERS - 4} {MAX_PYLONS} {gates}", *[f"P {prefix}"] * bool(prefix), *(f"X {p}" for p, _, _ in dead), *lines])
        out = subprocess.run([str(exe), "find"], input=text, capture_output=True, text=True, check=True).stdout.splitlines()
        leaves = sorted((int(x.split()[2]), x.split()[1]) for x in out if x.startswith("L "))
        left = len(leaves)
        log(f"{name} 시드 {seed}: {time.time() - t0:4.0f}초, 돌린 판 {len(lines)}, 최고 {best[0]}, 남은 후보 {left}, {out[-1]}", flush=True)
        if not leaves:
            break
        if time.time() - t0 > seconds:
            state = "open"
            break
        add(player.play(list(dict.fromkeys(q for _, q in leaves))[:400]))
    # 증명에 쓴 판에서도 하한이 실제보다 늦은 곳이 없어야 한다
    check = subprocess.run([str(exe), "audit"], input="\n".join([header(f, patches), "9 9 99999 25 6 7", *lines]), capture_output=True, text=True)
    if check.returncode:
        raise RuntimeError(f"{name} {seed}: 하한이 틀렸다\n{check.stdout}")
    pairs, bad = prefix_conflicts(lines)
    if bad:
        raise RuntimeError(f"{name} {seed}: 앞부분이 같은데 다르게 흐른 판이 있다: {bad[:3]}")
    return {"goal": name, "seed": seed, "state": state, "best": best[0], "seq": best[1], "games": len(lines), "left": left,
            "bound": min([best[0], HORIZON, *(int(x.split()[3]) for x in out if x.startswith("L "))])}     # 어떤 명령열도 이보다 빠를 수 없다


def start_orders(known, name):
    """지금까지 찾은 가장 빠른 명령열들. 여기서 시작하면 기준점과 기록이 처음부터 좋다."""
    v = known[name]
    return list(dict.fromkeys(["".join(map(str, v["best"])), *(q for q, _ in v["finalists"][:20])]))


def records(name, shard, shards):
    f, texts = facts(), {}
    with open(RECORDS / f"{name}.jsonl", encoding="utf-8") as fp:
        for i, line in enumerate(fp):
            if i % shards != shard:
                continue
            r = json.loads(line)
            if "trace" in r and r["end"]:
                texts.setdefault(patches_of(r["trace"]), []).append(encode(r["seq"], r["frames"], r["end"], r["trace"]))
    return [f"{header(f, p)}\n9 9 99999 25 6 7\n" + "\n".join(t) for p, t in texts.items()]


def audit(name, shard, shards):
    exe = compile_("search", ["-O2"])
    return [subprocess.run([str(exe), "audit"], input=t, capture_output=True, text=True, check=False).stdout for t in records(name, shard, shards)]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("goals", nargs="*")
    ap.add_argument("--seeds", type=int, nargs="+", default=SEEDS)
    ap.add_argument("--seconds", type=float, default=600, help="목표 하나, 시드 하나에 쓸 시간")
    ap.add_argument("--jobs", type=int, default=9, help="동시에 띄울 게임 수")
    ap.add_argument("--scratch", action="store_true", help="알려진 기록 없이 느린 명령열 하나에서 시작한다. 탐색이 스스로 같은 답을 찾는지 보는 시험이다")
    ap.add_argument("--audit", action="store_true")
    args = ap.parse_args()
    compile_("search", ["-O2"]), facts()
    if args.audit:
        with ThreadPoolExecutor(8) as ex:
            for r in ex.map(lambda a: audit(*a), [(n, k, 8) for n in ("fresh", "rl") for k in range(8)]):
                print("".join(r), end="")
        return
    for name in args.goals:
        with ThreadPoolExecutor(len(args.seeds)) as ex:     # 시드마다 게임을 나눠 띄운다
            got = list(ex.map(lambda s: prove(name, s, args.seconds, max(1, args.jobs // len(args.seeds)), args.scratch), args.seeds))
        if not args.scratch:
            old = json.loads(RESULT.read_text(encoding="utf-8")) if RESULT.exists() else []   # 다른 목표를 나란히 돌릴 수 있어 쓰기 직전에 읽는다
            done = {(r["goal"], r["seed"]): r for r in old + got}
            RESULT.write_text("[\n" + ",\n".join(json.dumps(done[k]) for k in sorted(done)) + "\n]\n", encoding="utf-8")


if __name__ == "__main__":
    main()
