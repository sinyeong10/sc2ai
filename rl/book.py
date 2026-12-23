"""빌드 책: 게임 시작부터 질럿 n 기 또는 드라군 n 기를 가장 빨리 뽑는 순서를 OpenBW 에서 직접 골라 둔다. 결과: rl/results/book.json

    .venv/Scripts/python.exe -X utf8 rl/book.py                       # 두 시작 자리, 질럿·드라군 1~8기 (목표를 나눠 나란히 돌리면 15분쯤)
    .venv/Scripts/python.exe -X utf8 rl/book.py --starts 0 --goals z5 d3

후보 = 강화학습이 찾은 순서(rl/runs/main/verify.json 이 있으면) + 증명의 최고 기록(proof.json) + 수식의 상위 후보.
OpenBW 에서 가장 빠른 것의 이웃 순서를 수식과 시뮬레이터의 평균으로 추려 다시 돌리기를, 나아지지 않을 때까지 되풀이한다.
마지막 8개는 시드와 첫 명령이 나가는 프레임을 바꿔 다섯 번씩 돌려 평균이 가장 빠른 것을 고른다. 첫 명령이 한두 프레임만 달라도
일꾼의 흐름이 바뀌어 90프레임씩 늦는 순서가 있다. 라이브에서는 3~5프레임에 나간다. 같으면 끝났을 때 자원(미네랄 + 가스 + 일꾼 × 50)이 많은 것.
계획기는 find() 로 지금 책의 어디쯤인지 찾아 나머지 명령을 받는다. 책은 맵과 시작 자리가 같을 때만 맞다.
"""
import argparse
import json
import statistics as st
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "bridge"))
import formula  # noqa: E402

BOOK = HERE / "results" / "book.json"
KINDS = (0, 1, 2, 5, 6, 3, 7)            # 일꾼 파일런 게이트 가스 코어 질럿 드라군: have 의 순서
LATE = 48                                # 다음 명령이 예정보다 이만큼 넘게 늦었으면 책을 덮는다
CASES = ((12345, 0), (1, 3), (2, 4), (12345, 5), (1, 6))        # (시드, 첫 명령까지 기다리는 프레임)
UNIT = {"z": 3, "d": 7}
TILES = {0: "8,82", 1: "116,11"}         # 시작 자리마다 본진 넥서스의 타일


# ---- 읽는 쪽 (라이브 계획기)
def load():
    return json.loads(BOOK.read_text(encoding="utf-8")) if BOOK.exists() else {}


def find(book, start, goal, have, frame):
    """start = 본진 넥서스의 타일 "x,y", goal = "z5" 꼴(지금까지 만든 것 포함), have = KINDS 순서로 시작 뒤 만든 수(명령만 나간 것 포함).
    책대로 왔으면 (나머지 명령, 명령마다의 예정 프레임, 완성 프레임), 아니면 None."""
    page = book.get("starts", {}).get(start, {}).get(goal)
    if not page:
        return None
    seq, now = [int(x) for x in page["seq"]], [0] * len(KINDS)
    for k, a in enumerate(seq):
        if now == list(have):
            return (seq[k:], page["frames"][k:], page["end"]) if frame <= page["frames"][k] + LATE else None
        now[KINDS.index(a)] += 1
    return None


# ---- 만드는 쪽
class Table:
    """돌린 판을 모두 기억하는 OpenBW 창구. (순서, 조건) → (완성, 명령마다의 프레임, 남은 자원)"""

    def __init__(self, unit, n, start, jobs):
        self.unit, self.n, self.start, self.jobs, self.got = unit, n, start, jobs, {}

    def play(self, seqs, cases=CASES[:1]):
        from env import make_env
        todo = [(s, case) for s in dict.fromkeys(seqs) for case in cases if (s, case) not in self.got]
        left, lock = iter(todo), threading.Lock()
        make = 600 if self.unit == 3 else 750

        def work(_):
            with make_env("sc1-openbw", start_player=self.start) as env:
                while True:
                    with lock:
                        job = next(left, None)
                    if job is None:
                        return
                    seq, (seed, late) = job
                    z, d = (self.n, 0) if self.unit == 3 else (0, self.n)
                    o, frames = env.reset(z, dragoons=d, seed=seed), []
                    if late:
                        o = env.step(8, frames=late)
                    for a in seq:
                        o = env.step(a)
                        frames.append(o.frame)
                        if o.done or not o.accepted:
                            break
                    if o.end_frame:
                        frames[-1] = o.end_frame - make      # 마지막 명령의 응답은 완성된 순간에 온다
                    self.got[job] = o.end_frame, frames, o.state[0] + o.extra["gas"] + 50 * o.state[4]

        if todo:
            with ThreadPoolExecutor(min(self.jobs, len(todo))) as ex:
                list(ex.map(work, range(min(self.jobs, len(todo)))))

    def rank(self, seq, cases=CASES[:1]):
        rows = [self.got[seq, x] for x in cases]
        if any(r[0] is None for r in rows):
            return formula.NEVER, 0
        return st.mean(r[0] for r in rows), -st.mean(r[2] for r in rows)


