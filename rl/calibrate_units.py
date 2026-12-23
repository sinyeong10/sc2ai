"""테크 건물과 아콘의 상수를 OpenBW 에서 재어 rl/formula.json 에 더한다. 질럿과 드라군의 상수는 formula_check.py 가 잰다.

    .venv/Scripts/python.exe -X utf8 rl/calibrate_units.py         # 1분 안팎

    travel[건물]  명령에서 완성까지 걸린 시간 - 건설 시간. 일꾼이 가는 시간이다
    merge         템플러 둘에게 합치라고 시키고 아콘이 될 때까지 (막 나온 템플러들)
    room_orders   파일런 하나에 들어가는 건물 크기의 순서. B = 큰 것(게이트, 스타게이트: 4x3칸), S = 나머지(3x2칸)
    rooms         파일런 p 개에 큰 건물 g 개를 먼저 지었을 때, 지을 수 있는 건물의 총수. rooms[p-1][g-1]
점검(unit_check.py)과 다른 난수로 만든 순서를 쓴다.
"""
import itertools
import json
import random
import statistics as st
import sys
import tempfile
import threading
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "bridge")]
import formula  # noqa: E402
from env import make_env  # noqa: E402
from sc1_tech import _OF, MAKERS, NAME, ONCE, PARTS, TIME, UNITS  # noqa: E402

BUILD = (*ONCE[1:], *MAKERS[1:])      # 코어와 게이트는 formula_check.py 가 잰다
JOBS = 10


def order(k):
    rng = random.Random(70000 + k)
    goal = {a: rng.randint(1, 2) for a in rng.sample(UNITS[2:], 2)}
    seq = list(formula.solve(goal, climbs=1)[1])
    for _ in range(rng.randint(0, 3)):
        seq.insert(rng.randint(0, 3), 0)
    return goal, seq


def games(jobs, play):
    left, lock, out = iter(jobs), threading.Lock(), []
    folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)

    def work(k):
        path = Path(folder.name) / f"{k}.jsonl"
        with make_env("sc1-openbw", trace=str(path)) as env:
            while True:
                with lock:
                    job = next(left, None)
                if job is None:
                    return
                out.append((job, play(env, job, path)))

    with ThreadPoolExecutor(JOBS) as ex:
        list(ex.map(work, range(JOBS)))
    folder.cleanup()
    return out


def travel(env, job, path):
    """기술 건물마다 (행동 번호, 명령에서 완성까지 - 건설 시간). 완성 프레임은 유닛 기록에서 읽는다"""
    goal, seq = job
    env.reset(0, units=goal, seed=1)
    sent = {}
    for a in seq:
        o = env.step(a)
        if not o.accepted or o.done:
            break
        if a in BUILD:
            sent.setdefault(a, o.frame)
    text, done = path.read_text(encoding="utf-8"), {}
    for x in map(json.loads, text[:text.rfind("\n")].split("\n")):
        if isinstance(x, list) and x[3]:
            done.setdefault(x[2], x[0])
    return [(a, done[_OF[a]["id"]] - t - TIME[a] - formula.WARP) for a, t in sent.items() if _OF[a]["id"] in done]


def merge(env, job, _):
    """막 나온 템플러 둘이 합쳐질 때까지"""
    a, workers, gates = job
    o = env.reset(0, units={a: 1}, seed=1)
    for x in [0] * workers + [1, 2, 5, 6, 1] + [2] * gates + [10, 11] + [PARTS[a]] * 2:
        o = env.step(x)
    while o.extra["units"][NAME[PARTS[a]]]["done"] < 2:
        o = env.step(8, frames=1)
    t = o.frame
    return env.step(a).end_frame - t


def room(env, job, _):
    """파일런 p 개, 게이트 g 개 뒤에 작은 건물(코어)을 자리가 없을 때까지"""
    p, g = job
    o = env.reset(1, seed=1)
    for a in [0, 0, 0, 0, 1] + [0] * 6 + [2] + [1] * (p - 1) + [2] * (g - 1):
        o = env.step(a)
        if not o.accepted:
            return None
    n = g
    while n < 16:
        o = env.step(6)
        if not o.accepted:
            return n
        n += 1
    return n


def room_order(env, sizes, _):
    """파일런 하나에 이 크기 순서로 지을 때 들어간 데까지"""
    env.reset(1, seed=1)
    for a in [0, 0, 0, 0, 1] + [0] * 6:
        env.step(a)
    for n, x in enumerate(sizes):
        if not env.step(2 if x == "B" else 6).accepted:
            return sizes[:n]
    return sizes


def main():
    c = formula.constants()
    with ProcessPoolExecutor(JOBS) as ex:
        orders = list(ex.map(order, range(80)))
    walk = {}
    for _, got in games(orders, travel):
        for x in got:
            walk.setdefault(x[0], []).append(x[1])
    for a in BUILD:
        v = walk[a]
        print(f"travel {NAME[a]:12} {st.mean(v):6.1f}  표준편차 {st.pstdev(v):5.1f}  {len(v)}판")
        c["travel"][NAME[a]] = round(st.mean(v), 1)
    together = [n for _, n in games([(a, w, g) for a in PARTS for w in (3, 4, 5) for g in (0, 1, 2)], merge)]
    print("merge", sorted(together))
    c["merge"] = round(st.median(together))
    c["room_orders"] = sorted({s for _, s in games(["B" + "".join(x) for x in itertools.product("BS", repeat=5)], room_order)})
    print("room_orders", c["room_orders"])
    table = dict(games([(p, g) for p in range(1, 5) for g in range(1, 10)], room))
    c["rooms"] = [[table[p, g] for g in range(1, 10) if table[p, g]] for p in range(1, 5)]
    print("rooms", c["rooms"], "게이트만", c["room"])
    formula.CONST.write_text(json.dumps(c, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
