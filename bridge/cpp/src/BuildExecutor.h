// 빌드 명령 실행기 (BWAPI AI 모듈). protocol.md v1을 TCP로 받아 스타1 안에서 실행한다.
//
// 자동 기능(환경의 일부, 명령이 아님):
//   A1 일꾼 자동 채취 : 시작 일꾼과 새 프로브를 넥서스 근처 미네랄에 결정론적으로(거리순, 패치당 최대 2) 배정하고,
//                        놀고 있으면 배정 패치로 다시 보낸다.
//   A2 건설 일꾼 선택 : 미네랄을 들고 있지 않은 가장 가까운 프로브. 건물을 놓으면 A1이 다시 채취로 보낸다.
//   A3 건설 위치     : 파일런은 넥서스에서 적 본진 방향 N타일 주변, 게이트는 첫 파일런 주변. 나선 탐색 + canBuildHere/hasPower.
//   A4 게이트 배정   : 완성된 게이트 중 놀고 있는 것, 없으면 큐가 가장 짧고 남은 생산 시간이 가장 적은 것.
//   A5 실행 가능 판정 : 자원·인구·선행 건물·위치·일꾼이 모두 되는 첫 프레임에 명령을 내리고 그 프레임을 기록.
//   A6 종료 판정     : 목표 수째 질럿 완성 프레임(onUnitComplete).
//   A7 에피소드 재시작: reset → restartGame(). onStart에서 상태 초기화.
//   A8 속도         : setLocalSpeed(0), setFrameSkip, setGUI(false). 환경 변수 BUILD_EXEC_GUI=1이면 GUI 유지.
//   A9 로그         : 명령 실행 시점 관측을 JSON 줄로 파일에 남긴다(SC2 로그와 같은 10칸 state).
#pragma once
#include <BWAPI.h>

#include <chrono>
#include <fstream>
#include <map>
#include <set>
#include <memory>
#include <string>
#include <vector>

#include "TcpLineServer.h"

// 게임 사이에도 살아 있어야 하는 상태. BWAPI가 게임마다 모듈 객체를 지우므로(GameInternals.cpp) 프로세스 수명으로 둔다.
// Dll.cpp가 라이브러리를 고정(pin)해 두어 정적 객체가 내려가지 않는다.
struct ExecutorShared {
    TcpLineServer server;
    bool serverStarted = false;
    int lastId = -1;
    std::string lastReply;
    // reset 이 게임 재시작을 요구했을 때: 새 모듈 객체의 onStart 가 이 값으로 응답한다
    bool resetPending = false;
    int resetId = -1;
    int resetTarget = 0;
    int resetDragoons = 0;
    std::map<int, int> resetGoal;
    int resetSeed = -1;
    int nextRequestId = 100000;  // 라이브 요청 고유 id (프로세스 수명)
    int games = 0;               // 이 프로세스에서 시작한 게임 수 (game_id 에 쓴다)
    int startRolls = 0;          // 원하는 시작 자리가 나올 때까지 다시 시작한 횟수 (BUILD_EXEC_START_PLAYER)
};
ExecutorShared& executorShared();

class BuildExecutor : public BWAPI::AIModule {
public:
    BuildExecutor();
    ~BuildExecutor() override;

    void onStart() override;
    void onEnd(bool isWinner) override;
    void onFrame() override;
    void onUnitCreate(BWAPI::Unit unit) override;
    void onUnitComplete(BWAPI::Unit unit) override;
    void onUnitDestroy(BWAPI::Unit unit) override;
    void onUnitDiscover(BWAPI::Unit unit) override;   // 적 건물을 처음(다시) 볼 때: 안개 속에서도 기억한다
    void onSendText(std::string text) override;

private:
    // ---- 프로토콜
    void handleMessages();
    void handleMessage(const std::string& line);
    void reply(const std::string& json);
    std::string obsJson(int id, bool accepted, bool done, int endFrame, const std::string& error);
    std::vector<int> stateVector() const;
    void sendError(int id, const std::string& msg, bool fatal);
    void finishPending(bool accepted, const std::string& error);

