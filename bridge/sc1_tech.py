"""프로토스의 테크 트리와 비용. 행동 번호는 실행기(bridge/cpp)와 같다. 번호는 다시 쓰지 않고 늘리기만 한다.

비용·시간·인구는 data/sc1_units.json(엔진의 표)에서 읽는다. 선행 관계는 여기 적고, 실행기를 거쳐 엔진이 받아들이는지
test_sc1_backends.py 가 유닛마다 한 번씩 뽑아 확인한다. 스캐럽과 인터셉터는 유닛이 아니라 탄약이라 뺐다.
"""
import json
from pathlib import Path

ACTION = {"worker": 0, "pylon": 1, "gateway": 2, "zealot": 3, "nexus": 4, "assimilator": 5, "core": 6, "dragoon": 7,
          "citadel": 10, "archives": 11, "high_templar": 12, "dark_templar": 13, "forge": 14,
          "robotics": 18, "support_bay": 19, "observatory": 20, "stargate": 21, "fleet_beacon": 22, "tribunal": 23,
          "shuttle": 24, "reaver": 25, "observer": 26, "scout": 27, "corsair": 28, "carrier": 29, "arbiter": 30,
          "archon": 31, "dark_archon": 32}
NAME = {a: k for k, a in ACTION.items()}
KOREAN = {"worker": "일꾼", "pylon": "파일런", "gateway": "게이트", "zealot": "질럿", "nexus": "넥서스", "assimilator": "가스", "core": "코어", "dragoon": "드라군",
          "citadel": "시타델", "archives": "기록보관소", "high_templar": "하이템플러", "dark_templar": "다크템플러", "forge": "포지",
          "robotics": "로보틱스", "support_bay": "서포트베이", "observatory": "옵저버토리", "stargate": "스타게이트", "fleet_beacon": "플릿비콘",
          "tribunal": "트리뷰널", "shuttle": "셔틀", "reaver": "리버", "observer": "옵저버", "scout": "스카웃", "corsair": "커세어",
          "carrier": "캐리어", "arbiter": "아비터", "archon": "아콘", "dark_archon": "다크아콘"}
# 완성돼 있어야 하는 건물. 유닛은 만드는 건물(MAKER)이 첫째다
NEEDS = {k: [ACTION[x] for x in v] for k, v in {
    0: [], 1: [], 4: [], 5: [], 2: ["pylon"], 14: ["pylon"], 6: ["gateway"], 10: ["core"], 11: ["citadel"], 18: ["core"], 19: ["robotics"], 20: ["robotics"],
    21: ["core"], 22: ["stargate"], 23: ["stargate", "archives"],
    3: ["gateway"], 7: ["gateway", "core"], 12: ["gateway", "archives"], 13: ["gateway", "archives"],
    24: ["robotics"], 25: ["robotics", "support_bay"], 26: ["robotics", "observatory"],
    27: ["stargate"], 28: ["stargate"], 29: ["stargate", "fleet_beacon"], 30: ["stargate", "tribunal"], 31: [], 32: []}.items()}
MAKERS = (2, 18, 21)                                 # 여러 개 지으면 빨라지는 생산 건물
UNITS = (3, 7, 12, 13, 24, 25, 26, 27, 28, 29, 30, 31, 32)
MAKER = {a: NEEDS[a][0] for a in UNITS if NEEDS[a]}
PARTS = {31: 12, 32: 13}                             # 아콘 = 하이템플러 둘, 다크아콘 = 다크템플러 둘
ONCE = (6, 10, 11, 19, 20, 22, 23)                   # 하나면 되는 테크 건물

_DATA = json.loads((Path(__file__).resolve().parent / "data" / "sc1_units.json").read_text(encoding="utf-8"))["units"]
_OF = {a: _DATA["probe" if k == "worker" else k] for k, a in ACTION.items()}
MINERALS = {a: x["minerals"] for a, x in _OF.items()}
GAS = {a: x["gas"] for a, x in _OF.items()}
TIME = {a: x["time"] for a, x in _OF.items()}
SUPPLY = {a: 0 if a in PARTS else int(x["supply_required"]) for a, x in _OF.items()}       # 아콘의 인구는 템플러 둘의 몫 그대로다


def chain(units):
    """이 유닛들에 필요한 건물의 집합(파일런 제외). 가스가 드는 것이 하나라도 있으면 가스 건물도 넣는다."""
    out, todo = set(), [PARTS.get(u, u) for u in units]
    gas = any(GAS[u] for u in todo)
    while todo:
        for b in NEEDS[todo.pop()]:
            if b != 1 and b not in out:
                out.add(b)
                todo.append(b)
                gas = gas or GAS[b] > 0
    return out | ({5} if gas else set())
