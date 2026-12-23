"""논리 규칙(바로 끝내는 명령)을 시뮬레이터로 검증한다. 규칙은 여기서 확인된 것만 넣는다.

    python -X utf8 bridge/tools/verify_logic.py                      # sc1-openbw, 게임 시간 10분
    python -X utf8 bridge/tools/verify_logic.py --backend sc1-python

어떤 상황(앞선 명령열)에서 명령 하나를 더 시키고, 규칙을 끈 채(logic=False) 실행될 때까지 기다린다. 적은 아무것도 하지 않는다.
  - 유닛·건물·생산이 10분 동안 하나도 바뀌지 않으면 그 명령은 그 상황에서 불가능하다 → 규칙이 있어야 한다
  - 실행되면 가능하다 → 규칙이 막으면 안 된다
"논외"는 파일런 둘레에 자리가 없어 못 짓는 경우다. 규칙에 넣지 않기로 했으므로 세기만 한다.
"오판"(막았는데 실행됨)과 "빠짐"(10분 동안 안 되는데 규칙이 없음)이 하나라도 있으면 실패로 끝난다.
"""
import argparse
import itertools
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from env import make_env  # noqa: E402
from sc1_tech import KOREAN, NAME  # noqa: E402

FPS = 24                     # Fastest 는 초당 23.8 프레임. 올림해서 10분보다 짧아지지 않게 한다
NAMES = {0: "일꾼", 1: "파일런", 2: "게이트", 3: "질럿", 4: "넥서스", 5: "가스", 6: "코어", 7: "드라군", 10: "시타델", 11: "기록보관소",
         12: "하이템플러", 13: "다크템플러", 14: "포지", 15: "공업", 16: "방업", 17: "쉴드업"}
LATE = {a: KOREAN[k] for a, k in NAME.items() if a >= 18}      # 로보틱스, 스타게이트 쪽과 아콘
NAMES.update(LATE)
BASIC = (0, 1, 2, 3)
W = [0, 0, 0, 0]             # 테크 상황은 수입을 위해 일꾼을 먼저 뽑는다


def basic_cases(depth):
    """일꾼·파일런·게이트·질럿으로 된 depth 이하의 모든 명령열 뒤에 네 명령을 각각. 앞 명령열이 도중에 막히는 것은 앞선 경우와 같으므로 뺀다."""
    return [(list(p), a) for n in range(depth + 1) for p in itertools.product(BASIC, repeat=n) for a in BASIC]


def full_cases():
    """인구와 게이트 자리가 차는 상황."""
    out = [([0] * n, 0) for n in (4, 5)] + [([0] * 5, 1), ([0] * 5 + [1], 0), ([1] + [0] * 5, 0)]
    out += [([1, 2] + [0] * k + [3] * z, a) for k, z in ((1, 6), (3, 5), (5, 4)) for a in (0, 1, 3)]
    out += [([1, 2] + [0] * 1 + [3] * 6 + [1], 3)]
    for gates in range(3, 12):                           # 짧은 것부터. 막힌 뒤의 긴 명령열은 건너뛴다
        out += [([0, 0] + [1] * pylons + [2] * gates, a) for pylons in (1, 2, 3) for a in (2, 3)]
        out += [([0, 0] + [1] * pylons + [2] * gates + [1], 2) for pylons in (1, 2) if gates in (4, 5, 6)]
    return out


def tech_cases():
    """테크 건물 조합마다 모든 명령을 하나씩. 앞선 명령만으로 이미 막히는 조합은 실행 때 걸러진다."""
    actions = [a for a in NAMES if a not in LATE]
    bases = [[], [1], [1, 2], [1, 5], [1, 2, 5], [1, 2, 6], [1, 2, 5, 6], [1, 2, 5, 6, 10], [1, 2, 5, 6, 10, 11], [1, 14], [1, 5, 14], [4]]
    out = [(W + b, a) for b in bases for a in actions]
    out += [(W + [1, 5, 14, u], u) for u in (15, 16, 17)]                                   # 2레벨은 기록보관소가 필요
    out += [([0] * 5 + [4], 0), ([0] * 4 + [4, 0], 0), ([1, 2, 0, 3, 3, 3, 3, 3, 3, 4], 3)]  # 넥서스도 인구를 준다
    out += [(W + [1, 5, 2, 2, 2, 2, 2], a) for a in (6, 14)] + [(W + [1, 5, 2, 2, 2, 2, 2, 6], 14)]   # 게이트로 찬 자리에 작은 건물
    return out


