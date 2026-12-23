"""서브모듈 소스에서 유닛 수치(비용·시간·인구)를 뽑아 bridge/data/sc1_units.json 을 만든다.

    python -X utf8 bridge/tools/extract_sc1_units.py

출처는 third_party/openbw-bwapi 의 BWAPILIB/Source/UnitType.cpp 표다. 서브모듈을 올리면 다시 돌린다.
bridge/test_sc1_engine_sim.py 가 파일과 서브모듈의 값이 같은지 확인한다.
"""
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
FORK = ROOT / "third_party" / "openbw-bwapi"
SOURCE = "bwapi/BWAPILIB/Source/UnitType.cpp"
OUT = ROOT / "bridge" / "data" / "sc1_units.json"
UNITS = {"probe": 64, "zealot": 65, "dragoon": 66, "nexus": 154, "pylon": 156, "assimilator": 157, "gateway": 160,
         "core": 164,
         "corsair": 60, "dark_templar": 61, "dark_archon": 63, "high_templar": 67, "archon": 68, "shuttle": 69, "scout": 70, "arbiter": 71,
         "carrier": 72, "reaver": 83, "observer": 84, "robotics": 155, "observatory": 159, "citadel": 163, "archives": 165, "forge": 166,
         "stargate": 167, "fleet_beacon": 169, "tribunal": 170, "support_bay": 171}  # BWAPI UnitType.h 의 열거 순서


def extract():
    text = (FORK / SOURCE).read_text(encoding="utf-8", errors="replace")

    def table(name):
        m = re.search(r"static const int " + name + r"\[UnitTypes::Enum::MAX\]\s*=\s*\{([^}]*)\}", text)
        if not m:
            raise SystemExit(f"{SOURCE} 에서 {name} 표를 찾지 못했다")
        return [int(x) for x in re.findall(r"-?\d+", re.sub(r"//.*", "", m.group(1)))]

    cost, gas, time, need, give = (table(n) for n in ("defaultOreCost", "defaultGasCost", "defaultTimeCost",
                                                     "unitSupplyRequired", "unitSupplyProvided"))
    commit = subprocess.run(["git", "-C", str(FORK), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    # 엔진은 인구를 두 배로 센다. 여기서는 화면에 보이는 값으로 적는다
    units = {k: {"id": i, "minerals": cost[i], "gas": gas[i], "time": time[i], "supply_required": need[i] / 2,
                 "supply_provided": give[i] / 2} for k, i in UNITS.items()}
    return {"source": f"third_party/openbw-bwapi/{SOURCE}", "commit": commit, "units": units}


if __name__ == "__main__":
    data = extract()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(OUT)
    for k, v in data["units"].items():
        print(" ", k, v)
