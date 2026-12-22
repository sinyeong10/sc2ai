"""상황마다 가능한 명령 집합을 OpenBW 에서 실측해 표로 만든다. 연구 트리를 손으로 따지지 않는다.

    python -X utf8 bridge/tools/measure_commands.py          # → bridge/data/sc1_commands.json, 표 출력

상황 = 완성된 건물의 조합 × 인구(남음 / 가득). 지을 수 있는 조합 18가지를 모두 본다. 건물이 다 완성되고 생산 줄이 빌 때까지 기다린 뒤
명령을 하나씩 시킨다. 실행되면 가능, 규칙을 끈 채 게임 시간 10분 동안 실행도 변화도 없으면 불가능이다. 적은 아무것도 하지 않는다.
실행기가 관측에 싣는 목록(extra.available)과 하나라도 다르면 실패로 끝난다.
"""
import argparse
import itertools
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from env import make_env  # noqa: E402
from verify_logic import FPS, NAMES  # noqa: E402

OUT = ROOT / "data" / "sc1_commands.json"
UNITS = (0, 3, 7, 12, 13)
BUILD_ORDER = (1, 5, 2, 6, 14, 10, 11)
PYLON_ROOM = 5               # OpenBW 배치 규칙(site)에서 파일런 하나 주위에 들어가는 건물 수
SETTLE = 1900                # 마지막 건물이 완성되고 넥서스 줄(5칸)이 빌 때까지


def situations():
    """지을 수 있는 건물 조합. 가스 건물은 언제나, 포지는 파일런만 있으면, 나머지는 게이트 → 코어 → 시타델(가스) → 기록보관소 순서다."""
    line = (2, 6, 10, 11)
    out = [(), (5,)]
    for gas, forge, n in itertools.product((0, 1), (0, 1), range(5)):
        if n <= 2 or gas:
            have = {1, *line[:n]} | ({5} if gas else set()) | ({14} if forge else set())
            out.append(tuple(b for b in BUILD_ORDER if b in have))
    return out


def prefix(have, full):
    """일꾼 3기를 먼저 뽑고 건물을 짓는다. full 이면 인구가 찰 때까지 일꾼을 더 뽑는다.

    자리가 없어서 못 짓는 것은 논외다. 파일런 하나가 꽉 차는 상황에서 건물 명령을 잴 때(full 이 아닐 때)는 파일런을 하나 더 지어 둔다.
    full 일 때는 유닛 명령만 재므로 자리가 필요 없다.
    """
    cap = 17 if 1 in have else 9
    crowded = sum(b not in (1, 5) for b in have) >= PYLON_ROOM
    return [0] * 3 + list(have) + ([0] * (cap - 7) if full else [1] * crowded)


def measure(env, have, full, action):
    """(실행됨, 실행기의 목록에 있음, 게임이 말한 이유)"""
    obs = env.reset(999)
    for a in prefix(have, full):
        obs = env.step(a)
        if obs.done:
            raise RuntimeError(f"상황을 만들지 못했다: {have} {obs.error}")
    obs = env.step(8, frames=SETTLE)
    used, cap = obs.state[2], obs.state[3]
    if (used == cap) != full:
        raise RuntimeError(f"인구가 뜻대로 되지 않았다: {have} {used}/{cap}")
    listed = action in obs.extra["available"]
    obs = env.step(action)
    if not obs.accepted and "no change for" not in (obs.error or ""):
        raise RuntimeError(f"뜻밖의 종료: {have} {NAMES[action]} {obs.error}")
    return obs.accepted, listed, obs.error


def names(actions):
    return " ".join(NAMES[a] for a in actions) or "없음"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--map")
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--jobs", type=int, default=8)
    a = ap.parse_args()
    jobs = [(have, full, act) for have in situations() for full in (False, True) for act in NAMES if not full or act in UNITS]
    left, lock, got, t = iter(jobs), threading.Lock(), {}, time.time()

    def work(_):
        with make_env("sc1-openbw", map=a.map, no_change_frames=int(a.minutes * 60 * FPS), logic=False) as env:
            while True:
                with lock:
                    job = next(left, None)
                if job is None:
                    return
                got[job] = measure(env, *job)

    with ThreadPoolExecutor(a.jobs) as ex:
        list(ex.map(work, range(a.jobs)))
    wrong = [(j, r) for j, r in got.items() if r[0] != r[1]]
    rows = []
    for have in situations():
        can = [act for act in NAMES if got[have, False, act][0]]
        # 인구가 차도 건물과 업그레이드는 그대로다. 유닛만 다시 쟀다
        full = [act for act in can if act not in UNITS or got[have, True, act][0]] + [act for act in UNITS if act not in can and got[have, True, act][0]]
        rows.append({"buildings": list(have), "commands": can, "commands_supply_full": full})
    OUT.write_text(json.dumps({"map": "(2)Astral Balance.scm" if a.map is None else a.map, "minutes": a.minutes, "tries": len(jobs),
                               "names": {str(k): v for k, v in NAMES.items()}, "rows": rows}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(rows)}가지 상황, 명령 {len(jobs)}번 시도, {time.time() - t:.0f}초 → {OUT.name}\n")
    print("| 완성된 건물 | 가능한 명령 | 인구가 가득 차면 |\n|---|---|---|")
    for r in rows:
        print(f"| {names(r['buildings'])} | {names(r['commands'])} | {names(r['commands_supply_full'])} |")
    for (have, full, act), (ok, listed, err) in wrong:
        print(f"[목록과 다름] {names(have)} 인구 {'가득' if full else '남음'} → {NAMES[act]}: 실제 {ok}, 목록 {listed} | {err}")
    print("실패" if wrong else "통과", len(wrong))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
