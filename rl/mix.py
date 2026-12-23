"""여러 종류의 유닛을 함께 뽑는 목표: 기지 수마다 계획을 찾고(수식), 빠른 몇 개만 OpenBW 에서 재어(실측) 고른다.

    .venv/Scripts/python.exe -X utf8 rl/mix.py --out rl/results/mix.jsonl            # 아래의 모든 목표 (12코어에서 8분쯤)
    .venv/Scripts/python.exe -X utf8 rl/mix.py zealot=20+dragoon=30 --seconds 20     # 하나만

    .venv/Scripts/python.exe -X utf8 rl/mix.py --refine rl/results/mix.jsonl --seconds 20 --seeds 3 --out rl/results/mix_best.jsonl
        앞의 결과에서 빨랐던 기지 수 셋만 더 오래 찾고, 기지 수와 씨앗마다의 답을 모두 OpenBW 에서 잰다. 앞의 답도 함께 잰다

목표마다 재는 것: 예상이 가장 빠른 기지 수 셋에서 하나씩, 그리고 가장 빠른 기지 수에서 순서를 다듬기 전의 것 하나.
"""
import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import macro  # noqa: E402
from macro import ACTION, KOREAN, NAME  # noqa: E402

ONE = ["zealot=40", "dragoon=40", "high_templar=20", "dark_templar=20", "shuttle=10", "reaver=12", "observer=12", "scout=12", "corsair=20",
       "carrier=8", "arbiter=8", "archon=10", "dark_archon=8"]
MIXED = ["zealot=20+dragoon=30", "zealot=20+dragoon=15+high_templar=6", "zealot=24+archon=6", "dragoon=20+reaver=4+shuttle=2+observer=1",
         "dragoon=24+arbiter=3", "corsair=12+dark_templar=6", "dragoon=15+carrier=6", "zealot=20+scout=6", "zealot=10+dragoon=20+dark_archon=2+observer=2",
         "+".join(f"{NAME[a]}=1" for a in macro.UNITS)]


def parse(text):
    return {ACTION[k]: int(n) for k, n in (x.split("=") for x in text.split("+"))}


def korean(goal):
    return " + ".join(f"{KOREAN[NAME[k]]} {n}" for k, n in goal.items())


def picks(rows):
    """[(기지 수, search 의 결과)] 에서 OpenBW 로 보낼 (기지 수, 계획) 넷"""
    rows = sorted(((b, r) for b, r in rows if r), key=lambda y: y[1][0][0])
    out = [(b, r[0]) for b, r in rows[:3]]
    return out + [(b, r[1]) for b, r in rows[:1] if len(r) > 1]


def refined(rows, old):
    """--refine 에서 OpenBW 로 보낼 (기지 수, 계획)들: 기지 수와 씨앗마다 가장 빠른 것과 앞의 답. 같은 순서는 한 번만"""
    line = [(old["bases"], (old["predicted"], tuple(old["seq"]), old["policy"]))] + sorted(((b, r[0]) for b, r in rows if r), key=lambda y: y[1][0])
    return list({r[1]: (b, r) for b, r in reversed(line)}.values())[::-1]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("goals", nargs="*", default=ONE + MIXED)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--seconds", type=float, default=8, help="기지 수와 난수 씨앗마다의 탐색 시간")
    ap.add_argument("--seeds", type=int, default=2)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--refine", help="앞에서 --out 으로 쓴 파일")
    ap.add_argument("--out")
    a = ap.parse_args()
    old = {}
    if a.refine:
        lines = [json.loads(x) for x in Path(a.refine).read_text(encoding="utf-8").splitlines()]
        old = {r["goal"]: r for r in lines if r["start"] == a.start}
        a.goals = [g for g in a.goals if g in old]
    use = {g: sorted(int(b) for b in sorted(old[g]["by_bases"], key=old[g]["by_bases"].get)[:3]) if g in old else [1, 2, 3, 4, 5] for g in a.goals}
    first = 11 if a.refine else 0                      # 앞에서 쓴 씨앗과 겹치지 않게
    t0, goals = time.time(), [parse(g) for g in a.goals]
    jobs = [(g, b - 1, a.start, a.seconds, first + s) for t, g in zip(a.goals, goals) for b in use[t] for s in range(a.seeds)]
    with ProcessPoolExecutor(a.workers) as ex:
        got = iter(list(ex.map(macro.search, jobs)))
    found = []
    for t in a.goals:
        each = [(b, next(got)) for b in use[t] for _ in range(a.seeds)]
        rows = [(b, sorted((r for k, rs in each if k == b for r in rs), key=lambda r: r[0])) for b in use[t]]
        found.append((refined(each, old[t]) if a.refine else picks(rows), {b: round(r[0][0]) for b, r in rows if r}))
    print(f"계획 {time.time() - t0:.0f}초", flush=True)
    real = iter(macro.play([(a.start, g, r[1]) for g, (line, _) in zip(goals, found) for _, r in line], a.workers))
    print(f"실측까지 {time.time() - t0:.0f}초", flush=True)
    for text, g, (line, ends) in zip(a.goals, goals, found):
        ran = [(b, r, *next(real)) for b, r in line]
        ok = [y for y in ran if y[2]]
        if not ok:
            print(f"{korean(g)}: 실제로 된 계획 없음", [y[3] for y in ran][:1])
            continue
        b, r, end, _ = min(ok, key=lambda y: y[2])
        errors = [y[2] / y[1][0] - 1 for y in ok]
        print(f"{korean(g)}: 실제 {end} 예상 {r[0]:.0f} 기지 {b} | 기지마다의 예상 {ends} | 오차 {' '.join(f'{100 * e:+.1f}%' for e in errors)} 실패 {len(ran) - len(ok)}")
        if a.out:
            with open(a.out, "a", encoding="utf-8") as f:
                f.write(json.dumps({"goal": text, "start": a.start, "bases": b, "predicted": round(r[0]), "actual": end, "by_bases": ends, "tried": [[y[0], round(y[1][0]), y[2], y[3]] for y in ran], "policy": r[2], "seq": r[1]}) + "\n")


if __name__ == "__main__":
    main()
