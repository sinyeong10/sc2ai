"""실행기의 일꾼·건물 자리 규칙을 OpenBW 에서 비교한다. 같은 명령열을 여러 시드로 돌려 빠르기와 흔들림을 잰다.

    python -X utf8 bridge/tools/compare_rules.py                       # 예전 규칙, 하나씩 켠 것, 모두 켠 것
    python -X utf8 bridge/tools/compare_rules.py --rules old all --bias 0.3 0.5 0.7

표의 값은 목표가 완성된 프레임이다. 폭 = 시드에 따른 최대 - 최소. 시드가 같으면 결과는 늘 같다.
"""
import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean, pstdev

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "bridge"))
from env import make_env, run_sequence  # noqa: E402

# (질럿, 드라군), 명령열. 게이트·파일런 수와 일꾼 수가 고루 섞이게 고른 것이다. 최적이라는 뜻은 아니다
CASES = {
    "질럿1": (1, 0, [0, 0, 0, 0, 1, 0, 2, 0, 3]),
    "질럿3": (3, 0, [0, 0, 0, 0, 1, 0, 2, 2, 0, 3, 3, 1, 3]),
    "질럿5": (5, 0, [0, 0, 0, 0, 1, 0, 2, 2, 0, 0, 3, 3, 1, 3, 3, 3]),
    "질럿5 일꾼12": (5, 0, [0, 0, 0, 0, 1, 0, 0, 2, 0, 0, 2, 0, 0, 1, 3, 3, 3, 3, 3]),
    "드라군1": (0, 1, [0, 0, 0, 0, 1, 0, 2, 0, 5, 0, 6, 0, 7]),
    "드라군2": (0, 2, [0, 0, 0, 0, 1, 0, 2, 0, 5, 0, 6, 2, 1, 7, 7]),
    "질럿2+드라군2": (2, 2, [0, 0, 0, 0, 1, 0, 2, 0, 5, 0, 6, 2, 0, 1, 3, 3, 7, 1, 7]),
}


def play(job):
    rules, bias, name, seeds = job
    zealots, dragoons, seq = CASES[name]
    ends = []
    with make_env("sc1-openbw", rules=rules, site_bias=bias) as env:
        for s in seeds:
            end, obs = run_sequence(env, zealots, seq, dragoons=dragoons, seed=s)
            ends.append(end)
            if end is None:
                print(f"  끝나지 않음: {rules} {name} 시드 {s}: {obs[-1].error}", flush=True)
    return (rules, bias, name), ends


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rules", nargs="+", default=["old", "lock", "site", "gate", "gas", "all"])
    ap.add_argument("--bias", nargs="+", type=float, default=[None], help="site 규칙의 기준점 (0 넥서스, 1 광물 중심)")
    ap.add_argument("--seeds", type=int, default=8)
    ap.add_argument("--jobs", type=int, default=6)
    args = ap.parse_args()
    began = time.time()
    seeds = [12345] + list(range(1, args.seeds))
    jobs = [(r, b, n, seeds) for r in args.rules for b in (args.bias if r not in ("old", "lock", "gate", "gas") else [None]) for n in CASES]
    with ThreadPoolExecutor(args.jobs) as ex:
        got = dict(ex.map(play, jobs))
    print("| 규칙 | " + " | ".join(CASES) + " | 평균 | 평균 폭 |\n|" + "---|" * (len(CASES) + 3))
    for r, b in dict.fromkeys((r, b) for r, b, _, _ in jobs):
        cells, all_mean, spread = [], [], []
        for n in CASES:
            e = [x for x in got[r, b, n] if x is not None]
            if len(e) < len(seeds):
                cells.append(f"실패 {len(seeds) - len(e)}")
                continue
            all_mean.append(mean(e))
            spread.append(max(e) - min(e))
            cells.append(f"{mean(e):.0f} (폭 {spread[-1]}, σ {pstdev(e):.0f})")
        label = r + (f" {b:g}" if b is not None else "")
        print(f"| {label} | " + " | ".join(cells) + (f" | {mean(all_mean):.0f} | {mean(spread):.0f} |" if all_mean else " | - | - |"))
    print(f"\n시드 {len(seeds)}개, {len(jobs) * len(seeds)}판, {time.time() - began:.0f}초")


if __name__ == "__main__":
    main()
