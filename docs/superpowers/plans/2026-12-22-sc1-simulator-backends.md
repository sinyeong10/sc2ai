# 스타1 시뮬레이터 선택과 개선 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** `make_env("sc1-openbw")`와 `make_env("sc1-python")`을 고를 수 있게 하고, Python 쪽을 OpenBW 규칙과 실측에 맞춘다.

**Architecture:** OpenBW는 기존 C++ 실행기를 붙인 프로세스를 띄우고 TCP로 조종한다. Python 시뮬레이터는 일꾼을 한 기씩
사건 단위로 계산하고, 유닛 수치는 서브모듈에서, 맵 이동 시간은 OpenBW 실측에서 만든 자료 파일로 읽는다.

**Tech Stack:** Python 3.10 표준 라이브러리, C++14, WinLibs GCC, CMake, ninja

**Spec:** docs/superpowers/specs/2026-12-22-sc1-simulator-backends-design.md

## Global Constraints

- 맵을 지정하지 않으면 `(2)Astral Balance.scm`. 기본값은 `bridge/sc1_config.py` 한 곳에만 둔다.
- 시작 위치 기본값은 P1 자리(플레이어 번호 0), 시드 기본값은 12345.
- 다른 시뮬레이터나 맵으로 말없이 바꾸지 않는다. 빠진 항목을 알리고 멈춘다.
- 서브모듈 소스와 `bridge/sc1_sim.py`의 라이브용 동작은 바꾸지 않는다. MPQ, 맵, 빌드 결과물은 커밋하지 않는다.

## Review Focus

- 맵 이름에 공백과 괄호가 있거나 없는 맵을 지정함 → 있으면 그대로 실행, 없으면 경로를 알리는 오류 (작업 2)
- 포트가 이미 사용 중이거나 여러 개를 동시에 실행함 → 서로 다른 게임에 붙는다 (작업 2)
- 에피소드 도중 닫거나 예외가 남 → 게임 프로세스가 남지 않는다 (작업 2)
- 불가능한 명령열(게이트 없이 질럿, 인구 부족) → 두 시뮬레이터 모두 `accepted=False`로 끝난다 (작업 2, 4)
- 이동 시간 자료가 없는 맵을 Python 시뮬레이터에 지정함 → 멈추고 만드는 명령을 알린다 (작업 4)

## 작업 1: 재현 가능한 OpenBW 빌드와 시작 위치 고정

**Files:** Modify `bridge/cpp/CMakeLists.txt`, `bridge/cpp/src/BuildExecutor.{h,cpp}`; Create `bridge/tools/build_openbw.py`

**Produces:** `build-openbw/bwapi/bin/{BWAPILauncher.exe,BuildExecutor.dll}`. 환경 변수 `BUILD_EXEC_START_PLAYER`(번호),
`BUILD_EXEC_TRACE`(프레임별 일꾼 기록 파일). 관측 `extra.start_player`, `extra.start_tile`, `extra.map`.

- [x] CMake `OPENBW` 분기에 Windows(`ws2_32`, `BWAPILIB`와 `BWAPI` 링크)를 더하고 빌드 스크립트를 만든다
- [x] `onStart`에서 시작 위치가 다르면 응답하지 않고 게임을 다시 시작한다. 64번 안에 안 되면 fatal 오류
- [x] 확인: 같은 명령열 10번의 명령 프레임과 종료 프레임이 모두 같다

## 작업 2: `sc1-openbw` 선택

**Files:** Create `bridge/sc1_config.py`, `bridge/openbw_backend.py`, `bridge/test_sc1_backends.py`; Modify `bridge/env.py`,
`bridge/backends.example.json`, `bridge/run_episode.py`

**Produces:** `DEFAULT_MAP: str`, `DEFAULT_SEED: int`, `DEFAULT_START_PLAYER: int`, `resolve_map(name) -> Path`;
`OpenBWBackend(map=None, seed=None, start_player=None)`는 `BuildEnv`를 구현하고 `info["map"]`을 가진다.

- [x] 시험 작성: 기본 맵 이름, 없는 맵 오류, 빌드 누락 오류, 동시 2개 실행, 닫은 뒤 프로세스 없음, 불가능한 명령
- [x] 실패를 확인하고 구현한 뒤 통과를 확인한다

## 작업 3: OpenBW와 실게임 기록 비교

- [x] 기록 당시 실행기(커밋 2d97b42)를 OpenBW용으로 빌드하고 UMS 변환 맵에서 기록과 같은 14개 명령열을 돌린다
- [x] 명령별, 종료 프레임 차이를 `docs/스타1-시뮬레이터-비교.md`에 적고 OpenBW를 기준으로 쓸지 판단한다

## 작업 4: Python 시뮬레이터

**Files:** Create `bridge/tools/extract_sc1_units.py`, `bridge/tools/calibrate_sc1.py`, `bridge/data/sc1_units.json`,
`bridge/data/sc1_maps/*.json`, `bridge/sc1_engine_sim.py`; Modify `bridge/env.py`, `bridge/test_sc1_backends.py`

**Produces:** `EngineSim(profile, target)`는 `step(a) -> int | None`, `copy()`, `lower_bound()`, `times`, `end`를 가진다
(`SC1Sim`과 같은 사용법). `load_profile(map=None)`.

- [x] 시험 작성: 유닛 수치가 서브모듈과 같음, 자료 없는 맵 오류, 불가능한 명령, 복사본 독립성, 두 번 실행 동일
- [x] OpenBW 기록을 적합용과 검증용으로 나누고, 적합용만으로 이동 시간 자료를 만든다
- [x] 검증용에서 기존 `SC1Sim`과 새 시뮬레이터의 오차, 초당 에피소드 수를 비교한다

## 작업 5: 탐색기 연결과 적합 버그

**Files:** Modify `bridge/sc1_sim.py`(`loss`, 탐색 함수의 `sim_cls` 인자), `bridge/solve_sc1.py`; 문서 `bridge/cpp/README.md`

- [x] `loss`가 마지막 질럿의 기록 프레임을 명령 시각으로 세지 않는다. 시험으로 고정한다
- [x] `solve_sc1.py --backend sc1-openbw`와 `sc1-python`이 끝까지 돌고 결과 제목에 실제 환경과 맵이 적힌다
- [x] 기존 시험 3종과 새 시험을 모두 돌린다
