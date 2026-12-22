"""명령열 하나를 실행기에 보내 에피소드를 돌리고 관측을 찍는다.

    py -X utf8 bridge/run_episode.py --backend bwapi-win --target 5 --seq 0,0,1,2,2,3,3,3,3,3
    py -X utf8 bridge/run_episode.py --backend sc1-openbw --target 5 --seq 0,0,1,2,2,3,3,3,3,3
    py -X utf8 bridge/run_episode.py --backend sc1-python --target 5 --seq 0,0,1,2,2,3,3,3,3,3
    py -X utf8 bridge/run_episode.py --backend sim --target 5 --seq 1,2,2,2,3,3,3,3,3 --repeat 3

행동: 0 일꾼, 1 파일런, 2 게이트, 3 질럿, 9 종료 (bridge/protocol.md).
sim 은 스타2, sc1-openbw 와 sc1-python 은 스타1이다. 스타1에서 --map 을 안 주면 (2)Astral Balance.scm 을 쓴다.
--repeat 로 같은 명령열을 여러 번 돌려 종료 프레임 분산을 본다(결정론 검증).
"""
import argparse
import dataclasses
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from env import make_env, run_sequence  # noqa: E402

ACTION_NAMES = {0: "일꾼", 1: "파일런", 2: "게이트", 3: "질럿", 9: "종료"}
TECH_NAMES = {4: "넥서스", 5: "가스", 6: "코어", 7: "드라군", 10: "시타델", 11: "기록보관소", 12: "하이템플러", 13: "다크템플러",
              14: "포지", 15: "공업", 16: "방업", 17: "쉴드업"}


def fmt_obs(o):
    st = list(getattr(o, "state", []) or [])
    fields = []
    if len(st) >= 10:
        fields.append(f"미네랄 {st[0]:>5}  인구 {st[2]}/{st[3]}  일꾼 {st[4]}  게이트 {st[7]}  질럿 {st[8]}")
    return (f"frame {getattr(o, 'frame', None)!s:>6}  accepted={getattr(o, 'accepted', None)}  "
            f"done={getattr(o, 'done', None)}  " + "  ".join(fields))


def fmt_choices(o):
    """지금 고를 수 있는 명령(괄호 안은 자원 등을 기다려야 하는 것). 실행기가 알려 주지 않으면 빈 글."""
    names, extra = {**ACTION_NAMES, **TECH_NAMES}, o.extra
    if "available" not in extra or o.done:
        return ""
    return "  가능: " + " ".join(names[a] if a in extra["ready"] else f"({names[a]})" for a in extra["available"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backend", default="sim", help="backends.json 의 이름 (sim, sc1-openbw, sc1-python, bwapi-win ...)")
    ap.add_argument("--map", help="스타1 맵. sc1-openbw, sc1-python 에서만 쓴다")
    ap.add_argument("--target", type=int, default=5, help="질럿 목표 수")
    ap.add_argument("--seq", default="0,0,1,2,2,3,3,3,3,3", help="쉼표로 구분한 행동열")
    ap.add_argument("--repeat", type=int, default=1, help="같은 명령열 반복 횟수")
    ap.add_argument("--host", help="backends.json 의 host 를 덮어쓴다")
    ap.add_argument("--port", type=int, help="backends.json 의 port 를 덮어쓴다")
    ap.add_argument("--log", help="관측을 JSON 줄로 적을 파일")
    args = ap.parse_args()

    seq = [int(x) for x in args.seq.split(",") if x.strip()]
    override = {k: v for k, v in (("host", args.host), ("port", args.port), ("map", args.map)) if v is not None}
    env = make_env(args.backend, **override)
    log = open(args.log, "a", encoding="utf-8") if args.log else None

    ends = []
    for run in range(args.repeat):
        t0 = time.time()
        end, obs = run_sequence(env, args.target, seq)
        wall = time.time() - t0
        print(f"=== run {run + 1}/{args.repeat}  backend={args.backend}  target={args.target}  seq={seq}")
        for a, o in zip([None] + seq, obs):
            name = "reset" if a is None else f"{a} {ACTION_NAMES.get(a, '?')}"
            print(f"  {name:<10} {fmt_obs(o)}{fmt_choices(o)}")
            if log:
                rec = {"run": run, "action": a, "obs": dataclasses.asdict(o) if dataclasses.is_dataclass(o) else vars(o)}
                log.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if obs[-1].error:
            print(f"  명령이 동작하지 않아 끝냄: {obs[-1].error}")
        print(f"  종료 프레임: {end}   ({wall:.1f}s)")
        ends.append(end)

    if args.repeat > 1:
        vals = [e for e in ends if e is not None]
        print(f"종료 프레임 {ends}")
        if vals:
            print(f"최소 {min(vals)}  최대 {max(vals)}  범위 {max(vals) - min(vals)}")
    if log:
        log.close()
    if hasattr(env, "close"):
        env.close()


if __name__ == "__main__":
    main()
