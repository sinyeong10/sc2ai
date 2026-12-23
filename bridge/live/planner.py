"""계획기: (스냅샷, 목표, 제약) → 명령열과 예상 프레임. 상태를 갖지 않는다.

병력 목표는 다섯 가지로 푼다. 어느 쪽을 썼는지는 Plan.reason 에 남는다.
  book     게임 시작부터 책(rl/results/book.json)의 순서대로 온 동안. OpenBW 에서 직접 골라 둔 순서다
  formula  본진 하나에서 프로토스의 모든 유닛. 수식(rl/formula.py)이 0.1초쯤에 답하고, 대체로 더 빠른 순서를 낸다
            (비교: rl/planner_check.py, rl/live_check.py. 질럿 5기는 빔이 39프레임 빨랐다)
  macro    멀티가 있거나 덩이가 마른 상태(rl/macro.py). 덩이마다의 남은 양으로 수입을 계산해 1.5초쯤 찾는다. 상수를 잰 맵에서만 쓴다
  beam     그 밖(재지 않은 맵)의 질럿·드라군·템플러. ExpSim 을 스냅샷으로 초기화해 계층화 빔으로 푼다
  chain    그 밖의 나머지 유닛. 빠진 건물을 선행 순서대로 짓고 뽑는다. 최적화하지 않고 예상 시각도 없다
constraints["planner"] = "beam" 이면 늘 빔을, "formula" 면 책 없이 쓴다. 주지 않으면 "book" (책 → 수식 → macro → 빔).
constraints["expand"] = 새로 펴도 되는 멀티 수. 기본 0: 멀티는 사람이 시킬 때만 편다.
건물·일꾼 목표는 빠진 선행 건물만 앞에 붙여 그대로 낸다.
일꾼 상한: 묶음 계획의 새 일꾼은 기지당 덩이 2배수(16)까지만 (그 이상은 일꾼 목표가 맡는다).
"""
from __future__ import annotations

import dataclasses
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.append(str(Path(__file__).resolve().parent.parent.parent / "rl"))
import book  # noqa: E402
import formula  # noqa: E402
import macro  # noqa: E402
import expansion_estimate as ee  # noqa: E402
from env import Obs  # noqa: E402
from live.intents import ACTION_UNIT, ARMY, BUILDINGS, EXEC_ACTION, UPGRADES  # noqa: E402
from sc1_tech import NEEDS, PARTS, SUPPLY, chain  # noqa: E402

BUILD_ORDER = [EXEC_ACTION[k] for k in ("pylon", "gateway", "assimilator", "core", "forge", "stargate", "robotics", "citadel", "archives", "support_bay", "observatory", "fleet_beacon", "tribunal")]
FORGE_FRAMES = 750  # 포지 건설 600 + 프로브 이동 여유 (BW 데이터 + 추정)


@dataclasses.dataclass
class Plan:
    actions: list            # 실행기 행동 번호
    expected_frames: list    # 각 명령의 예상 실행 프레임 (모르면 None)
    end_frame: int | None    # 예상 완료 프레임
    reason: str = ""
    seconds: float = 0.0


def building_count(snap, key, include_pending=True):
    b = (snap.get("buildings") or {}).get(key, {})
    n = int(b.get("ready", 0)) + len(b.get("building", []))
    if include_pending:
        n += len(b.get("pending", []))
    return n


def missing(snap, action):
    """이 유닛이나 건물에 필요한데 아직 없는(명령도 안 나간) 건물의 행동 번호. 지을 수 있는 순서다."""
    need = chain([action]) | ({1} if NEEDS[action] or action in PARTS else set())
    return [a for a in BUILD_ORDER if a in need and building_count(snap, ACTION_UNIT[a]) == 0]


def unit_count(snap, unit):
    """만든 수 누계 = 살아 있는 완성 + 생산 중 + 죽은 수 + 아콘으로 합쳐진 수. 죽은 수를 더해야 전투 손실을 '덜 만든 것'으로 보고 다시 뽑지 않는다
    (2026-11-08: z3 이 전투 중 손실을 메우느라 끝나지 않았다). 실행기가 dead 를 안 주면 0."""
    u = (snap.get("units") or {}).get(unit, {})
    return int(u.get("done", 0)) + int(u.get("in_production", 0)) + int(u.get("dead", 0)) + int(u.get("merged", 0))