def unit_cases():
    """로보틱스, 스타게이트 쪽 건물과 유닛, 아콘. 선행 건물의 조합마다 하나씩"""
    core, hall = W + [1, 5, 2, 6, 1], [10, 11]
    out = [(b, a) for b in ([], W + [1, 5, 2], core, core + [18], core + [18, 19], core + [18, 20], core + [21], core + [21, 22], core + hall, core + hall + [21], core + hall + [21, 23]) for a in LATE]
    for part, whole in ((12, 31), (13, 32)):
        out += [(core + hall + [part] * n, a) for n in (1, 2, 3) for a in (31, 32)] + [(core + hall + [part] * 3 + [whole], whole), (core + hall + [1] + [part] * 4 + [whole], whole)]
    return out + [(core + hall + [12, 13], a) for a in (31, 32)]


def long_cases():
    """오래 걸리는 상황: 인구 200, 미네랄 고갈, 멀티 자리 소진, 업그레이드 끝."""
    start = [0] * 4 + [1, 2] + [0] * 8 + [1, 2, 2]
    army = ([1] + [3] * 4) * 22
    full = start + [4] + army[5:] + [3] * 8                       # 일꾼 16 + 질럿 92 = 200. 본진 미네랄로는 모자라 멀티를 둔다
    dry = (start + army)[:125]                                    # 본진 8덩이(12000)를 거의 다 쓴 때
    return [(full, 3), (full, 0), (full, 1), (dry, 3), (dry, 1), (dry, 0), ([0] * 4 + [1] + [0] * 8 + [4] * 5, 4),
            ([0] * 4 + [1, 2, 5, 6] + [0] * 6 + [10, 1, 11, 14, 15, 15, 15], 15)]


def dedupe(cases):
    seen, out = set(), []
    for p, a in cases:
        if (tuple(p), a) not in seen:
            seen.add((tuple(p), a))
            out.append((p, a))
    return out


def probe(env, prefix, action, stuck):
    """(분류, 규칙이 말한 이유, 규칙이 나온 때까지의 프레임, 기다린 프레임, 게임이 말한 이유)"""
    obs = env.reset(999)
    for n, a in enumerate(prefix, 1):
        obs = env.step(a)
        if obs.done:
            stuck.add(tuple(prefix[:n]))
            if "no build tile" in obs.error and obs.extra.get("logic") is None:
                return "논외", None, None, None, f"{n}번째 {NAMES[a]} 에서: {obs.error}"
            if obs.extra.get("logic") is None:            # 막혔는데 규칙이 없다
                return "빠짐", None, None, None, f"{n}번째 {NAMES[a]} 에서: {obs.error}"
            return "앞에서 막힘", None, None, None, f"{n}번째 {NAMES[a]} 에서: {obs.extra['logic']}"
    at, listed, ready = obs.frame, action in obs.extra["available"], action in obs.extra["ready"]
    obs = env.step(action)
    rule, when = obs.extra.get("logic"), obs.extra.get("logic_frame")
    delay = None if when is None else max(0, when - at)
    waited = obs.frame - at
    if not obs.accepted and rule is None and "no build tile" in (obs.error or ""):
        stuck.add((*prefix, action))
        return ("목록 오류" if ready else "논외"), rule, delay, waited, obs.error
    if obs.accepted and not listed:
        return "목록 오류", rule, delay, waited, "실행되는데 available 에 없음"
    if obs.accepted and ready != (waited <= 1):
        return "목록 오류", rule, delay, waited, "ready 인데 기다림" if ready else "ready 가 아닌데 바로 실행됨"
    if not obs.accepted and listed and (delay or 0) <= 1:
        return "목록 오류", rule, delay, waited, "실행되지 않는데 available 에 있음"
    if obs.accepted:
        return ("오판" if rule else "가능"), rule, delay, obs.frame - at, None
    if "no change for" not in (obs.error or ""):
        stuck.add((*prefix, action))
        return "기타", rule, delay, obs.frame - at, obs.error
    stuck.add((*prefix, action))
    return ("불가능" if rule else "빠짐"), rule, delay, obs.frame - at, obs.error


