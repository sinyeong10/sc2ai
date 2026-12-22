"""스타1 시뮬레이터 선택 시험.

    python -X utf8 bridge/test_sc1_backends.py            # 전부
    python -X utf8 bridge/test_sc1_backends.py python     # 게임이 필요 없는 것만
    python -X utf8 bridge/test_sc1_backends.py openbw     # OpenBW 를 띄우는 것만 (빌드와 MPQ 필요)
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import openbw_backend as ob  # noqa: E402
import sc1_config as cfg  # noqa: E402
from env import make_env, run_sequence  # noqa: E402

N5 = [0, 0, 1, 2, 2, 3, 3, 3, 3, 3]
fails = 0


def check(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"[{'OK' if ok else 'FAIL'}] {name}{' → ' + str(detail) if detail != '' else ''}", flush=True)


def raises(exc, fn, *words):
    try:
        fn()
    except exc as e:
        return all(w in str(e) for w in words)
    return False


def test_config():
    check("맵을 지정하지 않으면 Astral Balance", cfg.map_name() == "(2)Astral Balance.scm")
    check("없는 맵은 오류(기본 맵으로 바꾸지 않음)",
          raises(FileNotFoundError, lambda: cfg.resolve_map("(4)Nowhere.scm"), "(4)Nowhere.scm"))
    with tempfile.TemporaryDirectory() as d:
        old = os.environ.get("SC1_DIR")
        os.environ["SC1_DIR"] = d
        try:
            ok = raises(ob.OpenBWNotReady, lambda: ob.check_ready(bin_dir=Path(d)), "BWAPILauncher.exe", "StarDat.mpq", "build_openbw.py")
        finally:
            os.environ.pop("SC1_DIR") if old is None else os.environ.update(SC1_DIR=old)
        check("빠진 파일을 모두 알리고 멈춤", ok)


def trace_run(path, seed):
    """새 프로세스에서 두 판. (시작 방향, 유닛 ID 를 뺀 전체 기록) 두 개를 돌려준다."""
    out = []
    with make_env("sc1-openbw", trace=path, seed=seed) as e:
        for _ in range(2):
            run_sequence(e, 5, N5)
            head, *rows = [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines()]
            out.append((tuple(head["facing"]), tuple(sorted((r[0], r[2], r[3], r[4], *r[6:]) for r in rows if isinstance(r, list)))))
    return out


def test_openbw_repeat():
    """끝 프레임만이 아니라 모든 유닛의 기록이 같아야 한다. 어긋남은 새 프로세스의 첫 판에서 드물게 났으므로 프로세스를 여럿 띄운다."""
    with tempfile.TemporaryDirectory() as d, ThreadPoolExecutor(4) as ex:
        jobs = [ex.submit(trace_run, str(Path(d) / f"{k}.jsonl"), None if k < 8 else k) for k in range(12)]
        runs = [j.result() for j in jobs]
    same = {r for run in runs[:8] for r in run}
    check("새 프로세스 8개 × 2판의 유닛 기록이 모두 같음", len(same) == 1, f"{len(same)}가지")
    check("시드를 바꾸면 시작 방향이 바뀜", len({run[0][0] for run in runs[7:]}) == 5)
    check("바꾼 시드도 되풀이하면 같음", all(run[0] == run[1] for run in runs[8:]))


def test_openbw():
    a, b = make_env("sc1-openbw"), make_env("sc1-openbw")
    try:
        check("기본 맵·시작 자리로 실행", (a.info["map"], a.info["start_player"]) == (cfg.DEFAULT_MAP, 0), a.info["map"])
        check("동시에 띄운 둘은 서로 다른 게임", a.port != b.port and a.proc.pid != b.proc.pid)
        runs = [run_sequence(e, 5, N5) for e in (a, b) for _ in range(5)]
        frames = {(end, tuple(o.frame for o in obs)) for end, obs in runs}
        check("같은 명령열 10번이 모두 같음", len(frames) == 1 and None not in {f[0] for f in frames}, sorted(frames))
        tiles = {tuple(obs[0].extra["start_tile"]) for _, obs in runs}
        check("시작 자리가 항상 같음", len(tiles) == 1, tiles)
        a.reset(2)
        o = a.step(3)
        check("게이트 없이 질럿은 거부", not o.accepted and o.done, o.error)
        end, obs = run_sequence(a, 8, [0, 0, 0, 1, 2, 3, 3, 3, 3, 1, 3, 3, 3, 3])
        check("게이트 하나에 5기 넘게 시켜도 모두 나옴", end is not None, end or obs[-1].error)
        end, obs = run_sequence(a, 8, [0, 1, 0, 2, 2, 3, 0, 3, 0, 0, 0, 0, 1, 0, 3, 3, 3, 3, 1, 3, 3])
        check("인구가 꽉 찬 순간에 시킨 질럿도 사라지지 않음", end is not None, end or obs[-1].error)
        end, _ = run_sequence(a, 5, N5)
        check("거부된 뒤에도 다음 판이 같음", end == runs[0][0], end)
    finally:
        a.close()
        b.close()
    check("닫으면 게임이 끝남", a.proc.poll() is not None and b.proc.poll() is not None)
    check("없는 맵은 게임을 띄우기 전에 오류", raises(FileNotFoundError, lambda: make_env("sc1-openbw", map="(4)Nowhere.scm")))


if __name__ == "__main__":
    which = sys.argv[1:] or ["python", "openbw"]
    if "python" in which:
        test_config()
    if "openbw" in which:
        test_openbw()
        test_openbw_repeat()
    print("실패", fails)
    sys.exit(1 if fails else 0)