def snapshot_to_obs(snap) -> Obs:
    """ExpSim.from_snapshot 이 읽는 Obs 꼴로 바꾼다."""
    b = snap.get("buildings") or {}
    bases = snap.get("bases") or []
    nexus_queue = sum(int(x.get("queue", 0)) for x in bases)
    nexus_rem = min([int(x.get("queue_remaining", 0)) for x in bases if x.get("queue", 0)] or [0])
    extra = {
        "gas": snap.get("gas", 0),
        "nexus_queue": nexus_queue, "nexus_remaining": nexus_rem,
        "pylons_building": b.get("pylon", {}).get("building", []), "gateways_building": b.get("gateway", {}).get("building", []),
        "pylons_pending_elapsed": b.get("pylon", {}).get("pending", []), "gateways_pending_elapsed": b.get("gateway", {}).get("pending", []),
        "gate_queue": snap.get("gate_queue", []), "gate_remaining": snap.get("gate_remaining", []),
        "reserved_minerals": snap.get("reserved_minerals", 0), "reserved_gas": snap.get("reserved_gas", 0), "reserve_gas": snap.get("reserve_gas", 0),
        "supply_issued": snap.get("supply_in_use", snap.get("supply_used", 0)),
        "tech": {k: b.get(k, {"ready": 0, "building": [], "pending": []}) for k in ("assimilator", "core", "citadel", "archives", "nexus", "pylon", "gateway")},
        "buildings": b, "bases": bases, "units": snap.get("units") or {}, **{k: snap[k] for k in ("lines", "laid") if k in snap},
        # 기지별 미네랄 덩이 수: 완성 기지 먼저, 짓는 중인 기지는 남은 시간 순 (덩이가 안 보이면 8로 둔다)
        "base_patches": [int(x.get("patches", 0)) or 8 for x in sorted(bases, key=lambda x: (not x.get("done"), x.get("remaining", 0)))],
    }
    return Obs(frame=int(snap["frame"]), iteration=int(snap["frame"]), state=list(snap["state"]), extra=extra)


def formula_applies(snap, unit, consts):
    """수식의 상수를 잰 조건과 같은가: 완성된 본진 하나, 덩이가 다 남아 있음, 가스 건물은 하나까지이고 바닥나지 않음."""
    bases, assim = snap.get("bases") or [], (snap.get("buildings") or {}).get("assimilator", {})
    return (unit in ARMY and building_count(snap, "nexus") == 1 and len(bases) == 1 and bool(bases[0].get("done"))
            and (int(bases[0].get("patches", 0)) or consts["patches"]) == consts["patches"]
            and building_count(snap, "assimilator") <= 1 and all(int(x) > 0 for x in assim.get("left", [])))


def plan_book(snap, unit, count, t0, pages=None):
    """책의 순서대로 와 있으면 나머지를 낸다. 맵이나 시작 자리가 다르거나, 수가 책과 다르거나(사람이 따로 지음), 늦었거나, 자원을 예비해 두었으면 None."""
    bases, pages = snap.get("bases") or [], book.load() if pages is None else pages
    if unit not in ("zealot", "dragoon") or not pages or len(bases) != 1 or snap.get("map") != pages["map"] or snap.get("reserve_minerals") or snap.get("reserve_gas"):
        return None
    if any(building_count(snap, k) for k in BUILDINGS if k not in ("nexus", "pylon", "gateway", "assimilator", "core")):
        return None
    made = {k: unit_count(snap, k) for k in ("zealot", "dragoon")}
    have = [int(snap["state"][4]) + int(bases[0].get("queue", 0)) - 4, *(building_count(snap, k) for k in ("pylon", "gateway", "assimilator", "core")),
            made["zealot"], made["dragoon"]]
    got = book.find(pages, f"{bases[0].get('x')},{bases[0].get('y')}", f"{unit[0]}{made[unit] + count}", have, int(snap["frame"]))
    return got and Plan(got[0], got[1], got[2], "book", time.time() - t0)


