"""명령열을 실제 환경(sc1-openbw 또는 sc1-python)에서 돌려 한 판을 한 줄로 기록한다. 학습 데이터의 형식은 rl/README.md 에 있다."""
import gzip
import itertools
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bridge"))
from env import make_env  # noqa: E402

SEEDS = (12345, 1, 2)


def one(env, name, goal, seq, seed):
    """obs[0] = 시작, obs[k] = k 번째 명령이 내려진 순간: [프레임, 상태 10칸, 고를 수 있는 명령]. 명령 k 를 고를 때 본 상태는 obs[k-1] 이다."""
    o = env.reset(goal[0], dragoons=goal[1], seed=seed)
    obs, given = [[o.frame, o.state, o.extra.get("available")]], []
    for a in seq:
        o = env.step(a)
        given.append(a)
        if not o.accepted:
            break
        obs.append([o.frame, o.state, o.extra.get("available")])
        if o.done:
            break
    return {"env": name, "goal": list(goal), "seed": seed, "seq": given, "end": o.end_frame, "error": o.error, "obs": obs}


def openbw(jobs, workers=6, log=None):
    """jobs = [(목표, 명령열, 시드)] 를 나란히 돌려 {(목표, 명령열, 시드): 기록}. log 파일에 한 판씩 덧붙인다."""
    left, lock, got = iter(list(dict.fromkeys(jobs))), threading.Lock(), {}
    out = open(log, "a", encoding="utf-8", newline="\n") if log else None

    def work(_):
        with make_env("sc1-openbw") as env:
            while True:
                with lock:
                    j = next(left, None)
                if j is None:
                    return
                r = one(env, "sc1-openbw", *j)
                with lock:
                    got[j] = r
                    if out:
                        out.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")

    try:
        with ThreadPoolExecutor(workers) as ex:
            list(ex.map(work, range(workers)))
    finally:
        if out:
            out.close()
    return got


def read(path):
    """기록 파일을 읽는다. 없으면 빈 목록."""
    path = Path(path)
    if not path.exists():
        return []
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def groups(items, n):
    it = iter(items)
    while part := list(itertools.islice(it, n)):
        yield part
