"""스타1 시뮬레이터들이 함께 쓰는 기본값. 맵·시드·시작 자리의 기본값은 여기에만 둔다.

맵을 지정하지 않으면 (2)Astral Balance.scm 을 쓴다. sc1-openbw 와 sc1-python 에 똑같이 적용된다.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MAP = "(2)Astral Balance.scm"
DEFAULT_SEED = 12345
NO_CHANGE_FACTOR = 1.5      # 가장 긴 생산·건설 시간의 이 배만큼 아무 변화가 없으면 명령이 동작하지 않는 것으로 보고 끝낸다
DEFAULT_START_PLAYER = 0   # 맵의 P1 자리. 기존 실게임 기록(UMS 변환 맵)도 P1 자리였다


def starcraft_dir() -> Path:
    """MPQ 3개와 maps/ 가 있는 폴더. 환경 변수 SC1_DIR 로 바꿀 수 있다. git 제외 폴더다."""
    return Path(os.environ.get("SC1_DIR") or ROOT / "StarCraft")


def map_name(name=None) -> str:
    """결과와 로그에 적는 맵 이름(파일 이름)."""
    return Path(name or DEFAULT_MAP).name


def resolve_map(name=None) -> Path:
    """맵 파일의 실제 경로. 이름만 주면 StarCraft/maps 아래에서 찾는다. 없으면 오류(기본 맵으로 바꾸지 않는다)."""
    name = name or DEFAULT_MAP
    base = starcraft_dir()
    maps = base / "maps"
    for path in (Path(name), base / name, maps / name, maps / "BroodWar" / name, maps / "sc2ai" / name):
        if path.is_file():
            return path.resolve()
    raise FileNotFoundError(f"맵 '{name}' 을 찾지 못했다. {maps / 'BroodWar'} 에 넣거나 경로를 지정한다")


def profile_path(map=None):
    """sc1-python 이 읽는 맵별 이동 시간 자료. tools/calibrate_sc1.py 가 만든다."""
    return Path(__file__).resolve().parent / "data" / "sc1_maps" / (Path(map_name(map)).stem + ".json")
