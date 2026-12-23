# BuildExecutor: 스타1용 빌드 명령 실행기 (BWAPI AI 모듈)

`bridge/protocol.md` v1을 TCP로 받아 스타1 안에서 실행한다. 같은 소스가 두 호스트에서 빌드된다.

> **작업 전에 먼저 볼 공식 자료**: API는 https://bwapi.github.io/ (이 모듈이 구현하는 콜백은
> [AIModule](https://bwapi.github.io/class_b_w_a_p_i_1_1_a_i_module.html)), 런타임과 버전은
> https://github.com/bwapi/bwapi/releases (v4.4.0 = 서브모듈 태그). 아래 표의 함수명이 헤더·문서와 다르면 문서가 맞다.

| 호스트 | 산출물 | 게임 | 플랫폼 |
|---|---|---|---|
| BWAPI 4.4.0 + 스타1 1.16.1 | `BuildExecutor.dll` (32비트) | 원본 게임 | Windows (또는 Wine/Docker) |
| OpenBW + OpenBW/bwapi 포크 | `BuildExecutor.dll` (64비트) | 엔진 재구현, 헤드리스 | Windows (GCC, 2026-12-22 확인). Linux 는 미확인 |

AI(Python)는 `bridge/env.py`의 `RemoteBackend`로 붙는다. 어느 호스트인지는 `hello` 응답의 `backend`로 안다.

메시지 처리 순서는 `bridge/executor_sim.py`(참조 구현, 시험 통과)와 같게 맞췄다.

## OpenBW 로 돌리기 (Windows)

Visual Studio 는 필요 없다. 준비물은 GCC 묶음과 정품 1.16.1 의 MPQ 3개, 맵이다.

```
git submodule update --init third_party/openbw third_party/openbw-bwapi
winget install --id BrechtSanders.WinLibs.POSIX.UCRT -e --scope user
python -X utf8 bridge/tools/build_openbw.py
```

게임 파일은 저장소의 `StarCraft/`(git 제외)에 둔다. 다른 곳이면 환경 변수 `SC1_DIR`.
`StarDat.mpq`, `BrooDat.mpq`, `Patch_rt.mpq`, `maps/BroodWar/(2)Astral Balance.scm`

```
python -X utf8 bridge/run_episode.py --backend sc1-openbw --target 5 --seq 0,0,1,2,2,3,3,3,3,3
python -X utf8 bridge/solve_sc1.py   --backend sc1-openbw --targets 2-8
```

- **맵을 지정하지 않으면 `(2)Astral Balance.scm` 을 쓴다.** 시작 자리는 P1, 시드는 12345 로 고정한다(`bridge/sc1_config.py`).
- 게임 파일 없이 빠르게 돌릴 때는 `--backend sc1-python`. 둘의 정확도는 `docs/스타1-시뮬레이터-비교.md`.
- 서브모듈 소스는 고치지 않는다. 다만 엔진이 시계로 정하는 게임 시드를 밖에서 정할 수 있게, 빌드 때 `sync.h` 의 사본에
  `OPENBW_GAME_SEED` 를 읽는 한 줄을 더해 쓴다. 게임 규칙은 그대로다.
- 다른 버전의 실행기를 나란히 두려면 `build_openbw.py --executor-src <폴더> --executor-name <이름>`.

## 1.16.1 용 빌드

2026-11-08 에는 이 경로만 빌드했고, OpenBW 는 2026-12-22 부터 위의 방법으로 함께 쓴다.

| 서브모듈 | 원본 | 고정 지점 | 용도 |
|---|---|---|---|
| `third_party/bwapi` | github.com/bwapi/bwapi | 태그 **v4.4.0** | CMake 기본 `BWAPI_SRC`. `include/`와 `BWAPILIB/Source`를 이 모듈에 함께 컴파일 |
| `third_party/openbw` | github.com/OpenBW/openbw | master (2026-08-13) | OpenBW 엔진 소스. LICENSE 없음 그대로 |
| `third_party/openbw-bwapi` | github.com/OpenBW/bwapi | `develop-openbw` (2020-06-11) | OpenBW용 BWAPI 4.2.0 포크. `BUGS.txt`, `bwapi.ini.example` 참고 |

### Windows 빌드 순서

선행 조건 셋:

1. 스타1 **1.16.1** 설치본(Remastered는 BWAPI가 못 붙는다). Remastered와 다른 폴더에 둔다.
2. **BWAPI 4.4.0 릴리스 설치본**(`BWAPI_Setup.exe`). 게임에 주입되는 런타임 `BWAPI.dll`과 Chaoslauncher 인젝터가 여기서 나온다.
   서브모듈 `third_party/bwapi`는 컴파일용 소스일 뿐 런타임을 대신하지 않는다.
3. **Visual Studio 2022 Build Tools** "C++ 데스크톱 개발" 워크로드(32비트 MSVC + CMake 포함).
   `winget install Microsoft.VisualStudio.2022.BuildTools --override "--add Microsoft.VisualStudio.Workload.VCTools --includeRecommended --passive"`
   공식 예제의 v141_xp 툴셋은 XP 대상일 때만 필요하다. Windows 10/11에서는 최신 툴셋으로 32비트만 맞추면 된다.

"Developer PowerShell for VS 2022"에서:

```
git submodule update --init third_party/bwapi
cmake -S bridge/cpp -B build-win -A Win32
cmake --build build-win --config Release
```

`build-win/Release/BuildExecutor.dll`을 게임 폴더 `bwapi-data/AI/`에 두고 `bwapi.ini.example`을 `bwapi-data/bwapi.ini`로 복사한다.

서브모듈로 BWAPILIB을 컴파일할 때 주의: `BWAPILIB/Source/BWAPI.cpp`가 포함하는 `svnrev.h`는 저장소에 없고 공식 빌드가 생성한다.
CMake가 설치본과 같은 내용(`SVN_REV = 5016`, v4.4.0)을 빌드 폴더 `gen/`에 만들어 준다. 설치본 헤더 74개를 서브모듈과 대조한 결과
이 파일 하나만 빠져 있고 나머지는 동일했다(2026-11-08).

이 PC의 현재 상태(2026-11-08): 게임 1.16.1은 `C:\sin\StarCraft`, BWAPI 4.4.0 런타임은 설치본이 `C:\sin\StarCraft\bwapi-data\`에 넣었고
SDK·Chaoslauncher는 `C:\Users\cbrnt\BWAPI\`. 레지스트리 `HKCU\Software\Blizzard Entertainment\Starcraft\InstallPath`를 게임 폴더로 등록했다
(Chaoslauncher와 인젝터가 이 값으로 게임을 찾는다). Build Tools 설치됨. Git Bash 에는 cmake 가 PATH 에 없으니
Developer PowerShell 을 쓰거나 VS 동봉 경로(`...\BuildTools\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe`)로 부른다.

**다른 PC에서 같은 DLL 다시 만들기.** DLL(`build-win/`)은 git 에 넣지 않는다. 커밋 하나로 다시 만들 수 있다: 소스는 `bridge/cpp/` 에 다 있고,
BWAPI 는 서브모듈이 공식 태그 v4.4.0 커밋에 고정돼 있으며(로컬 수정 없음), 빠진 `svnrev.h` 는 CMake 가 만든다. 같은 커밋을 받아
위 세 줄을 실행하면 된다. 바이트까지 같지는 않다(빌드 시각·경로가 들어간다). 게임 쪽 런타임(1.16.1, BWAPI 4.4.0 설치본, Chaoslauncher,
`bwapi.ini`)은 git 밖이다: `bwapi.ini.example` 과 `bridge/tools/set_mode.py`(lab/live 프로필)로 맞춘다.
v4.4.0의 `ExampleAIModule.vcxproj`와 `BWAPILIB.vcxproj`에서 확인한 설정(`v141_xp`, `NOMINMAX;WIN32;_WIN32_WINNT=0x0501;NTDDI_VERSION=0x05010300`,
BWAPILIB은 정적 라이브러리)을 CMake에 옮겼다. 공식 예제는 동적 CRT지만 여기선 정적 CRT로 둔다.

## 파일

- `src/BuildExecutor.{h,cpp}`: AI 모듈. 자동 기능 A1~A9와 프로토콜 처리.
- `src/TcpLineServer.{h,cpp}`: 줄 단위 TCP 서버. 읽기/쓰기 스레드와 게임 스레드를 큐로 분리. 게임 스레드는 소켓에서 막히지 않는다.
- `src/MiniJson.h`: 의존성 없는 평평한 JSON 읽기/쓰기.
- `src/Dll.cpp`: `gameInit`, `newAIModule` 내보내기.
- `CMakeLists.txt`, `bwapi.ini.example`.

## 환경 변수

| 이름 | 기본 | 뜻 |
|---|---|---|
| `BUILD_EXEC_HOST` | `0.0.0.0` | 바인드 주소. 다른 PC에서 붙으려면 기본값 |
| `BUILD_EXEC_PORT` | `15800` | 포트. 인스턴스를 여럿 띄우면 하나씩 올린다 |
| `BUILD_EXEC_PORT_FILE` | 없음 | 주면 빈 포트를 직접 골라 열고 그 번호를 이 파일에 적는다(`BUILD_EXEC_PORT`는 쓰지 않는다). 게임을 여럿 동시에 띄울 때 포트가 겹치지 않는다. `openbw_backend.py`가 쓴다 |
| `BUILD_EXEC_GUI` | `0` | `1`이면 화면을 그린다(디버그). 0이면 `setGUI(false)` |
| `BUILD_EXEC_FRAME_SKIP` | `0` | `setFrameSkip` 값 |
| `BUILD_EXEC_WAIT_EVERY` | `200` | 대기 중 `wait` 메시지 간격(프레임) |
| `BUILD_EXEC_LOG` | `build_exec_log.jsonl` | 명령 실행 시점 관측 로그 |
| `BUILD_EXEC_NO_CHANGE_FRAMES` | OpenBW `-1`, 1.16.1 `0` | 명령을 기다리는 동안 이만큼 변화가 없으면 판을 끝낸다(프레임). `-1`이면 가장 긴 생산·건설 시간 × 1.5, `0`이면 끔 |
| `BUILD_EXEC_LOGIC` | `1` | `0`이면 검증 모드: 논리적으로 불가능하다는 판정을 관측의 `extra.logic`에 적기만 하고, 명령을 게임에 계속 시도한다 (`tools/verify_logic.py`) |
| `BUILD_EXEC_MAX_FRAMES` | OpenBW `0`, 1.16.1 `40000` | 판 전체 길이 제한(프레임). `0`이면 끔 |
| `BUILD_EXEC_RULES` | `all` | OpenBW 전용. 일꾼·건물 자리 규칙. `all`, `old`(예전 규칙), 또는 `lock,site,gate,gas,away` 중 골라 쉼표로 잇는다. 1.16.1 에서는 무엇을 넣어도 예전 규칙이다 |
| `BUILD_EXEC_LIVE_FRAME_MS` | `0` | OpenBW 전용. 라이브 모드의 프레임 간격(밀리초). `42`면 사람이 하는 게임의 속도로 흐른다(`rl/live_check.py`). `0`이면 있는 힘껏 돈다 |
| `BUILD_EXEC_SITE_BIAS` | `0.5` | OpenBW 전용. 건물 자리의 기준점. 0 = 넥서스, 1 = 미네랄 중심 |
| `BUILD_EXEC_START_PLAYER` | `-1` | 시작 자리(플레이어 번호) 고정. 다른 자리가 나오면 다시 시작한다. `-1`이면 고정하지 않음 |
| `BUILD_EXEC_TRACE` | 없음 | 유닛 상태가 바뀔 때마다 적을 파일. 경량 시뮬레이터 보정용 |
| `OPENBW_GAME_SEED` | 없음 | OpenBW 전용. 게임을 만들 때의 시드. `reset`의 `seed`로 실행기가 매번 다시 정한다 |

Windows에서 스타1은 Chaoslauncher/BWAPI 인젝터가 띄우므로 환경 변수는 런처를 실행하는 셸에 둔다.
OpenBW는 `BWAPILauncher`를 실행하는 셸에 둔다. `make_env("sc1-openbw")`를 쓰면 알아서 넣는다.

## 실게임에서 배운 것 (2026-11-08, 1.16.1)

- **BWAPI 는 게임이 끝날 때 모듈 객체를 delete 하고 DLL 을 내린다** (`GameInternals.cpp`). 그래서 TCP 서버와 마지막 응답 등은
  `ExecutorShared`(프로세스 수명)에 두고, `Dll.cpp` 가 `GetModuleHandleEx(PIN)` 으로 DLL 을 고정한다. 소멸자는 서버를 멈추지 않는다.
  멈추면 accept 스레드와 소멸자가 같은 읽기 스레드를 join 해 terminate(0xc0000409)로 게임이 죽었다.
- **건물 비용은 일꾼이 놓을 때 빠진다.** 놓이지 않은 건설 명령의 비용(`watches_`)을 예약해 두고 판정한다. 자리도 예약한다.
  건설하러 가는 일꾼은 `pickBuilder` 에서 뺀다(다시 뽑으면 앞 명령이 취소된다).
- reset 이 게임 재시작을 요구하면 `restartGame()` 뒤 새 모듈 객체의 `onStart` 가 공유 상태의 id 로 응답한다. 실측: 에피소드 하나 8~9초.
- Chaoslauncher 는 관리자 권한이 필요하다(SeDebugPrivilege). 호환성 플래그 `RUNASADMIN` 을 레지스트리에 두면 더블클릭으로 된다.
  이미 떠 있는 인스턴스가 있으면 새로 띄워도 "Already running" 으로 꺼진다(트레이 확인).
- 상대 변수는 `bridge/tools/make_ums_map.py` 로 만든 UMS 맵으로 없앤다(상대 컴퓨터에 AI 스크립트 없음).
- 모듈 객체가 게임마다 새로 생기므로, 게임 단위 상태는 `onStart` 에서 초기화하고 게임을 넘는 값(요청 id, 게임 수)은 `ExecutorShared` 에 둔다.
  스냅샷의 `game_id` = 시작 시각(초)-게임 번호. 제어 루프는 이것으로 저장 상태가 같은 게임인지 판단한다.
- 앞마당 넥서스는 점수 최적 자리에 정확히 짓는다. 대체 자리(±3칸)는 자리가 다 보이고 움직이지 않는 것이 480프레임 넘게 막을 때만 쓴다.
  정찰 대기를 타이머에 넣으면 적이 정찰 프로브를 잡을 때 덜 보인 최적 자리 대신 옆 칸이 골라진다(2026-11-08 밤 (93,39) 사건).
- 집결지(`updateRally`)는 48프레임마다, 지금 값과 32픽셀 넘게 다를 때만 `setRallyPoint` 를 낸다(매 프레임 명령은 APM 낭비).
  자동 자리는 본진 넥서스 기준 BFS 땅 거리(`groundDistance`)로 고른다. 직선 거리는 절벽 너머를 가깝다고 본다.

## OpenBW 전용 규칙: 같은 명령은 늘 같은 방식으로

이동 시간을 줄이고, 같은 명령열의 결과가 시드에 따라 흔들리지 않게 한다. 실게임(1.16.1)의 동작은 바뀌지 않는다.

| 이름 | 하는 일 |
|---|---|
| `lock` | 일꾼은 배정된 미네랄 덩이만 캔다. 엔진이 옆 덩이로 옮기면 되돌린다 |
| `site` | 건물은 넥서스와 미네랄 중심의 가운데에서 가장 가까운 칸에 짓는다. 지나가는 유닛 때문에 자리를 바꾸지 않고 비킬 때까지 기다린다. 파일런끼리는 가로 5칸 또는 세로 4칸 이상 띄운다 |
| `gate` | 줄이 있는 게이트를 비었다고 보지 않는다. 유닛이 막 나와 비는 게이트는 비었다고 본다 |
| `gas` | 가스 일꾼 3기를 덩이별 일꾼 수와 거리로 고르고, 들고 있던 미네랄은 먼저 반납한다. 정말 가스로 가는지 확인하고, 아니면 다시 보낸다 |

`bridge/tools/compare_rules.py`로 잰 결과다(명령열 7개 × 시드 8개, 목표가 완성된 프레임).

| 규칙 | 평균 | 시드에 따른 폭 (최대 - 최소) |
|---|---|---|
| 예전 | 4669 | 52 |
| `lock`만 | 4652 | 28 |
| `site`만 | 4580 | 122 |
| `gate`만 | 4669 | 52 |
| `gas`만 | 4654 | 48 |
| **모두** | **4544** | **10** |

폭이 가장 큰 것은 드라군 2기 명령열(38프레임)이다. `site`만 켜면 빨라지는 대신 흔들림이 커지므로 따로 쓰지 않는다.

## 스레드와 흐름

```
클라이언트 ──TCP──► readLoop ──inbox──► onFrame(handleMessages)
                                           │ step: pending_ 에 두고 매 프레임 tryExecute()
                                           │ reset: wantRestart_ → restartGame() → onStart 에서 응답
                                           ▼
클라이언트 ◄─TCP─── writeLoop ◄─outbox── reply()
```

- `step`은 명령이 실제로 내려진 프레임에 응답한다. 대기 중에는 `waitEvery_`마다 `wait`를 보낸다.
- 건설 명령은 `build()`를 내린 프레임에 응답하고(SC2 로그와 같은 규약), `BuildWatch`가 건물이 놓였는지 확인해
  막혔으면 같은 명령을 다시 내린다. 새 명령이 아니므로 로그에 더 찍히지 않는다.
- 건설 일꾼이 60프레임 동안 제자리면 덩이 사이에 갇힌 것으로 보고 다른 일꾼을 보낸다. 정상이면 늦어도 47프레임 안에 움직인다
  (OpenBW 562건). 200프레임 동안 반경 64픽셀을 벗어나지 못하는(왔다 갔다 하며 맴도는) 일꾼도 바꾼다.
  1.16.1 빌드에도 들어 있지만 실제 게임에서 확인하지는 않았다.
- 건물의 남은 시간은 엔진의 값에 72프레임을 더해 알린다. 엔진은 소환 마무리(71~72프레임)를 뺀 시간을 준다.
- 유닛은 그것을 만드는 건물(게이트, 로보틱스, 스타게이트) 가운데 가장 먼저 비는 곳에 시킨다.
- 아콘과 다크아콘은 합칠 템플러 가운데 가장 가까운 둘을 고른다. 건물이나 먼저 나온 아콘에 막혀 24프레임 동안 멈추면 빈 자리로 둘 다 보내 거기서 합친다.
  BWAPI는 합쳐지는 순간 완성이라고 알리지만 소환이 320프레임 더 걸린다. 소환이 끝난 프레임을 완성으로 센다.
  합치러 가는 템플러에게는 공격 명령을 주지 않는다.
- 같은 `id`의 `step`이 다시 오면 마지막 응답을 다시 보낸다.
- 클라이언트가 끊기면 대기 명령을 버리고 다음 연결을 기다린다.

## 조사로 확인된 사실과 코드의 대응 (2026-11-08, `docs/스타1-빌드최적화-설계.md` 참고)

| 사실 (출처: BWAPI 저장소 `bwapi/`, OpenBW/bwapi 포크) | 코드의 대응 |
|---|---|
| BWAPI 최신 릴리스 4.4.0(2019), LGPL-3.0, **스타1 1.16.1 전용**. Remastered 미지원(issue #859, 2021 이후 진전 없음) | 원본 경로는 1.16.1 + BWAPI 4.4.0으로 고정 |
| 공식 예제는 VS2017 `v141_xp`, Win32. 4.4.0부터 `BWAPILIB` 프로젝트 소스를 참조(미리 빌드된 lib 없음) | CMake `-DBWAPI_SRC`로 BWAPILIB 소스를 함께 컴파일 |
| AI 모듈 진입점 `gameInit`, `newAIModule` (`GameUpdate.cpp:333-396`) | `Dll.cpp` |
| BWAPIClient(공유 메모리 + 파이프)는 **같은 PC 전용**, 매 프레임 클라이언트 응답을 기다림(`Server.cpp:737-753`) | 원격 PC는 모듈 안 TCP 서버로. 프레임 블로킹은 `onFrame`에서 `waitLine` |
| `enableFlag`는 0프레임에서만(`GameImpl.cpp:238-243`) | `onStart`에서 호출 |
| `setGUI(false)` = `setFrameSkip(9999999)` (`GameDrawing.cpp:199-205`). `speed_override`가 있으면 `setLocalSpeed` 무시 | ini의 `speed_override`를 비움 |
| `restartGame()`은 싱글 플레이어 전용(`GameImpl.cpp:570-581`). bwheadless는 멀티 호스팅이라 동작하지 않을 가능성 | 1.16.1: `restartGame()`. OpenBW: `leaveGame()` + `auto_restart` |
| `setRandomSeed` 없음. 시드는 `bwapi.ini [starcraft] seed_override`(`Detours.cpp:112-124`). OpenBW 포크의 `setRandomSeed`는 시작 자리와 일꾼 방향이 정해진 뒤에야 먹어 쓰지 않고 `OPENBW_GAME_SEED`를 쓴다 | `#ifdef OPENBW` 분기, ini 예시에 `seed_override` |
| `Unit::build`는 일꾼이 놀고 있지 않아도 받는다(건설 중만 아니면). true 반환 ≠ 실행 보장 | `BuildWatch`로 건물 생성 확인 후 재발행 |
| `isTraining`은 인구 막힘 때 false | 쓰지 않음. 큐 길이와 남은 시간으로 게이트 선택 |
| OpenBW 포크는 **BWAPI 4.2.0** API, `.so`를 `dlopen`. Client 모드 "not supported". `setFrameSkip` 무효, 헤드리스는 무제한 속도 | 4.2.0에 있는 호출만 썼다(확인 필요: `setCommandOptimizationLevel`, `getFPS`) |
| OpenBW `restartGame()` 깨짐(BUGS.txt). `BWAPILauncher`가 `auto_restart != OFF`면 MPQ 재로딩 없이 다음 게임 | 위 `leaveGame()` 분기 |
| OpenBW에는 컴퓨터 AI가 없어 상대가 가만히 있음 | 빌드 실험에 유리. 1.16.1에서는 상대 종족·맵으로 공격을 피해야 함 |
| 인구는 2배 단위(`Player.h:292,303`) | `state`에 2로 나눠 넣음 |

여기 없는 호출(`getStaticMinerals`, `hasPower`, `canBuildHere`, `getTrainingQueue`, `getRemainingTrainTime`, `getLatencyFrames`)은
BWAPI 4.x 헤더에 있지만 이 모듈을 컴파일해 보지 않았으므로 첫 빌드에서 오류가 나면 헤더를 본다.

## 자동 기능과 SC2 봇의 차이 (시뮬레이터 적합값에 영향)

| 항목 | SC2 봇(incredibot-sct.py) | 이 실행기 |
|---|---|---|
| 일꾼 배분 | python-sc2 `distribute_workers()` (매 프레임, 비결정적) | 거리순 고정 배정, 놀면 자기 패치로 |
| 건설 일꾼 | python-sc2 `build()`가 고름 | 미네랄 안 든 가장 가까운 프로브 |
| 파일런 위치 | 넥서스→적 방향 3(첫), 5~7(이후) 무작위 | 5(첫), 7(이후) 고정 + 나선 탐색 |
| 게이트 위치 | 넥서스에서 가장 가까운 파일런 근처 | 첫 완성 파일런 주변 나선 탐색 |
| 질럿 게이트 배정 | 첫 완성 게이트 큐 + 빈 게이트로 재분배 | 큐 짧고 남은 시간 적은 게이트 |
| 시간 증폭 | 넥서스 에너지로 게이트에 사용 | 스타1에 없음 |
| 종료 프레임 | 다음 iteration 기록(+end_lag≈12) | 완성 이벤트 프레임 |
| 시간 단위 | 1 iteration ≈ 5.5 게임 루프 | 1 프레임 |

노이즈의 출처로 의심되던 일꾼 배분과 건설 위치를 결정론으로 바꿨다(작업 노트 10절). 같은 명령열을 여러 번 돌려
분산이 SC2(중앙값 5, 최대 50 iteration)보다 줄어드는지가 첫 실험이다.
