"""게임 중간에 덩이가 마른 상태에서 이어 가는 계획을 OpenBW 에서 확인한다. 새 멀티를 0, 1, 2, … 곳 펴는 계획을 견준다.

    .venv/Scripts/python.exe -X utf8 rl/macro_check.py            # 1분쯤

한 줄 = 상황 하나: 앞부분 순서대로 짓고 wait 프레임을 기다려 덩이를 말린 뒤, 거기서 unit 을 더 시킨다.
"""
import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent / "bridge")]
import macro as m  # noqa: E402
from env import make_env  # noqa: E402
from sc1_tech import ACTION, KOREAN  # noqa: E402

# (이름, 시작 자리, 앞부분의 목표, 앞부분의 새 멀티 수, 기다릴 프레임, 더 뽑을 유닛)
CASES = [("본진이 마르는 중, 돈을 다 씀", 0, "dragoon=50", 0, 1, "zealot=30"),
         ("본진이 마르는 중, 돈을 다 씀", 1, "dragoon=50", 0, 1, "zealot=30"),
         ("본진이 마르는 중, 돈을 다 씀", 0, "zealot=70", 0, 1, "dragoon=15"),
         ("본진이 마르는 중, 돈을 다 씀", 1, "zealot=70", 0, 1, "dragoon=15"),
         ("본진과 앞마당이 마름, 돈이 쌓임", 0, "dragoon=20", 1, 24000, "zealot=40")]


def goal_of(text):
    k, n = text.split("=")
    return {ACTION[k]: int(n)}


def reach(env, total, seq, wait):
    o = env.reset(0, units=total, seed=1)
    for a in seq:
        o = env.step(a)
    return env.step(8, frames=wait)


def total_of(case):
    first, more = goal_of(case[2]), goal_of(case[5])
    return {a: first.get(a, 0) + more.get(a, 0) for a in first | more}


def state(job):
    case, seq = job
    with make_env("sc1-openbw", start_player=case[1]) as env:
        return reach(env, total_of(case), seq, case[4])


def finish(job):
    case, seq, more = job
    with make_env("sc1-openbw", start_player=case[1]) as env:
        o = reach(env, total_of(case), seq, case[4])
        for a in more:
            o = env.step(a)
            if o.done or not o.accepted:
                break
        return o.end_frame, o.error


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=6)
    ap.add_argument("--top", type=int, default=2)
    ap.add_argument("--out", help="결과를 한 줄씩 적는 파일 (JSON)")
    ap.add_argument("--states", help="상황마다의 관측과 가장 빠른 계획을 적는 파일. rl/test_macro_states.json 을 이것으로 만들었다")
    a = ap.parse_args()
    c = m.fm.constants()
    with ProcessPoolExecutor(10) as ex, ThreadPoolExecutor(10) as games:
        first = [r[0][1] for r in ex.map(m.search, [(goal_of(x[2]), x[3], x[1], 3, 1) for x in CASES])]
        obs = list(games.map(state, zip(CASES, first)))
        starts = [m.resume(c, m.sf.load(x[1]), o) for x, o in zip(CASES, obs)]
        jobs = [(i, k) for i, s in enumerate(starts) for k in range(min(len(s.free), 3) + 1)]
        found = list(ex.map(m.search, [(goal_of(CASES[i][5]), k, CASES[i][1], a.seconds, 1, starts[i]) for i, k in jobs]))
        plays = [(j, r) for j, rows in enumerate(found) for r in rows[:a.top]]
        real = list(games.map(finish, [(CASES[jobs[j][0]], first[jobs[j][0]], r[1]) for j, r in plays]))
    bad, seen, best = 0, -1, {}
    for j, (i, k) in enumerate(jobs):
        case, o, s = CASES[i], obs[i], starts[i]
        if i != seen:
            seen = i
            left = " ".join(f"({b['x']},{b['y']}) 덩이 {len(b['left'])}개 {sum(b['left'])}" for b in o.extra["bases"])
            print(f"{case[0]} · 시작 {tuple(o.extra['start_tile'])} · {o.frame}프레임, 미네랄 {o.state[0]:.0f}, 일꾼 {o.state[4]:.0f}, 남은 자원: {left} → {KOREAN[case[5].split('=')[0]]} {case[5].split('=')[1]}")
        rows = [(e, r, err) for (jj, r), (e, err) in zip(plays, real) if jj == j]
        ok = [(e, r) for e, r, _ in rows if e]
        bad += len(rows) - len(ok)
        if not ok:
            print(f"  새 멀티 {k}: {'계획 없음' if not rows else rows[0][2]}")
            continue
        e, r = min(ok, key=lambda y: y[0])
        best[i] = min(best.get(i, (e, r)), (e, r), key=lambda y: y[0])
        print(f"  새 멀티 {k}: 걸린 시간 예상 {r[0] - o.frame:.0f} 실제 {e - o.frame} (차이 {100 * ((e - o.frame) / (r[0] - o.frame) - 1):+.1f}%)", flush=True)
        if a.out:
            with open(a.out, "a", encoding="utf-8") as f:
                f.write(json.dumps({"case": case, "frame": o.frame, "left": [b["left"] for b in o.extra["bases"]], "new": k, "predicted": round(r[0]), "actual": e, "first": first[i], "seq": r[1]}) + "\n")
    if a.states:
        rows = [{"start": CASES[i][1], "frame": obs[i].frame, "state": obs[i].state, "extra": {k: v for k, v in obs[i].extra.items() if k != "prefix"}, "seq": r[1], "openbw": e} for i, (e, r) in best.items()]
        Path(a.states).write_text("[\n" + ",\n".join(json.dumps(r) for r in rows) + "\n]\n", encoding="utf-8", newline="\n")
    print("실패", bad)


if __name__ == "__main__":
    main()
