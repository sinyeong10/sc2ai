"""경량 Python 시뮬레이터(sc1-python) 시험. 게임 파일이 필요 없다.

    python -X utf8 bridge/test_sc1_engine_sim.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import sc1_engine_sim as es  # noqa: E402
import sc1_sim as ss  # noqa: E402
import verify_logic  # noqa: E402
from env import make_env, run_sequence  # noqa: E402
from sc1_config import DEFAULT_MAP  # noqa: E402

N5 = [0, 0, 1, 2, 2, 3, 3, 3, 3, 3]
fails = 0


def check(name, ok, detail=""):
    global fails
    fails += not ok
    print(f"[{'OK' if ok else 'FAIL'}] {name}{' → ' + str(detail) if detail != '' else ''}", flush=True)


def state(sim):
    return json.dumps({k: getattr(sim, k) for k in es.EngineSim.__slots__ if k != "F"}, default=sorted)


def test_data():
    import extract_sc1_units
    if (extract_sc1_units.FORK / extract_sc1_units.SOURCE).exists():
        saved = json.loads((ROOT / "data" / "sc1_units.json").read_text(encoding="utf-8"))
        check("유닛 수치가 서브모듈과 같음", extract_sc1_units.extract() == saved, saved["commit"][:7])
    else:
        print("[건너뜀] 유닛 수치 대조: 서브모듈을 받지 않았다")
    check("맵을 지정하지 않으면 Astral Balance", es.load_profile().map == DEFAULT_MAP)
    try:
        make_env("sc1-python", map="(4)Nowhere.scm")
        ok = False
    except es.NoProfile as e:
        ok = "(4)Nowhere.scm" in str(e) and "record_sc1.py" in str(e) and "calibrate_sc1.py" in str(e)
    check("자료 없는 맵은 만드는 방법을 알리고 멈춤", ok)


def test_rules(F):
    for name, seq, why in (("파일런 없이 게이트", [2], "pylon"), ("게이트 없이 질럿", [1, 3], "Gateway"),
                           ("인구 초과", [0] * 6, "supply")):
        sim = es.EngineSim(F, 5)
        last = [sim.step(a) for a in seq][-1]
        check(f"{name}: 거부하고 이유를 남김", last is None and why in (sim.error or ""), sim.error)

    a = es.EngineSim(F, 5)
    for x in N5[:5]:
        a.step(x)
    before, b = state(a), a.copy()
    for x in N5[5:]:
        b.step(x)
    check("복사본을 진행해도 원본은 그대로", state(a) == before and a.end is None and b.end is not None)
    check("이어서 하면 처음부터 한 것과 같음", (b.times, b.end) == es.simulate(N5, F, 5), b.end)
    check("명령 시각은 늘 증가", all(x < y for x, y in zip(b.times, b.times[1:])), b.times)

    sim = es.EngineSim(F, 9)
    for x in [0, 0, 0, 1, 2, 1] + [3] * 9:
        sim.step(x)
    crowd = max(sum(1 for (d, _), asked in zip(sim.making, sim.times[6:]) if asked <= t < d) for t in range(0, sim.end, 5))
    check("게이트 하나의 큐는 5칸을 넘지 않음", sim.end is not None and crowd <= es.QUEUE, crowd)

    # 하한이 참 하한이어야 전수 탐색이 최선을 놓치지 않는다
    bad = 0
    for seq in ([1, 2, 3, 3], [0, 1, 2, 2, 3, 3, 3], N5, [0, 0, 0, 0, 1, 0, 2, 2, 2, 3, 3, 3, 3]):
        end = es.simulate(seq, F, seq.count(3))[1]
        sim = es.EngineSim(F, seq.count(3))
        for i, x in enumerate(seq):
            bad += sim.lower_bound(strict=True, extra_gates=seq[i:].count(2)) > end
            sim.step(x)
    check("엄격한 하한이 실제 종료를 넘지 않음", bad == 0, bad)


def test_env():
    with make_env("sc1-python") as env:
        runs = [run_sequence(env, 5, N5) for _ in range(2)]
        # 기록에 없는 건물 순서의 자리는 앞서 무엇을 돌렸는지와 상관없이 같아야 한다 (측정값 표를 고쳐 써서 달라진 적이 있다)
        odd = ["1" * p + "2" * g + "1" * q + "2" * h for p in range(1, 7) for g in range(1, 8) for q in range(4) for h in range(4)]
        data = json.loads(es.profile_path(None).read_text(encoding="utf-8"))
        fresh = {o: es.Profile(data).site(o) for o in odd[::40]}
        used = es.Profile(data)
        there = {o: used.site(o) for o in odd}
        check("기록에 없는 건물 순서도 앞서 돌린 판과 상관없이 같은 자리", all(there[o] == s for o, s in fresh.items()) and any(o not in data["sites"] for o in fresh))
        check("두 번 돌려도 같음", runs[0] == runs[1], runs[0][0])
        end, obs = runs[0]
        check("마지막 질럿은 완성될 때 응답 (실행기와 같음)", obs[-1].done and obs[-1].frame == end and obs[-1].state[8] == 5)
        check("결과에 실제로 쓴 맵이 남음", env.info["map"] == DEFAULT_MAP == obs[0].extra["map"])
        o = obs[3]                                        # 0, 0, 1 까지 실행한 관측
        check("건물 비용은 놓일 때 빠짐 (게임 화면과 같음)", 100 <= o.state[0] < 150, o.state[:4])
        env.reset(5)
        o = env.step(3)
        check("불가능한 명령은 accepted=False, done=True", not o.accepted and o.done and bool(o.error), o.error)


def test_no_change(F):
    """한계는 가장 긴 생산·건설 시간(게이트 900)의 1.5배이고, 정상 판의 기다림은 그보다 짧다."""
    check("변화 없는 한계 = 900 x 1.5", es.NO_CHANGE == 1350 == F.no_change, es.NO_CHANGE)
    rows = [json.loads(x) for x in (ROOT / "data" / "sc1_openbw_check.jsonl").read_text(encoding="utf-8").splitlines()]
    bad = [r["seq"] for r in rows if (es.simulate(r["seq"], F, r["target"], r["dragoons"])[1] is None) != (r["end"] is None)]
    failed = sum(r["end"] is None for r in rows)
    check(f"OpenBW {len(rows)}판과 끝남·끊김이 같음 (끊긴 판 {failed})", not bad, bad[:2] or "")


def test_logic():
    """논리 규칙을 끄고 게임 시간 10분을 기다려도 되지 않는 것과 규칙이 막는 것이 똑같아야 한다 (tools/verify_logic.py)."""
    rows = verify_logic.run("sc1-python", verify_logic.basic_cases(5) + verify_logic.full_cases(), 14400, 1)
    kinds = [r[2] for r in rows]
    bad = [(verify_logic.short(r[0]), r[1], r[2]) for r in rows if r[2] in ("오판", "빠짐", "기타")]
    check(f"논리 규칙이 10분 검증과 맞음 ({len(rows)}가지)", not bad and kinds.count("불가능") > 50 and kinds.count("가능") > 500, bad[:3] or "")


def test_commands():
    """가능한 명령 집합이 OpenBW 실측(data/sc1_commands.json)과 같다. 이 시뮬레이터가 다루는 0~3, 5~7 만 본다."""
    data = json.loads((ROOT / "data" / "sc1_commands.json").read_text(encoding="utf-8"))
    bad = []
    with make_env("sc1-python") as env:
        for row in data["rows"]:
            if not set(row["buildings"]) <= {1, 2, 5, 6}:
                continue
            for key, more in (("commands", 0), ("commands_supply_full", 10 if 1 in row["buildings"] else 2)):
                env.reset(99)
                for a in [0] * 3 + row["buildings"] + [0] * more:
                    env.step(a)
                got, want = env.step(8, frames=1900).extra["available"], [a for a in row[key] if a in es.ACTIONS]
                if got != want:
                    bad.append((row["buildings"], key, got, want))
    check("가능한 명령 집합이 OpenBW 실측과 같음", not bad, bad or "")


def test_accuracy(F):
    """OpenBW 로 미리 돌려 둔 판과 비교한다. 자료를 만드는 데 쓰지 않은 명령열이다 (data/sc1_openbw_check.jsonl)."""
    rows = [json.loads(x) for x in (ROOT / "data" / "sc1_openbw_check.jsonl").read_text(encoding="utf-8").splitlines()]
    rows = [r for r in rows if r["end"] is not None]
    err = [abs(es.simulate(r["seq"], F, r["target"], r["dragoons"])[1] - r["end"]) for r in rows]
    mean = sum(err) / len(err)
    check(f"OpenBW {len(rows)}판과의 종료 오차 평균 40프레임 이하", mean <= 40, f"평균 {mean:.1f}, 최대 {max(err)}")
    army = [abs(es.simulate(r["seq"], F, r["target"], r["dragoons"])[1] - r["end"]) for r in rows if r["dragoons"]]
    check(f"드라군이 있는 {len(army)}판은 평균 60프레임 이하 (만든 날 49)", sum(army) / len(army) <= 60, f"평균 {sum(army) / len(army):.1f}")


def test_dragoon(F):
    """가스와 드라군의 규칙."""
    seq = [0, 0, 0, 0, 1, 0, 2, 0, 5, 0, 6, 0, 7]
    times, end = es.simulate(seq, F, 0, 1)
    check("드라군 1기로 끝남", end is not None and len(times) == len(seq), end)
    check("드라군만 목표면 질럿으로는 끝나지 않음", es.simulate([0, 0, 1, 2, 3], F, 0, 1)[1] is None)
    for name, prefix, a, why in (("코어 없이 드라군", [1, 2, 5], 7, "Cybernetics"), ("가스 없이 드라군", [1, 2, 6], 7, "gas"),
                                 ("게이트 없이 코어", [1], 6, "Gateway"), ("가스 두 번", [5], 5, "geyser")):
        sim = es.EngineSim(F, 0, 1)
        for x in prefix:
            sim.step(x)
        check(f"{name}: 거부하고 이유를 남김", sim.step(a) is None and why in sim.error, sim.error)
    sim = es.EngineSim(F, 0, 1)
    for x in seq[:-1]:
        sim.step(x)
    sim._advance(sim.t + 3000)
    gas = sim.vespene
    sim._advance(sim.t + 6000)
    check("가스 일꾼은 3기, 수입은 40.5프레임에 8", sum(p < 0 for p in sim.patch) == 3 and abs((sim.vespene - gas) / 8 - 3000 / 40.5) <= 6, sim.vespene - gas)


def test_search(F):
    top, _ = ss.beam_search(F, 2, width=200, max_gates=2, max_workers=4, sim_cls=es.EngineSim)
    ex, _ = ss.exhaustive(F, 2, 2, 4, sim_cls=es.EngineSim)
    check("빔 탐색의 최선 = 전수 탐색의 최선 (N=2)", top[0][0] == ex[0][0], top[0])
    check("탐색이 돌려준 명령열을 다시 돌리면 같은 종료", es.simulate(top[0][1], F, 2)[1] == top[0][0])


def test_loss():
    """마지막 질럿의 기록 프레임은 종료 시각이라 명령 시각 오차로 세면 안 된다."""
    P = ss.DEFAULT_PARAMS
    seq = [1, 2, 3, 3]
    times, end = ss.simulate(seq, P, 2)
    recorded = times[:-1] + [end]
    check("모형과 똑같은 기록의 손실은 0", ss.loss(P, [(2, seq, recorded, end)]) == 0, ss.loss(P, [(2, seq, recorded, end)]))
    check("다른 명령의 어긋남은 그대로 셈", ss.loss(P, [(2, seq, [times[0] + 30] + recorded[1:], end)]) > 0)


if __name__ == "__main__":
    F = es.load_profile()
    test_data()
    test_rules(F)
    test_env()
    test_no_change(F)
    test_logic()
    test_commands()
    test_accuracy(F)
    test_dragoon(F)
    test_search(F)
    test_loss()
    print("실패", fails)
    sys.exit(1 if fails else 0)