def plan_formula(snap, unit, count, consts, t0):
    state = formula.resume(consts, snapshot_to_obs(snap))
    end, seq = formula.solve({EXEC_ACTION[unit]: count}, consts, start=state)
    if end >= formula.NEVER:
        return Plan([], [], None, "no feasible plan (formula)", time.time() - t0)
    frames = []
    for a in seq:
        state.add(a)
        frames.append(round(state.t[0]))
    return Plan(list(seq), frames, round(end), "formula", time.time() - t0)


def runs_dry(snap, end):
    """end 까지 캐는 동안 마르는 덩이가 있을 수 있는가. 수식은 덩이가 마르지 않는다고 본다. 덩이 하나는 프레임당 cap 넘게 캐지 못한다"""
    left = [v for b in snap.get("bases") or [] for v in b.get("left", ())]
    return bool(left) and min(left) < macro.sf.load(0)["cap"] * (end - int(snap["frame"]))


def macro_start(snap):
    """멀티 계획(rl/macro.py)을 쓸 수 있으면 시작 자리의 번호, 아니면 None. 덩이마다의 값을 잰 맵이고, 본진이 살아 있고, 모든 기지가 잰 자리에 있어야 한다."""
    field, bases = json.loads(macro.sf.DATA.read_text(encoding="utf-8")), snap.get("bases") or []
    if snap.get("map") != field["map"] or not all("left" in b for b in bases) or not {"lines", "laid"} <= set(snap):
        return None
    at = {(b["x"], b["y"]) for b in bases}
    return next((i for i, s in enumerate(field["starts"]) if tuple(s["sites"][0]["at"]) in at <= {tuple(x["at"]) for x in s["sites"]}), None)


def plan_macro(snap, unit, count, consts, start, expand, seconds, t0):
    """기지가 여럿이거나 덩이가 마른 상태에서의 계획. 새 멀티는 expand 곳까지만 편다(기본 0: 사람이 시킬 때만)."""
    goal, F = {EXEC_ACTION[unit]: count}, macro.sf.load(start)
    at = macro.resume(consts, F, snapshot_to_obs(snap))
    rows = [r for k in range(min(expand, len(at.free)) + 1) for r in macro.search((goal, k, start, seconds / (expand + 1), 1, at))[:1]]
    if not rows:
        return None
    end, seq, _, n = min(rows, key=lambda r: r[0])
    frames = []
    for a in seq:
        at.add(a)
        frames.append(round(at.t))
    return Plan(list(seq), frames, round(end), f"macro, {n} candidates", time.time() - t0)


def plan_chain(snap, unit, count, t0):
    """최적화 없이 할 수 있는 순서만: 빠진 건물, 모자란 인구의 파일런, 유닛."""
    a = EXEC_ACTION[unit]
    line = missing(snap, a)
    parts = max(2 * count - int(((snap.get("units") or {}).get(ACTION_UNIT[PARTS[a]]) or {}).get("done", 0)), 0) if a in PARTS else 0
    units = ([PARTS[a]] * parts if parts else []) + [a] * count
    room = int(snap["supply_total"]) + 8 * (line.count(1) + building_count(snap, "pylon") - int(snap["buildings"]["pylon"]["ready"])) - int(snap.get("supply_in_use", snap["supply_used"]))
    c, pylons, laid, out = formula.constants(), building_count(snap, "pylon"), "", []
    for k in BUILDINGS:
        if k not in ("nexus", "pylon", "assimilator"):
            laid += formula.size(EXEC_ACTION[k]) * building_count(snap, k)
    laid = "".join(sorted(laid))                          # 큰 것(B) 먼저로 본다
    for b in line:                                       # 전력이 닿는 자리가 모자라면 파일런을 먼저
        pylons += b == 1
        if b not in (1, 5):
            laid += formula.size(b)
            if not formula.fits(c, pylons, laid):
                out.append(1)
                pylons += 1
                room += 8
        out.append(b)
    line = out
    for u in units:
        if SUPPLY[u] > room:
            line.append(1)
            room += 8
        room -= SUPPLY[u]
        line.append(u)
    return Plan(line, [None] * len(line), None, "chain", time.time() - t0)