    // ---- 자동 기능
    void setupSpeed();
    void assignMinerals();
    void autoMine();
    bool tryExecute(int action, std::string& why);
    bool conditionsMet(int action) const;      // 완성된 건물과 지금 인구로 되는가 (자원은 따지지 않는다)
    bool readyNow(int action) const;           // 기다림 없이 바로 실행되는가
    bool hasRoom(BWAPI::UnitType type) const;  // 전력이 닿는 자리가 있는가
    std::string impossible(int action) const;  // 논리적으로 불가능한 이유. 가능하거나 모르면 빈 글
    BWAPI::Unit freeGeyser() const;
    int mineralsReachable() const;             // 쓸 수 있는 미네랄 + 기지 둘레에 남은 미네랄
    int pylonsComing() const;                  // 짓는 중이거나 명령만 내린 파일런
    bool canAffordSupply(BWAPI::UnitType t) const;
    int queuedSupply() const;     // 큐에서 대기 중(생산 전)인 유닛의 인구 (BW 2배 단위)
    int supplyInUse() const;      // supplyUsed() + queuedSupply()
    BWAPI::Unit pickBuilder(BWAPI::TilePosition near, const std::vector<int>* exclude = nullptr) const;
    BWAPI::TilePosition findBuildTile(BWAPI::UnitType type, BWAPI::TilePosition anchor, int maxRadius, BWAPI::Unit builder, int pathMode = 0) const;
    BWAPI::Unit pickProducer(BWAPI::UnitType maker, bool* waiting = nullptr) const;
    int lineLeft(BWAPI::Unit producer) const;
    int buildLeft(BWAPI::Unit building) const;
    std::map<int, int> warpFrom_;                   // 건물 -> 남은 시간이 0 인 것을 처음 본 프레임
    int partsLeft(BWAPI::UnitType whole, bool now) const;   // 아콘 재료로 쓸 수 있는 템플러 수
    bool tryMerge(BWAPI::UnitType whole, std::string& why);
    std::string unitsJson() const;
    std::string linesJson() const;
    std::string laidOrder() const;
    std::string basesJson() const;
    bool geyserComing() const;
    BWAPI::Unit scout_ = nullptr;             // 멀티 자리를 보러 간 일꾼. 그 자리의 넥서스도 짓는다
    BWAPI::TilePosition scoutAnchor_;
    void spreadWorkers();
    void gatherArmy();
    BWAPI::Position quietSpot() const;
    mutable BWAPI::Position quietSpot_ = BWAPI::Positions::Invalid;   // 판마다 한 번 계산한다
    bool keepsPath(BWAPI::TilePosition t, BWAPI::UnitType type, bool strict = true) const;  // 길막 방지(A3). strict: 2칸 통로
    // ---- 시뮬레이터(OpenBW) 전용 규칙. 같은 명령이면 늘 같은 방식으로, 이동을 줄여 처리한다. 1.16.1 은 모두 꺼져 있다.
    // BUILD_EXEC_RULES 로 고른다: "all"(기본), "old"(모두 끔), 또는 쉼표로 이은 이름. 비교: bridge/tools/compare_rules.py
    struct Rules {
        bool lock = false;   // 일꾼은 배정된 덩이만 캔다. 엔진이 옆 덩이로 옮기면 되돌린다
        bool site = false;   // 건물 자리는 지나가는 유닛과 상관없이 광물 쪽에서 가장 가까운 칸
        bool gate = false;   // 줄이 있는 게이트를 비었다고 보지 않는다
        bool gas = false;    // 가스 일꾼 3기를 거리 대신 배정된 덩이로 고르고, 든 미네랄은 먼저 반납한다
        bool away = false;   // 못 본 멀티 자리로 일꾼이 가는 동안 다음 명령을 받는다. 예전엔 350~750프레임을 막았다
    } rules_;
    double siteBias_ = 0.5;                      // 건물 자리의 기준점: 넥서스(0) ~ 광물 중심(1)
    void setupRules();
    BWAPI::TilePosition siteTile(BWAPI::UnitType type) const;
    std::map<int, int> siteBlocked_;             // 자리(x*10000+y) -> build() 가 거부한 횟수
    std::map<int, BWAPI::Unit> toGas_;           // 든 미네랄을 반납하고 가스로 갈 일꾼 -> 가스 건물
    std::map<int, int> gasSent_;                 // 그 일꾼에게 가스로 가라고 한 프레임
    bool pendingOf(BWAPI::UnitType t) const;   // 명령은 냈지만 아직 놓이지 않은 건설이 있는가
    BWAPI::TilePosition findExpansion() const; // 앞마당 넥서스 자리 (멀티). 기지 수가 같으면 캐시
    BWAPI::TilePosition computeExpansion() const;
    const std::vector<int>& groundDistance() const;
    mutable std::vector<int> groundDist_;
    mutable BWAPI::TilePosition expansionCache_ = BWAPI::TilePositions::Invalid;
    mutable int expansionCacheDepots_ = -1;
    int nexusWaitSince_ = -1;                       // 앞마당 자리 대기 시작 프레임
    BWAPI::TilePosition nexusWaitAnchor_ = BWAPI::TilePositions::Invalid;
    void rebalanceWorkers(BWAPI::Unit depot);   // 멀티로 본진 초과 일꾼 이전
    std::string techJson() const;
    std::string upgradesJson() const;
    bool tryUpgrade(BWAPI::UpgradeType up, std::string& why);
    std::string progressText_;   // 우측 하단 진행 표시
    int progressPermille_ = -1;
    std::string watchesJson() const;
    std::string abandonedJson();
    int countCompleted(BWAPI::UnitType t) const;
    int countAll(BWAPI::UnitType t) const;
    void logObservation(int action, int frame);