def known_orders(name, n, unit, c):
    """이미 알고 있는 좋은 순서들과 수식의 상위 후보."""
    out = []
    path = HERE / "runs" / "main" / "verify.json"
    if path.exists():
        known = json.loads(path.read_text(encoding="utf-8")).get(name)
        if known:
            out += ["".join(map(str, known["best"])), *(q for q, _ in known["finalists"])]
    out += [r["seq"] for r in json.loads((HERE / "results" / "proof.json").read_text(encoding="utf-8")) if r["goal"] == name]
    z, d = (n, 0) if unit == 3 else (0, n)
    return [tuple(map(int, s)) for s in out] + formula.ranked(formula.goal_of(z, d), c, 6)[:12]


def write_page(name, start, jobs, rounds, width, more=()):
    from buildenv import play
    unit, n = UNIT[name[0]], int(name[1:])
    c, table, t0 = formula.constants(), Table(unit, n, start, jobs), time.time()
    goal = (n, 0) if unit == 3 else (0, n)

    def guess(s):
        f, e = formula.end_of(s, c), play(goal, s)[0]
        return (f + e) / 2 if f and e else formula.NEVER

    table.play([*more, *known_orders(name, n, unit, c)])
    best = min((s for s, _ in table.got), key=table.rank)
    first, tried = table.rank(best)[0], set()
    for _ in range(rounds):
        near = [s for b in sorted((s for s, _ in table.got), key=table.rank)[:3] for s in formula.neighbours(b, formula.moves(formula.goal_of(*goal))) if (s, CASES[0]) not in table.got]
        near = sorted((s for s in dict.fromkeys(near) if s not in tried), key=lambda s: (guess(s), len(s)))[:width]
        if not near:
            break
        tried.update(near)
        table.play(near)
        top = min((s for s, _ in table.got), key=table.rank)
        if table.rank(top) >= table.rank(best):
            break
        best = top
    final = sorted((s for s, _ in table.got), key=table.rank)[:8]
    table.play(final, CASES)
    best = min(final, key=lambda s: table.rank(s, CASES))
    ends = [table.got[best, x][0] for x in CASES]
    page = {"seq": "".join(map(str, best)), "frames": [round(st.mean(x)) for x in zip(*(table.got[best, x][1] for x in CASES))], "end": round(st.mean(ends)), "ends": ends}
    f = formula.T(*goal, c, 3)[1]
    table.play([f], CASES)
    print(f"P{start + 1} {name}: {ends} {page['seq']} (처음 후보 {first}, 수식 1등 평균 {table.rank(f, CASES)[0]:.0f}) {len(table.got)}판 {time.time() - t0:.0f}초", flush=True)
    return page


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--goals", nargs="+", default=[f"{u}{n}" for u in "zd" for n in range(1, 9)])
    ap.add_argument("--starts", type=int, nargs="+", default=[0, 1])
    ap.add_argument("--jobs", type=int, default=11)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--width", type=int, default=24)
    args = ap.parse_args()
    from sc1_config import map_name
    for start in args.starts:
        for name in args.goals:
            book = load() or {"map": map_name(), "starts": {}}
            more = [tuple(map(int, p[name]["seq"])) for p in book["starts"].values() if name in p]     # 다른 자리에서 찾은 순서도 후보다
            page = write_page(name, start, args.jobs, args.rounds, args.width, more)
            book = load() or book            # 목표를 나눠 나란히 돌릴 수 있게 쓰기 직전에 다시 읽는다
            book["starts"].setdefault(TILES[start], {})[name] = page
            BOOK.write_text(json.dumps(book, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
