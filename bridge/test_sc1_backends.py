"""스타1 시뮬레이터 선택 시험.

    python -X utf8 bridge/test_sc1_backends.py            # 전부
    python -X utf8 bridge/test_sc1_backends.py python     # 게임이 필요 없는 것만
    python -X utf8 bridge/test_sc1_backends.py openbw     # OpenBW 를 띄우는 것만 (빌드와 MPQ 필요). units 와 bases 도 여기에 든다
    python -X utf8 bridge/test_sc1_backends.py units      # 프로토스의 모든 유닛을 뽑는 시험만
    python -X utf8 bridge/test_sc1_backends.py bases      # 멀티와 큰 병력 시험만
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))
import openbw_backend as ob  # noqa: E402
import sc1_config as cfg  # noqa: E402
import verify_logic  # noqa: E402
from env import make_env, run_sequence  # noqa: E402
from sc1_tech import MAKER, NAME, PARTS, TIME, UNITS, chain  # noqa: E402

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


def play(env, target, seq):
    obs = [env.reset(target)]
    for a in seq:
        obs.append(env.step(a))
        if obs[-1].done:
            break
    return obs


def test_failures(name):
    """동작하지 않는 명령은 판을 끝낸다. 두 시뮬레이터에 똑같이 적용한다."""
    def refused(obs, seq, word):
        o = obs[-1]
        return len(obs) == len(seq) + 1 and not o.accepted and o.done and o.end_frame is None and word in (o.error or "")

    with make_env(name) as env:
        # 논리적으로 불가능: 돈이 모이기를 기다리지 않고 바로 끝낸다
        for what, seq, word in (("게이트 없이 질럿", [3], "Gateway"), ("파일런만 있고 게이트 없이 질럿", [0, 1, 3], "Gateway"),
                                ("파일런 없이 게이트", [2], "no pylon"), ("파일런 없이 인구가 찬 채 일꾼", [0] * 6, "supply"),
                                ("인구가 찬 채 질럿", [0, 0, 0, 1, 2] + [3] * 6, "supply")):
            obs = play(env, 8, seq)
            waited = obs[-1].frame - obs[-2].frame
            check(f"{name}: {what} → 바로 종료", refused(obs, seq, word) and waited <= 2, f"{obs[-1].error}, {waited}프레임 뒤")
        o = env.step(0)
        check(f"{name}: 끝난 판은 명령을 받지 않음", not o.accepted and o.done and o.error == "episode already finished", o.error)
        for a, word in ((99, "unknown action 99"), (9, "ended by agent")):
            check(f"{name}: 행동 {a} → 종료", refused(play(env, 5, [0, a]), [0, a], word))
        seq = [0, 0, 1] + [2] * 5                              # 파일런 하나에는 게이트 4개까지 들어간다
        obs = play(env, 5, seq)
        waited = obs[-1].frame - obs[-2].frame
        check(f"{name}: 게이트 놓을 자리가 없으면 변화 없는 시간으로 종료", refused(obs, seq, "no change for 1350 frames (waiting: no build tile") and waited >= 1350,
              f"{obs[-1].error}, {waited}프레임 뒤")
        env.reset(5)
        first, waited, after = env.step(0), env.step(8, frames=900), env.step(1)
        check(f"{name}: 행동 8 은 기다리기만 함", waited.accepted and not waited.done and waited.frame == first.frame + 901
              and after.frame == waited.frame + 1, (first.frame, waited.frame, after.frame))
        end, _ = run_sequence(env, 5, N5)
        check(f"{name}: 실패한 뒤에도 다음 판은 정상", end is not None, end)
    # 논리로 걸러지지 않는 것은 변화가 없는 시간으로 끝낸다. 한계를 줄여 정상적인 기다림(첫 파일런의 미네랄)을 멈춘 것처럼 만든다
    with make_env(name, no_change_frames=100) as env:
        obs = play(env, 5, [1])
        check(f"{name}: 변화가 없으면 종료", refused(obs, [1], "no change for 100 frames") and obs[-1].frame == 100, (obs[-1].error, obs[-1].frame))


def test_available(name):
    """지금 고를 수 있는 명령. 돈은 따지지 않고, 짓는 중인 건물은 있는 것으로 본다(완성을 기다렸다가 실행된다)."""
    has_nexus = name == "sc1-openbw"                           # sc1-python 에는 넥서스 명령이 없다
    def listed(o):                                             # 가스·테크를 뺀 기본 명령
        return [a for a in o.extra["available"] if a in (0, 1, 2, 3, 4)]
    nexus = [4] if has_nexus else []
    with make_env(name) as env:
        o = env.reset(8)
        check(f"{name}: 처음에는 일꾼·파일런·넥서스", listed(o) == [0, 1] + nexus and o.extra["ready"] == [0], (o.extra["available"], o.extra["ready"]))
        o = play(env, 8, [0] * 5)[-1]
        check(f"{name}: 인구가 가득 차면 파일런·넥서스", listed(o) == [1] + nexus, o.extra["available"])
        o = env.step(1)
        check(f"{name}: 파일런을 시키면 일꾼과 게이트가 추가", listed(o) == [0, 1, 2] + nexus and o.extra["ready"] == [], o.extra["available"])
        o = env.step(2)
        check(f"{name}: 게이트를 시키면 질럿이 추가되고, 완성 전에는 바로 되지 않음", listed(o) == [0, 1, 2, 3] + nexus and 3 not in o.extra["ready"], o.extra["available"])
        o = env.step(8, frames=1200)
        check(f"{name}: 게이트가 완성되고 돈이 있으면 질럿이 바로 가능", listed(o) == [0, 1, 2, 3] + nexus and 3 in o.extra["ready"], o.extra["available"])
        for _ in range(4):
            o = env.step(3)
        check(f"{name}: 인구가 다시 차면 일꾼과 질럿이 빠짐", listed(o) == [1, 2] + nexus, o.extra["available"])
        # 한 판을 따라가며: ready 면 바로 실행되고 아니면 기다린다. 목록에 없던 것이 바로 실행되면 안 된다
        bad, o = [], env.reset(5)
        for i, a in enumerate(N5[:-1]):
            before, o = o, env.step(a)
            if (a in before.extra["ready"]) != (o.frame - before.frame <= 1) or a not in before.extra["available"]:
                bad.append((i, a, before.frame, o.frame, before.extra["ready"]))
        o = env.step(3)
        check(f"{name}: 한 판 내내 목록과 실제 실행이 같음", not bad and o.done, bad or "")
        check(f"{name}: 끝난 판에는 가능한 명령이 없음", o.extra["available"] == o.extra["ready"] == [])


def test_openbw_logic():
    """논리 규칙을 게임 시간 10분으로 검증하는 도구의 일부를 돌린다. 전체는 tools/verify_logic.py."""
    cases = [([], 2), ([], 3), ([1], 3), ([0] * 5, 0), ([0] * 5 + [1], 0), ([0, 0, 1] + [2] * 5, 2), ([1, 5], 5), ([1, 2], 7),
             ([0] * 5 + [4], 0),                                        # 넥서스도 인구를 준다
             ([0] * 4 + [1, 2, 5, 6, 10], 11)]                          # 시타델이 파일런과 겹친 자리를 골라 영영 안 지어지던 것
    want = ["불가능"] * 4 + ["가능", "논외"] + ["불가능"] * 2 + ["가능"] * 2
    rows = verify_logic.run("sc1-openbw", cases, 14400, 5)
    bad = [(verify_logic.short(r[0]), r[1], r[2], r[6]) for r, w in zip(rows, want) if r[2] != w]
    check(f"논리 규칙 {len(cases)}가지가 10분 검증과 맞음", not bad, bad or "")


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
    """끝 프레임만이 아니라 모든 유닛의 기록이 같아야 한다. 어긋남은 프로세스 60개 중 하나꼴로 드물게 났으므로 프로세스를 여럿 띄운다."""
    n = 24
    with tempfile.TemporaryDirectory() as d, ThreadPoolExecutor(6) as ex:
        jobs = [ex.submit(trace_run, str(Path(d) / f"{k}.jsonl"), None if k < n else k) for k in range(n + 4)]
        runs = [j.result() for j in jobs]
    same = {r for run in runs[:n] for r in run}
    check(f"새 프로세스 {n}개 × 2판의 유닛 기록이 모두 같음", len(same) == 1, f"{len(same)}가지")
    check("시드를 바꾸면 시작 방향이 바뀜", len({run[0][0] for run in runs[7:]}) == 5)
    check("바꾼 시드도 되풀이하면 같음", all(run[0] == run[1] for run in runs[8:]))


def test_openbw_ports():
    """한꺼번에 띄운 게임은 서로 다른 포트를 연다. 예전엔 미리 고른 빈 포트가 겹칠 수 있었다."""
    with ThreadPoolExecutor(8) as ex:
        envs = list(ex.map(lambda _: make_env("sc1-openbw"), range(8)))
    try:
        ports = {e.port for e in envs}
        check("동시에 띄운 게임 8개의 포트가 모두 다름", len(ports) == 8, sorted(ports))
    finally:
        for e in envs:
            e.close()


def test_openbw_stuck_builder():
    """덩이 사이의 틈에서 캐던 일꾼은 건설 명령을 받으면 빠져나오지 못할 때가 있다. 600프레임을 기다리지 않고 다른 일꾼을 보내야 한다."""
    with make_env("sc1-openbw") as env:
        env.reset(5, seed=1)
        for a in (0, 0, 0, 1, 0, 0, 2, 3, 1, 2, 2):      # 마지막 게이트의 일꾼이 (139, 2612) 에 갇힌다
            o = env.step(a)
        asked = o.frame
        o = env.step(8, frames=200)
        t = o.extra
        check("갇힌 건설 일꾼을 바꿔 200프레임 안에 놓음", not t["gateways_pending_elapsed"] and len(t["gateways_building"]) == 2, (asked, t["gateways_building"], t["gateways_pending_elapsed"]))
        o = env.step(8, frames=700)
        t = o.extra
        check("갇혔던 일꾼이 뒤늦게 하나 더 짓지 않음", t["gateways_ready"] + len(t["gateways_building"]) == 3, (t["gateways_ready"], t["gateways_building"]))
        # 고치기 전의 완성 시각: 5630, 5600, 8934
        for why, seq, limit in (("가다가 갇힌 건설 일꾼도 바꿈", "0100002202506777", 5610), ("가스 일꾼 3기가 모두 감", "001000202256777", 5450),
                                ("막 비는 게이트를 두고 다른 줄에 세우지 않음", "005012637021007777", 8700)):
            seq = list(map(int, seq))
            end, _ = run_sequence(env, seq.count(3), seq, dragoons=seq.count(7), seed=1)
            check(why, end is not None and end < limit, end)


def unit_line(unit, n):
    """유닛 n 기를 뽑는 단순한 명령열: 일꾼, 필요한 건물, 넉넉한 파일런, 유닛. 최적화하지 않는다."""
    need, part = chain([unit]), PARTS.get(unit)
    techs = [a for a in (2, 5, 6, 21, 18, 10, 11, 19, 20, 22, 23) if a in need]
    return [0] * 4 + [1] + [0] * 3 + techs[:3] + [1] * (1 + n) + techs[3:] + ([part] * 2 * n if part else []) + [unit] * n


def test_openbw_units():
    """모든 유닛이 실제로 나오는가. 선행 관계(sc1_tech.py)가 하나라도 틀리면 엔진이 받지 않는다."""
    def one(unit):
        out = []
        with make_env("sc1-openbw") as env:
            o = env.reset(0, units={unit: 2}, seed=1)
            for a in unit_line(unit, 2):
                o = env.step(a)
                if o.done or not o.accepted:
                    break
            made = o.extra["units"].get(NAME[unit], {}) if o.extra else {}
            out.append((NAME[unit], o.end_frame, o.error, made.get("done")))
            if unit in MAKER:                                  # 만드는 건물이 없으면 바로 거절한다
                env.reset(0, units={unit: 1}, seed=1)
                o = env.step(unit)
                out.append((NAME[unit] + " 건물 없이", None if o.accepted else 1, o.error, 2))
        return out

    with ThreadPoolExecutor(8) as ex:
        rows = [r for x in ex.map(one, UNITS) for r in x]
    bad = [r for r in rows if not r[1] or r[3] != 2]
    check(f"유닛 {len(UNITS)}종이 2기씩 나오고, 건물이 없으면 거절", not bad and len(rows) == 2 * len(UNITS) - len(PARTS), bad or "")
    with make_env("sc1-openbw") as env:
        for text in ("99:1", "12:0", "2:1", "abc"):
            check(f"잘못된 목표 '{text}' 는 오류", raises(RuntimeError, lambda: env._call({"type": "reset", "target": 0, "units": text, "id": 0}) and env.reset(0), "target"))
        # 건물의 남은 시간: 소환(71프레임)까지 세어, 말한 프레임에 완성되는가
        o = play(env, 9, [0, 0, 0, 1, 2])[-1]
        o = env.step(8, frames=300)
        left = o.extra["buildings"]["gateway"]["building"][0]
        before, after = env.step(8, frames=left - 3), env.step(8, frames=3)
        ready = lambda o: o.extra["buildings"]["gateway"]["ready"]
        check("게이트의 남은 시간이 실제와 맞음", (ready(before), ready(after)) == (0, 1), (left, ready(before), ready(after)))


def test_openbw_laid():
    """지은 순서를 관측에 싣는다. 명령만 나간 건물도 든다."""
    with make_env("sc1-openbw") as env:
        o = play(env, 9, [0, 0, 0, 1, 2, 5, 6, 0, 0, 10, 2])[-1]
        check("지은 순서: 게이트, 코어, 시타델, 게이트", o.extra["laid"] == "BSSB", o.extra["laid"])


def test_openbw_last():
    """만들고 있는 유닛마다 언제 나오는지를 종류별로 싣는다. 게이트 하나에 질럿, 드라군이 줄 서 있으면 드라군은 둘의 시간만큼 뒤다."""
    with make_env("sc1-openbw") as env:
        o = play(env, 9, [0, 0, 0, 1, 2, 5, 0, 0, 6, 0, 1, 3, 7])[-1]
        u = o.extra["units"]
        check("유닛마다 나올 때까지의 시간", "last" not in u["reaver"] and u["dragoon"]["in_production"] == 1 and u["dragoon"]["last"] == max(o.extra["lines"]["gateway"]) > TIME[7]
              and u["zealot"]["last"] == u["dragoon"]["last"] - TIME[7], (u["zealot"], u["dragoon"], o.extra["lines"]))


def test_openbw_merge():
    """템플러 여럿을 연달아 합쳐도 서로 막혀 멈추지 않는다. 합치러 가는 템플러는 공격 명령을 받지 않는다."""
    def one(job):
        whole, extra, attack = job
        with make_env("sc1-openbw") as env:
            env.reset(0, units={whole: 2}, seed=1)
            o = None
            for a in [0] * 4 + [1] + [0] * extra + [2, 5, 6, 1, 10, 11, 1, 1] + [PARTS[whole]] * 4:
                o = env.step(a)
            while o.extra["units"][NAME[PARTS[whole]]]["done"] < 4 and o.accepted:      # 넷이 다 나온 뒤부터 잰다
                o = env.step(8, frames=200)
            if whole not in o.extra["ready"]:
                return job, "ready 에 없음"
            at = o.frame
            env.step(whole)
            if attack:
                env._call({"type": "army", "op": "attack"})
            o = env.step(whole)
            t, u = o.extra["units"][NAME[PARTS[whole]]], o.extra["units"][NAME[whole]]
            return job, o.end_frame and o.end_frame - at, o.error, (u["done"], t["done"], t["dead"], t["merged"])

    with ThreadPoolExecutor(6) as ex:
        rows = list(ex.map(one, [(w, k, t) for w in PARTS for k, t in ((0, False), (2, True), (3, False))]))
    bad = [r for r in rows if len(r) < 4 or not r[1] or r[1] > 1200 or r[3] != (2, 0, 0, 4)]
    with make_env("sc1-openbw", start_player=1) as env:        # 두 게이트 사이에서 한쪽이 흔들리며 다가가지 못하던 판
        env.reset(0, units={31: 1}, seed=1)
        for a in (0, 0, 0, 1, 0, 2, 5, 0, 6, 0, 10, 2, 11, 12, 12, 31):
            o = env.step(a)
        check("P2 에서 떨어져 나온 템플러 둘도 합침", o.end_frame is not None and o.end_frame < 7300, o.end_frame or o.error)
    check("템플러 넷을 연달아 합쳐 아콘 둘, 다크아콘 둘. 죽은 것으로 세지 않음", not bad, bad or [r[1] for r in rows])


def test_openbw_pacing_builder():
    """멈추지 않고 한자리를 맴도는 건설 일꾼도 바꾼다. P2 에서 파일런 하나에 600프레임을 잃었다."""
    with make_env("sc1-openbw", start_player=1) as env:
        o = env.reset(0, units={27: 1}, seed=1)
        for a in (0, 0, 0, 1, 5, 2, 0, 6, 0, 0, 10, 0, 0, 0, 11, 1, 12, 2, 12, 12, 12, 12, 12, 1):
            o = env.step(a)
        asked, o = o.frame, env.step(8, frames=450)
        check("맴도는 건설 일꾼을 바꿔 450프레임 안에 놓음 (예전에는 670)", len(o.extra["buildings"]["pylon"]["building"]) == 1, (asked, o.extra["watches"]))


def test_openbw_bases():
    """멀티 넷을 모두 편다. 막 완성된 기지도 덩이를 모두 알리고, 여섯째 넥서스는 자리가 없다(적의 본진은 자리가 아니다)."""
    def one(start):
        new = {}
        with make_env("sc1-openbw", start_player=start) as env:
            o = env.reset(1000, seed=1)
            for a in [0] * 4 + [1] + [0] * 8 + [4] + [0] * 2 + [1] + [0] * 4 + [4, 1] + [0] * 8 + [4] + [0] * 4 + [4]:
                o = env.step(a)
            while o.frame < 12000 and sum(b["done"] for b in o.extra["bases"]) < 5:
                o = env.step(8, frames=20)
                for b in o.extra["bases"]:
                    if b["done"]:
                        new.setdefault((b["x"], b["y"]), (o.frame, b["patches"], min(b["left"])))
            five = o
            o = env.step(8, frames=600)
            return five.frame, new, [b["workers"] for b in o.extra["bases"]], 4 in o.extra["available"], env.step(4)

    with ThreadPoolExecutor(2) as ex:
        rows = list(ex.map(one, (0, 1)))
    check("기지 다섯을 9,200프레임 안에 폄 (예전에는 셋째부터 10,700)", all(len(r[1]) == 5 and r[0] < 9200 for r in rows), [r[0] for r in rows])
    check("막 완성된 기지도 덩이를 모두 알림", all(sorted(p for _, p, _ in r[1].values()) == [5, 5, 8, 8, 8] and sorted(least for *_, least in r[1].values())[1] > 1400 for r in rows), [r[1] for r in rows])
    check("일꾼 34기가 앞의 기지부터 덩이마다 2기씩 나뉨", all(r[2] == [16, 16, 2, 0, 0] for r in rows), [r[2] for r in rows])
    check("여섯째 넥서스는 자리가 없음", all(not r[3] and not r[4].accepted and "no expansion site" in r[4].error for r in rows), [(r[3], r[4].error) for r in rows])


def test_openbw_two_gas():
    """가스 건물 둘이 비슷한 때 완성돼도 각각 3기로 캔다. 예전에는 둘째가 첫째로 가던 일꾼을 다시 뽑아 한쪽이 1기로 캤다 (2026-12-23)."""
    with make_env("sc1-openbw", start_player=0) as env:
        o = env.reset(1000, seed=1)
        for a in [0] * 4 + [1] + [0] * 6 + [5, 4] + [0] * 4 + [1, 4, 0, 0, 4, 1] + [0] * 4:
            o = env.step(a)
        while sum(b["done"] and b["geysers"] > 0 for b in o.extra["bases"]) < 3:
            o = env.step(8, frames=50)
        for _ in range(2):
            o = env.step(5)
        while o.frame < 11500:
            o = env.step(8, frames=50)
        a, o = o, env.step(8, frames=1500)
    left = [[x.extra["buildings"]["assimilator"]["left"][k] for x in (a, o)] for k in range(3)]
    rate = [(x - y) / (o.frame - a.frame) for x, y in left]
    check("가스 건물 셋이 모두 3기로 캠 (프레임마다 0.18 넘게)", len(rate) == 3 and min(rate) > 0.18, [round(r, 3) for r in rate])


def test_openbw_crowd():
    """유닛이 많아도 게이트 앞이 막히지 않고, 인구 200까지 파일런을 지을 자리가 있다. 예전에는 드라군 60기 남짓에서 멈췄다."""
    def one(job):
        start, units, seq = job
        with make_env("sc1-openbw", start_player=start) as env:
            o = env.reset(0, units=units, seed=1)
            for a in seq:
                o = env.step(a)
                if o.done or not o.accepted:
                    break
            return o.end_frame or (o.error, o.frame, o.extra["buildings"]["pylon"], {k: v["done"] for k, v in o.extra["units"].items() if v["done"]})

    dragoons = [0] * 4 + [1] + [0] * 4 + [2, 5, 0, 0, 4, 6, 0, 0, 1, 2, 0, 0, 2, 0, 0, 1, 0, 0, 0, 0] + [1] + ([7] * 4 + [1]) * 17 + [7] * 2
    zealots = [0] * 4 + [1] + [0] * 5 + [2, 0, 2, 0, 1, 2, 0, 1] + ([3] * 4 + [1]) * 20
    with ThreadPoolExecutor(4) as ex:
        rows = list(ex.map(one, [(s, {a: q.count(a)}, q) for s in (0, 1) for a, q in ((7, dragoons), (3, zealots))]))
    check("드라군 70, 질럿 80이 모두 나옴", all(isinstance(r, int) for r in rows), rows)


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
        test_failures("sc1-python")
        test_available("sc1-python")
    if {"openbw", "units"} & {*which}:
        test_openbw_units()
        test_openbw_laid()
        test_openbw_last()
        test_openbw_merge()
        test_openbw_pacing_builder()
    if {"openbw", "bases"} & {*which}:
        test_openbw_bases()
        test_openbw_two_gas()
        test_openbw_crowd()
    if "openbw" in which:
        test_openbw()
        test_failures("sc1-openbw")
        test_available("sc1-openbw")
        test_openbw_logic()
        test_openbw_repeat()
        test_openbw_ports()
        test_openbw_stuck_builder()
    print("실패", fails)
    sys.exit(1 if fails else 0)