    // ---- 상태 (server_, serverStarted_, lastId_, lastReply_ 는 executorShared() 의 참조: 게임 사이에도 유지)
    ExecutorShared& sh_;
    TcpLineServer& server_;
    bool& serverStarted_;
    bool inGame_ = false;
    int target_ = 0;
    int endFrame_ = -1;
    int zealotsCompleted_ = 0;
    // 목표는 질럿 target_ 기와 드라군 targetDragoons_ 기가 모두 완성되는 것 (reset 의 target, dragoons)
    int targetDragoons_ = 0;
    int dragoonsCompleted_ = 0;
    std::map<int, int> goal_;       // 그 밖의 유닛 목표: 행동 번호 -> 수 (reset 의 units)
    std::map<int, int> made_;       // 유닛 종류마다 완성된 수
    int madeOf(BWAPI::UnitType t) const;
    std::set<int> merging_;         // 아콘으로 합치라고 시킨 템플러
    struct Merge { BWAPI::Unit a, b; BWAPI::UnitType whole; int frame; BWAPI::Position pa, pb, spot; int tries; bool walking; int nearest, nearFrame; };
    std::vector<Merge> merges_;     // 아직 합쳐지지 않은 쌍
    std::set<int> summoned_;        // 소환이 끝난 아콘
    void checkMerges();
    BWAPI::Position openSpot(BWAPI::Unit a, BWAPI::Unit b, BWAPI::Position at, int skip) const;
    void checkGoal();               // 유닛이 완성될 때마다: 목표를 채웠으면 판을 끝낸다
    bool goalIssued() const;        // 목표 수만큼의 생산 명령을 모두 내렸다
    int cyberCores_ = 0;