def plan_goal(P, snap, unit, count, constraints=None) -> Plan:
    """unit: ARMY | BUILDINGS | worker. count: 지금부터 더 만들 수."""
    t0 = time.time()
    c = constraints or {}
    if unit == "worker":
        return Plan([0] * count, [None] * count, None, "worker", time.time() - t0)
    if unit in UPGRADES:
        # 업그레이드: 포지·가스가 없으면 먼저, 2레벨 이상이면 아카이브(성채·코어 체인)도. count = 올릴 레벨 수 (순서대로)
        key = {"up_weapons": "weapons", "up_armor": "armor", "up_shields": "shields"}[unit]
        lvl = int(((snap.get("upgrades") or {}).get(key) or {}).get("level", 0))
        acts = []
        if building_count(snap, "pylon") == 0:
            acts.append(EXEC_ACTION["pylon"])
        ups = snap.get("upgrades") or {}
        running = [int((ups.get(k) or {}).get("remaining", 0)) for k in ("weapons", "armor", "shields") if (ups.get(k) or {}).get("upgrading")]
        forges = building_count(snap, "forge")
        if forges == 0:
            acts.append(EXEC_ACTION["forge"])
        elif not (ups.get(key) or {}).get("upgrading") and len(running) >= forges and min(running) > FORGE_FRAMES:
            # 모든 포지가 다른 업그레이드 중이고 가장 빨리 끝나는 것도 포지 하나 짓는 시간보다 길다 → 포지를 더 지어 병렬로
            acts.append(EXEC_ACTION["forge"])
        if building_count(snap, "assimilator") == 0:
            acts.append(EXEC_ACTION["assimilator"])
        if lvl + count >= 2 and building_count(snap, "archives") == 0:
            for pre in ("gateway", "core", "citadel", "archives"):
                if building_count(snap, pre) == 0:
                    acts.append(EXEC_ACTION[pre])
        acts += [EXEC_ACTION[unit]] * count
        return Plan(acts, [None] * len(acts), None, "upgrade", time.time() - t0)
    if unit in BUILDINGS:
        acts = missing(snap, EXEC_ACTION[unit]) + [EXEC_ACTION[unit]] * count
        return Plan(acts, [None] * len(acts), None, "building", time.time() - t0)
    if unit not in ARMY:
        return Plan([], [], None, f"unknown unit {unit}", time.time() - t0)
    consts = formula.constants()
    way = c.get("planner", "book")
    found = plan_book(snap, unit, count, t0) if way == "book" else None
    if found:
        return found
    start = macro_start(snap) if way != "beam" else None
    if way != "beam" and formula_applies(snap, unit, consts):
        found = plan_formula(snap, unit, count, consts, t0)
        if start is None or found.end_frame and not runs_dry(snap, found.end_frame):
            return found
    if start is not None:
        found = plan_macro(snap, unit, count, consts, start, int(c.get("expand", 0)), float(c.get("seconds", 1.5)), t0)
        if found:
            return found
    if unit not in ("zealot", "dragoon", "high_templar", "dark_templar"):
        return plan_chain(snap, unit, count, t0)
    obs = snapshot_to_obs(snap)
    sim = ee.exp_from_snapshot(P, obs, unit, count)
    bases = 1 + len(sim.bases_done)
    workers_now = int((snap.get("workers") or {}).get("total", obs.state[4])) + sum(int(x.get("queue", 0)) for x in snap.get("bases") or [])
    max_new_workers = max(0, min(12, 16 * bases - workers_now))
    # 게이트 수에 상한을 두지 않는다(사용자 결정): 최적이면 몇 개든 짓는다. 시뮬레이터가 완료 시각으로 판단한다
    max_new_gates = int(c.get("max_new_gates", 4))
    top, n = ee.beam_from(sim, unit, count, width=int(c.get("beam", 800)), max_new_gates=max_new_gates, max_new_workers=max_new_workers)
    if not top:
        return Plan([], [], None, "no feasible plan", time.time() - t0)
    end, seq = top[0]
    acts = [EXEC_ACTION[unit] if a == 3 else a for a in seq]
    # 예상 실행 프레임: 시뮬레이터를 다시 밟아 얻는다
    sim2 = ee.exp_from_snapshot(P, obs, unit, count)
    frames = []
    for a in seq:
        t = sim2.step(a)
        frames.append(t)
    return Plan(acts, frames, end, f"beam, {n} candidates", time.time() - t0)