def short(seq):
    return " ".join(f"{NAMES[a]}×{n}" if n > 1 else NAMES[a] for a, n in ((k, len(list(g))) for k, g in itertools.groupby(seq))) or "시작"


def run(backend, cases, frames, jobs, map_=None, verbose=False):
    """한 게임을 계속 되쓰면서 jobs 개를 나란히 돌린다."""
    rows, stuck, lock = {}, set(), threading.Lock()
    left = iter(list(enumerate(cases)))

    def work(_):
        with make_env(backend, map=map_, no_change_frames=frames, logic=False) as env:
            while True:
                with lock:
                    i, (p, a) = next(left, (None, (None, None)))
                if i is None:
                    return
                if any(tuple(p[:n]) in stuck for n in range(1, len(p) + 1)):   # 앞부분에서 막히는 것을 이미 안다
                    rows[i] = (p, a, "앞에서 막힘", None, None, None, None)
                    continue
                t = time.time()
                try:
                    rows[i] = (p, a, *probe(env, p, a, stuck))
                except Exception as e:
                    raise RuntimeError(f"{short(p)} → {NAMES[a]} 에서 멈춤") from e
                if verbose:
                    print(f"{time.time() - t:5.1f}초 {rows[i][2]} | {short(p)} → {NAMES[a]} | {rows[i][3:]}", flush=True)

    with ThreadPoolExecutor(jobs) as ex:
        list(ex.map(work, range(jobs)))
    return [rows[i] for i in sorted(rows)]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backend", default="sc1-openbw", choices=["sc1-openbw", "sc1-python"])
    ap.add_argument("--map")
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--sets", default=None, help="basic,full,tech,units,long 중에서. 기본: sc1-openbw 는 전부, sc1-python 은 basic,full")
    ap.add_argument("--depth", type=int, default=None, help="basic 의 앞 명령열 길이 (기본 openbw 3, python 6)")
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("-v", action="store_true", help="한 가지씩 걸린 시간과 결과를 찍는다")
    a = ap.parse_args()
    openbw = a.backend == "sc1-openbw"
    sets = (a.sets or ("basic,full,tech,units,long" if openbw else "basic,full")).split(",")
    depth = a.depth if a.depth is not None else (3 if openbw else 6)
    make = {"basic": lambda: basic_cases(depth), "full": full_cases, "tech": tech_cases, "units": unit_cases, "long": long_cases}
    cases = dedupe(c for s in sets for c in make[s]())
    frames = int(a.minutes * 60 * FPS)
    t = time.time()
    rows = run(a.backend, cases, frames, a.jobs if openbw else 1, a.map, a.v)
    print(f"{a.backend}: {len(rows)}가지, 변화 없음 기준 {frames}프레임(게임 시간 {a.minutes:g}분), {time.time() - t:.0f}초")
    print("  " + ", ".join(f"{k} {n}" for k, n in Counter(r[2] for r in rows).most_common()))
    found = defaultdict(list)
    for p, act, kind, rule, delay, waited, err in rows:
        if kind == "불가능":
            found[(rule, act)].append((delay, p, err))
    print("\n확인된 규칙 (이유 | 명령 | 경우 수 | 규칙이 나오기까지 최대 프레임 | 예)")
    for (rule, act), v in sorted(found.items(), key=lambda x: (x[0][0], x[0][1])):
        print(f"  {rule} | {NAMES[act]} | {len(v)} | {max(d for d, _, _ in v)} | {short(v[0][1])}")
    for p, act, kind, *_, err in rows:
        if kind == "앞에서 막힘" and err and "basic" not in sets:
            print(f"[시도 못 함] {short(p)} → {NAMES[act]} | {err}")
    bad = [r for r in rows if r[2] in ("오판", "빠짐", "목록 오류", "기타")]
    for kind in ("오판", "빠짐", "목록 오류", "기타"):
        for p, act, k, rule, delay, waited, err in bad:
            if k == kind:
                print(f"[{kind}] {short(p)} → {NAMES[act]} | 규칙: {rule} ({delay}프레임 뒤) | {waited}프레임 기다림 | {err}")
    print("실패" if bad else "통과", len(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