    // 대기 중 요청 (한 번에 하나)
    struct Pending {
        bool active = false;
        int id = -1;
        std::string type;   // "step" 또는 "reset"
        int action = -1;
        int sinceFrame = 0;
        int untilFrame = 0;        // action 8(대기): 이 프레임이 되면 관측을 돌려준다
        int retries = 0;
        std::string never;         // 검증 모드: 논리 규칙이 불가능하다고 본 이유와 그 프레임
        int neverFrame = -1;
        bool awaitingEnd = false;  // 목표 수째 질럿 명령을 내렸다. 완성(종료 프레임)까지 응답을 미룬다
    } pending_;
    // 내려진 건설 명령의 감시. 응답은 명령 시점에 이미 보냈고(SC2 로그와 같은 규약), 여기서는
    // 일꾼이 도착해 건물을 놓았는지 확인하고, 막혔으면 같은 명령을 다시 내린다(새 명령이 아니다).
    struct BuildWatch {
        BWAPI::Unit builder = nullptr;
        BWAPI::UnitType type = BWAPI::UnitTypes::None;
        BWAPI::TilePosition anchor;
        BWAPI::TilePosition tile;      // build() 에 준 자리. 다음 건물은 이 자리를 피하고, 비용은 놓일 때까지 예약
        int issuedFrame = 0;
        int expectedCount = 0;   // 명령 시점의 해당 건물 수
        int retries = 0;
        std::vector<int> tried;  // 실패한 건설 프로브 ID (갇힌 프로브를 다시 고르지 않게)
        int requestId = -1;      // 라이브 v2: 이 건설을 요구한 요청
        BWAPI::Position from;    // 일꾼이 마지막으로 움직인 곳과 때. 오래 그대로면 갇힌 것이다
        int movedFrame = 0;
        BWAPI::Position area;    // 한자리를 맴도는지 보는 기준점과, 거기서 벗어난 때
        int areaFrame = 0;
    };
    // ---- 라이브 v2: 비동기 요청. 수명 queued → issued(건물: 놓일 때까지) → done | failed(사유)
    struct Request {
        int id = -1;
        int action = -1;
        std::string state;       // queued | issued | done | failed
        std::string reason;      // 대기 사유 또는 실패 사유
        int frameIn = 0, issuedFrame = -1, doneFrame = -1;
    };
    std::vector<Request> requests_;
    void processRequests();
    Request* findRequest(int id);
    std::string snapshotJson(int id);
    std::string requestsJson() const;
    std::string buildingsJson() const;
    void rebalanceBases();          // 일꾼 분배 규칙: 가스 3, 미네랄 기지당 덩이 2배수 → 3배수
    // 기지별 미네랄 일꾼 집계. 분배·새 일꾼 배정·일꾼 생산 넥서스·스냅샷이 모두 이것을 쓴다 (2026-11-08 밤: 셋이 서로 다르게 셌다)
    struct BaseLoad { BWAPI::Unit depot = nullptr; int patches = 0; std::vector<BWAPI::Unit> workers; std::vector<BWAPI::Unit> patchUnits; };
    std::vector<BaseLoad> baseLoads(bool completedOnly) const;
    BWAPI::Unit minedPatch(BWAPI::Unit u) const;     // 이 일꾼이 캐는 덩이 (가스·건설 일꾼이면 nullptr)
    BWAPI::Unit choosePatch(BWAPI::Unit u) const;    // 새 일꾼·놀던 일꾼의 덩이: 2배수 미만 기지 → 3배수 미만 → 가장 가까운 기지
    static int loadTier(const BaseLoad& b) { int n = static_cast<int>(b.workers.size()); return n < 2 * b.patches ? 0 : (n < 3 * b.patches ? 1 : 2); }
    static BWAPI::Unit leastLoadedPatch(const BaseLoad& b, const std::map<int, BWAPI::Unit>& assign);
    int lostUnits_ = 0, lostBuildings_ = 0, lastLossFrame_ = -1;
    int lastRebalanceFrame_ = 0;
    // 게임 식별자: 시작 시각(초) + 프로세스 안 게임 번호. 제어 루프가 재시작 뒤 저장 상태가 같은 게임인지 확인한다
    std::string gameId_;
    // 집결지: 0 자동(앞마당 길목·멀티 앞), 1 수동(rally 명령 때 화면 중앙), 2 끔(관리 안 함)
    int rallyMode_ = 0;
    BWAPI::Position rallyManual_ = BWAPI::Positions::Invalid;
    BWAPI::Position rallyNow_ = BWAPI::Positions::Invalid;
    int lastRallyFrame_ = -1000;
    BWAPI::Position rallyAuto() const;
    BWAPI::Position snapReachable(BWAPI::Position p, int radius) const;
    void updateRally();
    // 공격 목표: 본 적 있는 적 건물(안개 속 포함) 중 본진에서 가장 가까운 것 → 적 본진 추정 → 맵 중앙.
    // BWAPI 는 전체 맵 정보 없이는 안개 속 적 유닛과 적 시작 위치를 주지 않는다 (2026-11-08 밤: 적 건물을 못 본 채 attack → 맵 중앙에서 멈춤)
    struct SeenBuilding { BWAPI::UnitType type; BWAPI::Position pos; };
    std::map<int, SeenBuilding> enemyBuildings_;
    int lastEnemyPrune_ = 0;
    void pruneEnemyBuildings();      // 자리가 보이는데 건물이 없으면 지운다 (안 보는 사이 부서졌거나 떠서 옮겼다)
    BWAPI::Position attackTarget(std::string* kind) const;
    std::string lastWhy_;          // 마지막 대기 사유 (반복 거부 시 보고용)
    mutable std::vector<char> walkGrid_;   // 타일 보행 가능(정적 지형). 게임 시작 뒤 한 번 계산
    std::map<int, int> placeFailFrame_;    // 건물 유형별 마지막 자리 탐색 실패 프레임 (24프레임 쉼)
    std::vector<std::string> abandoned_;  // 포기한 건설(유형 이름). 다음 관측에 실어 보내고 비운다
    std::set<int> badTiles_;              // build() 가 거부한 자리 (x*10000+y). 같은 자리로 되풀이하지 않게
    std::vector<BuildWatch> watches_;
    void checkBuildWatches();
    bool issueBuild(BWAPI::UnitType type, BWAPI::TilePosition anchor, BWAPI::Unit& builderOut, BWAPI::TilePosition& tileOut, std::string& why,
                    const std::vector<int>* exclude = nullptr);
    bool isBuilder(BWAPI::Unit u) const;
    int& lastId_;
    std::string& lastReply_;
    // reset 응답 뒤 ~ 종료 전. 이 동안 명령이 없으면 onFrame에서 다음 명령을 기다리며 프레임을 멈춘다(프레임 블로킹).
    // AI가 생각하는 동안 게임 시간이 흐르지 않아야 같은 명령열이 같은 결과를 낸다.
    bool episodeActive_ = false;
    int blockTimeoutMs_ = 50;
    int seed_ = -1;  // reset의 seed. OpenBW에서만 setRandomSeed로 쓴다
    bool wantRestart_ = false;
    bool wrongStart_ = false;    // 시작 자리가 다르다: 응답하지 않고 게임을 다시 시작한다
    bool startFailed_ = false;   // 여러 번 다시 시작해도 원하는 자리가 나오지 않았다
    void restartMatch();
    // 보정용 기록(BUILD_EXEC_TRACE): 일꾼의 명령·대상이 바뀐 프레임과 건물·유닛이 생기고 완성된 프레임
    std::ofstream trace_;
    std::map<int, std::vector<int>> traceLast_;
    void openTrace();
    void traceFrame();
    int restartRequestedFrame_ = -1;
    int lastWaitFrame_ = 0;

