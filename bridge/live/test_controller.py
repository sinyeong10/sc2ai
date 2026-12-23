"""가짜 실행기로 제어 루프 시험. py -X utf8 bridge/live/test_controller.py

시나리오: (1) z2 → 완료, (2) r 150 뒤 z1 은 예비 유지, (3) 요청 실패(강제) → 재계획, (4) 사람이 성채를 지으면 목표 완료,
(5) 건물 손실 → 재계획, (6) 사람이 돈을 쓰면 예비 해제, (7) 일꾼 목표 자동 보충,
(8) 건물은 놓여야 완료이고 명령된 건물은 다시 계획하지 않음, (9) 제어 루프 재시작 뒤 상태 복원(중복 없음),
(10) 다른 게임의 상태는 복원하지 않음, (11) 건물 목표는 주기·늦어짐 재계획 없음, (12) 집결지 명령, (13) 재보정 상수 적용,
(15) 모든 유닛의 이름과 계획, (16) 처음부터 캐리어와 아콘까지, (17) 멀티에서는 최적화 없는 순서.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sc1_sim as ss  # noqa: E402
from live.controller import Controller  # noqa: E402
from live.fake_executor import FakeExecutor  # noqa: E402
from live.intents import parse_text  # noqa: E402

P = dict(ss.DEFAULT_PARAMS)
fails = 0


def check(cond, msg):
    global fails
    print(("[OK] " if cond else "[FAIL] ") + msg)
    if not cond:
        fails += 1


def run(ctrl, ex, ticks, intents_at=None):
    intents_at = intents_at or {}
    for i in range(ticks):
        its = [parse_text(t) for t in intents_at.get(i, [])]
        ctrl.tick(its)
        ex.advance(12)


# (1)(2)(7)
ex = FakeExecutor(build_delay=60)
ex.workers, ex.minerals = 12, 400
ex.buildings["pylon"]["ready"] = 2; ex.supply_total = 25
ex.buildings["gateway"]["ready"] = 1
logs = []
ctrl = Controller(ex, P, log=lambda s: logs.append(s) or print(s), beam=300)
run(ctrl, ex, 150, {0: ["z2", "r 150", "z1"]})
check(ex.units["zealot"] >= 3, f"질럿 3기 생산됨 ({ex.units['zealot']})")
check(ex.reserve == (150, 0), f"예비 150 적용 ({ex.reserve})")
check(ex.workers > 12, f"일꾼 목표 자동 보충 ({ex.workers})")
check(any("[완료] zealot2" in s for s in logs) and any("[완료] zealot1" in s for s in logs), "두 묶음이 순서대로 완료")

# (3) 강제 실패 → 재계획 (게이트 요청만 실패하게)
ex = FakeExecutor(build_delay=60, fail_actions={2})
ex.workers, ex.minerals = 12, 500
ex.buildings["pylon"]["ready"] = 2; ex.supply_total = 25
logs = []
ctrl = Controller(ex, P, log=lambda s: logs.append(s) or print(s), beam=300)
run(ctrl, ex, 12, {0: ["z1"]})
check(any("[실패]" in s for s in logs) and any("재계획" in s for s in logs), "요청 실패가 재계획을 일으킴")

# (4) 사람이 성채를 지으면 목표 완료
ex = FakeExecutor(build_delay=60)
ex.workers, ex.minerals, ex.gas = 14, 600, 300
ex.buildings["pylon"]["ready"] = 2; ex.supply_total = 25
ex.buildings["gateway"]["ready"] = 1; ex.buildings["core"]["ready"] = 1; ex.buildings["assimilator"]["ready"] = 1
logs = []
ctrl = Controller(ex, P, log=lambda s: logs.append(s) or print(s), beam=300)
ctrl.tick([parse_text("i")])        # 성채 1 목표
ex.human_builds("citadel")           # 사람이 먼저 지음
ex.cancel()                          # (실행기 쪽 요청은 아직 queued 였다고 가정)
ctrl.tick([]); ex.advance(12); ctrl.tick([])
check(any("[완료] citadel1" in s for s in logs), "사람이 지은 성채로 목표 완료")

# (5) 건물 손실 → 재계획
ex = FakeExecutor(build_delay=60)
ex.workers, ex.minerals = 12, 120
ex.buildings["pylon"]["ready"] = 2; ex.supply_total = 25
ex.buildings["gateway"]["ready"] = 2
logs = []
ctrl = Controller(ex, P, log=lambda s: logs.append(s) or print(s), beam=300)
ctrl.tick([parse_text("z6")]); ex.advance(12)
ex.human_loses_building("gateway")
ctrl.tick([]); ex.advance(12); ctrl.tick([])
check(any("lost_building" in s for s in logs), "건물 손실이 재계획을 일으킴")

# (6) 사람이 돈을 쓰면 예비 해제
ex = FakeExecutor(build_delay=60)
ex.workers, ex.minerals = 12, 500
ex.buildings["pylon"]["ready"] = 2; ex.supply_total = 25
logs = []
ctrl = Controller(ex, P, log=lambda s: logs.append(s) or print(s), beam=300)
ctrl.tick([parse_text("r 200")]); ex.advance(12); ctrl.tick([]); ex.advance(12); ctrl.tick([])
ex.human_spends(300)
ctrl.tick([])
check(ex.reserve == (0, 0) and any("[예비 해제]" in s for s in logs), f"사람 소비로 예비 해제 ({ex.reserve})")

# (8) 건물은 놓여야 완료. 일꾼이 가는 중(pending)이면 아직이고, 그동안 같은 건물을 또 계획하지 않는다
ex = FakeExecutor(build_delay=120)
ex.workers, ex.minerals = 12, 400
ex.buildings["pylon"]["ready"] = 2; ex.supply_total = 25
logs = []
ctrl = Controller(ex, P, log=lambda s: logs.append(s) or print(s), beam=300)
ctrl.tick([parse_text("p1")]); ex.advance(12)
ctrl.tick([]); ex.advance(12)
pend = [r for r in ex.requests if r["action"] == 1 and r["state"] == "issued"]
check(len(pend) == 1 and not any("[완료] pylon1" in s for s in logs), f"명령만 나간 파일런은 완료가 아님 (issued {len(pend)})")
for _ in range(12):
    ctrl.tick([]); ex.advance(12)
n_pylon_req = sum(1 for r in ex.requests if r["action"] == 1 and r.get("reason") != "cancelled")
check(any("[완료] pylon1" in s for s in logs) and n_pylon_req == 1, f"놓인 뒤 완료, 파일런 요청 1개 ({n_pylon_req})")

# (9) 제어 루프 재시작 뒤 상태 복원: 큐·목표 기준값·예비를 이어 받고 중복 생산하지 않는다
import os, tempfile  # noqa: E402
tmpdir = tempfile.mkdtemp()
state = os.path.join(tmpdir, "state.json")
ex = FakeExecutor(build_delay=60)
ex.workers, ex.minerals = 12, 160
ex.buildings["pylon"]["ready"] = 2; ex.supply_total = 25
ex.buildings["gateway"]["ready"] = 1
logs = []
ctrl = Controller(ex, P, log=lambda s: logs.append(s) or print(s), beam=300, state_file=state)
run(ctrl, ex, 3, {0: ["z2", "r 100", "z1", "wt 14"]})
z_before = ex.units["zealot"]
ctrl2 = Controller(ex, P, log=lambda s: logs.append(s) or print(s), beam=300, state_file=state)
ctrl2.snap = ex.observe()
ok = ctrl2.restore_state(ctrl2.snap)
check(ok and ctrl2.goal is not None and ctrl2.goal.describe() == "zealot2" and len(ctrl2.queue) == 2 and ctrl2.worker_target == 14
      and not ctrl2.worker_target_auto, f"복원: 목표 {ctrl2.goal.describe() if ctrl2.goal else '-'}, 큐 {len(ctrl2.queue)}, 일꾼 목표 {ctrl2.worker_target}")
check(ctrl2.goal.baseline == ctrl.goal.baseline, f"복원: 기준값 유지 ({ctrl2.goal.baseline})")
run(ctrl2, ex, 200)
check(z_before >= 1 and ex.units["zealot"] == 3, f"복원 뒤 질럿 합계 3 (복원 전 {z_before}, 끝 {ex.units['zealot']})")
check(ex.reserve == (100, 0), f"복원 뒤 예비 적용 ({ex.reserve})")
check(any("restored" in s for s in logs), "복원 뒤 지금 상태에서 다시 계획")

# (10) 다른 게임(game_id 다름)의 상태는 복원하지 않는다
ex_new = FakeExecutor(build_delay=60, game_id="fake-2")
ctrl3 = Controller(ex_new, P, log=lambda s: None, beam=300, state_file=state)
check(not ctrl3.restore_state(ex_new.observe()), "다른 게임의 상태는 복원 안 함")

# (11) 건물 목표: 돈이 모자라 오래 기다려도 주기·늦어짐 재계획으로 요청을 취소·재요청하지 않는다
ex = FakeExecutor(build_delay=60)
ex.workers, ex.minerals = 1, 0
ex.buildings["pylon"]["ready"] = 2; ex.supply_total = 25
logs = []
ctrl = Controller(ex, P, log=lambda s: logs.append(s) or print(s), beam=300)
ctrl.worker_target_auto, ctrl.worker_target = False, 0
run(ctrl, ex, 150, {0: ["g3"]})
check(not any(("periodic" in s or "late" in s) for s in logs if "[계획]" in s), "건물 목표: 주기·늦어짐 재계획 없음")
check(sum(1 for s in logs if "[계획]" in s) == 1, f"건물 목표: 계획 1번 ({sum(1 for s in logs if '[계획]' in s)})")

# (12) 집결지 명령
ex = FakeExecutor(build_delay=60)
logs = []
ctrl = Controller(ex, P, log=lambda s: logs.append(s) or print(s), beam=300)
ctrl.tick([parse_text("rally")]); ctrl.tick([parse_text("rally off")])
check(ex.rally_mode == "off" and any("[집결지] here" in s for s in logs), f"집결지 명령 ({ex.rally_mode})")

# (13) 재보정 상수 적용
import json  # noqa: E402
import expansion_estimate as ee  # noqa: E402
from live import planner, refit  # noqa: E402
pp = os.path.join(tmpdir, "params.json")
with open(pp, "w", encoding="utf-8") as f:
    json.dump({"P": {"gate": 1077}, "EXTRA": {"core": 999}, "FORGE_FRAMES": 700, "GAS_PER_BASE": 0.2}, f)
keep = (dict(ee.EXTRA), planner.FORGE_FRAMES, ee.GAS_PER_BASE)
P2 = dict(P)
ch = refit.apply_params(pp, P2)
check(P2["gate"] == 1077 and ee.EXTRA["core"][2] == 999 and planner.FORGE_FRAMES == 700 and ee.GAS_PER_BASE == 0.2 and len(ch) == 4,
      f"재보정 상수 적용 ({ch})")
ee.EXTRA.clear(); ee.EXTRA.update(keep[0]); planner.FORGE_FRAMES, ee.GAS_PER_BASE = keep[1], keep[2]

# (14) 일꾼 목표 자동 = 덩이 3배수 + 가스 3. 맨 앞 명령이 선행 건물을 기다리면(뒤 명령 사유는 빈칸) 일꾼 보충은 계속
ex = FakeExecutor(build_delay=60)
ex.workers, ex.minerals = 12, 2000
ex.buildings["pylon"]["ready"] = 4; ex.supply_total = 41
ex.buildings["assimilator"]["ready"] = 1
logs = []
ctrl = Controller(ex, P, log=lambda s: logs.append(s) or print(s), beam=300)
ctrl.tick([])
check(ctrl.worker_target == 27, f"일꾼 목표 자동 3배수 + 가스 ({ctrl.worker_target})")
ex.requests = [{"id": 900, "action": 12, "state": "queued", "reason": "Protoss_Templar_Archives not complete", "frame_in": 0, "issued_frame": -1, "done_frame": -1, "place_at": 0},
               {"id": 901, "action": 12, "state": "queued", "reason": "", "frame_in": 0, "issued_frame": -1, "done_frame": -1, "place_at": 0}]
ex.fail_actions = {12}  # 가짜 실행기가 이 요청을 처리하지 않게 (대기 유지)
for r in ex.requests:
    r["action"] = 12
before = ex.workers
ctrl2 = Controller(ex, P, log=lambda s: logs.append(s) or print(s), beam=300)
snap = ex.observe()
ctrl2.snap = snap
ctrl2.fill_workers(snap)
check(any(r["action"] == 0 for r in ex.requests), "맨 앞이 선행 건물 대기면 뒤 빈칸 사유와 상관없이 일꾼 요청")

# (15) 모든 유닛: 말로 시키면 그 유닛의 계획이 나오고, 계획에는 빠진 건물이 다 들어 있다
from live.intents import ARMY, BUILDINGS, EXEC_ACTION, UNIT_WORDS  # noqa: E402
from sc1_tech import chain  # noqa: E402

words = [w for v in UNIT_WORDS.values() for w in v]
check(len(words) == len(set(words)), "낱말 하나가 두 가지를 뜻하지 않음")
got = {u: parse_text(f"{UNIT_WORDS[u][0]} 2") for u in ARMY}
check(all(i.unit == u and i.count == 2 for u, i in got.items()), f"유닛 {len(ARMY)}종의 한국어 이름을 알아들음 ({[u for u, i in got.items() if i.unit != u]})")
fresh = FakeExecutor().observe()
two = {**fresh, "bases": fresh["bases"] * 2, "buildings": {**fresh["buildings"], "nexus": {"ready": 2, "building": [], "pending": []}}}
bad = []
for u in ARMY:
    a = EXEC_ACTION[u]
    for snap, want in ((fresh, ("formula",)), (two, ("chain", "beam"))):
        p = planner.plan_goal(P, snap, u, 2, {"beam": 60, "planner": "formula"})
        if not p.reason.startswith(want) or p.actions.count(a) != 2 or not chain([a]) <= set(p.actions) or p.seconds > 5:
            bad.append((u, p.reason, p.actions, round(p.seconds, 1)))
check(not bad, f"모든 유닛의 계획에 필요한 건물이 다 있음. 본진 하나는 수식, 멀티는 빔이나 순서만 ({bad})")

# 기다리는 스타게이트의 값과 커세어의 인구를 일꾼 보충이 쓰지 않는다 (비용 표에 새 명령이 빠져 커세어 2기가 900프레임 늦었다)
from sc1_tech import NAME  # noqa: E402
from live.controller import COST, UNIT_KEY  # noqa: E402

check(set(NAME) <= set(COST) and all(COST[a] or NAME[a].endswith("archon") for a in NAME) and set(UNIT_KEY) == set(BUILDINGS), "비용 표와 건물 표에 모든 명령이 있음")
for minerals, total, want, why in ((400, 33, 0, "대기 명령의 값만큼만 있으면"), (900, 17, 0, "인구가 대기 유닛 몫만 남으면"), (900, 33, 1, "돈과 인구가 남으면")):
    ex = FakeExecutor()
    ex.workers, ex.supply_used, ex.supply_total, ex.minerals = 10, 15, total, minerals
    ex.buildings["pylon"]["ready"] = (total - 9) // 8
    ctrl = Controller(ex, P, log=lambda s: None, beam=60)
    ex.requests = [{"id": 900 + k, "action": a, "state": "queued", "reason": "Protoss_Cybernetics_Core not complete" if k == 0 else "", "frame_in": 0, "issued_frame": -1, "done_frame": -1, "place_at": 0}
                   for k, a in enumerate((21, 28, 28) if total > 17 else (28,))]
    ctrl.worker_target_auto, ctrl.worker_target = False, 27
    ctrl.fill_workers(ex.observe())
    check(sum(r["action"] == 0 for r in ex.requests) == want, f"일꾼 보충: {why} {'뽑음' if want else '기다림'}")

# (16)(17) 끝까지 실행: 본진 하나에서 캐리어와 아콘, 멀티에서 리버
for goal, unit, bases in (("캐리어 1", "carrier", 1), ("아콘 1", "archon", 1), ("리버 1", "reaver", 2)):
    ex = FakeExecutor(build_delay=60)
    if bases == 2:
        ex.buildings["nexus"]["ready"], ex.supply_total, base = 2, 18, ex.observe
        ex.observe = lambda base=base: (lambda s: {**s, "bases": s["bases"] * 2})(base())
    logs = []
    ctrl = Controller(ex, P, log=logs.append, beam=60)
    run(ctrl, ex, 1300, {0: [goal]})
    check(ex.units[unit] == 1 and any("[완료]" in s for s in logs) and not any("[실패]" in s for s in logs),
          f"{goal} (기지 {bases}개): 처음부터 끝까지 ({ex.units[unit]}기, {ex.frame}프레임, {[s for s in logs if '실패' in s][:3]})")

print(f"\n실패 {fails}")
sys.exit(1 if fails else 0)