    BWAPI::Unit mainNexus_ = nullptr;
    BWAPI::TilePosition enemyStart_ = BWAPI::TilePositions::Unknown;
    std::vector<BWAPI::Unit> patches_;             // 넥서스 근처 미네랄, 거리순
    std::vector<BWAPI::Unit> mainPatches_;         // 그중 본진의 것
    std::vector<BWAPI::Unit> geysers_;             // 본진 간헐천 (건설 위치가 가스 길을 막지 않게)
    std::map<int, BWAPI::Unit> workerPatch_;       // 프로브 ID -> 패치
    std::vector<BWAPI::Unit> startWorkers_;  // 완성 이벤트를 받은 시작 일꾼(OpenBW). 다 모이면 정해진 순서로 배정한다
    int startWorkersLeft_ = 0;
    std::vector<int> commandLog_;                  // 이번 에피소드의 명령열
    std::string logPath_;
    int waitEvery_ = 200;
    int frameSkip_ = 0;
    int liveFrameMs_ = 0;                                  // OpenBW 라이브 모드의 프레임 간격(밀리초). 0 이면 있는 힘껏
    std::chrono::steady_clock::time_point nextFrameAt_{};
    bool gui_ = false;
    // 인구 예약: 스타1은 큐에 넣은 유닛의 인구를 생산이 시작될 때 센다(supplyUsed 에 안 잡힘). 실행기가 내린 명령 기준으로
    // 직접 센다. 안 그러면 인구 한도를 넘는 질럿 명령이 통과해 영원히 시작되지 못하고 에피소드가 끝나지 않는다(2026-11-08).
    int issuedSupply_ = 0;      // BW 2배 단위
    int maxFrames_ = 40000;     // 이 프레임을 넘기면 대기 중 명령을 실패로 응답한다 (BUILD_EXEC_MAX_FRAMES). 0 이면 제한 없음(OpenBW 기본)
    // 동작하지 않는 명령의 종료 (BUILD_EXEC_NO_CHANGE_FRAMES): 명령을 기다리는 동안 유닛·건물·생산에 이만큼 변화가 없으면
    // accepted=false, done=true 로 끝낸다. -1 이면 가장 긴 생산·건설 시간의 1.5배(OpenBW 기본), 0 이면 끔(1.16.1 기본)
    int noChangeFrames_ = 0;
    bool endsOnFailure() const { return noChangeFrames_ != 0 && !live_; }
    // 논리 규칙(impossible). BUILD_EXEC_LOGIC=0 이면 검증 모드: 규칙은 기록만 하고 명령은 게임에 계속 시도한다 (tools/verify_logic.py)
    bool logic_ = true;
    bool probing() const { return endsOnFailure() && !logic_; }
    mutable std::map<int, std::pair<int, bool>> room_;  // 건물 유형 -> (검사한 프레임, 자리 있음). 비싸서 24프레임마다 한 번만 한다
    bool ended_ = false;        // 이 판은 끝났다(목표 달성 또는 실패). 다음 reset 까지 명령을 받지 않는다
    int lastChangeFrame_ = 0;
    std::vector<int> lastProgress_;
    std::vector<int> progress() const;
    int noChangeLimit() const;
    int curSpeed_ = -1;         // 에피소드 중 0(최대), 대기 중 42(보통) — 창이 응답하게
    bool live_ = false;
    int reserveMinerals_ = 0;   // 예비 자원(reserve 메시지): 이 아래로는 쓰지 않는다
    int reserveGas_ = 0;
    std::string hudText_;       // 화면 상태 표시(hud 메시지), 줄 구분 '|'         // 라이브 모드: 사람과 함께. 프레임 블로킹·재시작 없음, 기본 속도, 채팅을 text 로 전달
};
