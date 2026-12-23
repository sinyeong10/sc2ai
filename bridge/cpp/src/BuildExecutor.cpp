#include "BuildExecutor.h"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <fstream>
#include <sstream>
#include <thread>
#include <tuple>

#include "MiniJson.h"

using namespace BWAPI;
namespace mj = minijson;

namespace {
const int kProtocolVersion = 1;
const int kDefaultPort = 15800;
const int kMaxBuildRetries = 200;      // 건설 재발행 상한 (24프레임 간격 → 약 80초 분량). 실행 보장: 프로브·자리를 바꿔 가며 끝까지
const int kBuildConfirmFrames = 600;   // 건설 명령 뒤 건물이 생기지 않으면 다시 내리는 한계
const int kMaxStartRolls = 64;         // 원하는 시작 자리를 찾아 다시 시작하는 상한 (2인 맵이면 평균 2번)
const int kJammedFrames = 60;          // 건설 일꾼이 이만큼 제자리면 갇힌 것. 정상이면 늦어도 47프레임 안에 움직인다 (OpenBW 562건 실측, 2026-12-23)
const int kGasConfirmFrames = 8;       // 가스로 가라는 명령이 먹었는지 이만큼 뒤에 확인한다. 무시되는 때가 있다
const int kPacingFrames = 200;         // 120 이면 곧 도착할 일꾼까지 바꿔 멀쩡한 330판 중 9판이 달라졌다. 이만큼 지나도 kPacingRange 를 벗어나지 못하면 한자리를 맴도는 것. 제자리 검사로는 못 잡는다 (2026-12-23, P2 에서 600프레임을 잃음)
const int kPacingRange = 64;
const int kReissueInterval = 24;       // 재발행 최소 간격(프레임). 매 프레임 재발행하면 프로브를 순식간에 다 써 버린다

const char* kActionNames[] = {"worker", "pylon", "gateway", "zealot"};

std::string envOr(const char* name, const std::string& dflt) {
    const char* v = std::getenv(name);
    return v && *v ? std::string(v) : dflt;
}

UnitType typeOf(int action) {
    switch (action) {
        case 0: return UnitTypes::Protoss_Probe;
        case 1: return UnitTypes::Protoss_Pylon;
        case 2: return UnitTypes::Protoss_Gateway;
        case 3: return UnitTypes::Protoss_Zealot;
        case 4: return UnitTypes::Protoss_Nexus;
        case 5: return UnitTypes::Protoss_Assimilator;
        case 6: return UnitTypes::Protoss_Cybernetics_Core;
        case 7: return UnitTypes::Protoss_Dragoon;
        case 10: return UnitTypes::Protoss_Citadel_of_Adun;
        case 11: return UnitTypes::Protoss_Templar_Archives;
        case 12: return UnitTypes::Protoss_High_Templar;
        case 13: return UnitTypes::Protoss_Dark_Templar;
        case 14: return UnitTypes::Protoss_Forge;
        case 18: return UnitTypes::Protoss_Robotics_Facility;
        case 19: return UnitTypes::Protoss_Robotics_Support_Bay;
        case 20: return UnitTypes::Protoss_Observatory;
        case 21: return UnitTypes::Protoss_Stargate;
        case 22: return UnitTypes::Protoss_Fleet_Beacon;
        case 23: return UnitTypes::Protoss_Arbiter_Tribunal;
        case 24: return UnitTypes::Protoss_Shuttle;
        case 25: return UnitTypes::Protoss_Reaver;
        case 26: return UnitTypes::Protoss_Observer;
        case 27: return UnitTypes::Protoss_Scout;
        case 28: return UnitTypes::Protoss_Corsair;
        case 29: return UnitTypes::Protoss_Carrier;
        case 30: return UnitTypes::Protoss_Arbiter;
        case 31: return UnitTypes::Protoss_Archon;
        case 32: return UnitTypes::Protoss_Dark_Archon;
        default: return UnitTypes::None;
    }
}
const int kLastAction = 32;
const int kWarpFrames = 72;      // 건물의 남은 시간이 0 이 된 뒤 완성까지

// 관측과 스냅샷에 싣는 이름. 파이썬의 bridge/live/intents.py 와 같다
struct Named { const char* key; UnitType t; };
const std::vector<Named> kBuildings = {
    {"nexus", UnitTypes::Protoss_Nexus}, {"pylon", UnitTypes::Protoss_Pylon}, {"gateway", UnitTypes::Protoss_Gateway},
    {"assimilator", UnitTypes::Protoss_Assimilator}, {"core", UnitTypes::Protoss_Cybernetics_Core},
    {"citadel", UnitTypes::Protoss_Citadel_of_Adun}, {"archives", UnitTypes::Protoss_Templar_Archives},
    {"forge", UnitTypes::Protoss_Forge}, {"robotics", UnitTypes::Protoss_Robotics_Facility},
    {"support_bay", UnitTypes::Protoss_Robotics_Support_Bay}, {"observatory", UnitTypes::Protoss_Observatory},
    {"stargate", UnitTypes::Protoss_Stargate}, {"fleet_beacon", UnitTypes::Protoss_Fleet_Beacon},
    {"tribunal", UnitTypes::Protoss_Arbiter_Tribunal}};
const std::vector<Named> kUnits = {
    {"zealot", UnitTypes::Protoss_Zealot}, {"dragoon", UnitTypes::Protoss_Dragoon}, {"high_templar", UnitTypes::Protoss_High_Templar},
    {"dark_templar", UnitTypes::Protoss_Dark_Templar}, {"probe", UnitTypes::Protoss_Probe}, {"shuttle", UnitTypes::Protoss_Shuttle},
    {"reaver", UnitTypes::Protoss_Reaver}, {"observer", UnitTypes::Protoss_Observer}, {"scout", UnitTypes::Protoss_Scout},
    {"corsair", UnitTypes::Protoss_Corsair}, {"carrier", UnitTypes::Protoss_Carrier}, {"arbiter", UnitTypes::Protoss_Arbiter},
    {"archon", UnitTypes::Protoss_Archon}, {"dark_archon", UnitTypes::Protoss_Dark_Archon}};

// 템플러 둘이 합쳐서 되는 유닛. 생산 건물도 비용도 새 인구도 없다
bool isMerge(UnitType t) { return t == UnitTypes::Protoss_Archon || t == UnitTypes::Protoss_Dark_Archon; }
UnitType partOf(UnitType t) { return t == UnitTypes::Protoss_Archon ? UnitTypes::Protoss_High_Templar : UnitTypes::Protoss_Dark_Templar; }

UpgradeType upgradeOf(int action) {
    switch (action) {
        case 15: return UpgradeTypes::Protoss_Ground_Weapons;
        case 16: return UpgradeTypes::Protoss_Ground_Armor;
        case 17: return UpgradeTypes::Protoss_Plasma_Shields;
        default: return UpgradeTypes::None;
    }
}
// 유닛을 언제나 같은 순서로 본다: 시작할 때 있던 유닛은 위치 순, 그 뒤에 생긴 유닛은 생긴 순.
// getUnits() 의 순회 순서와 OpenBW 가 시작 유닛에 매기는 ID 는 메모리 주소에 따라 달라져, 같은 명령열인데 결과가 갈렸다
// (2026-12-22). 1.16.1 은 기존 기록과 맞게 원래 순서를 유지한다
std::map<int, int> startRank;

void rankStartUnits() {
    startRank.clear();
    std::vector<Unit> all;
    for (auto u : Broodwar->getAllUnits()) all.push_back(u);
    std::sort(all.begin(), all.end(), [](Unit a, Unit b) {
        Position p = a->getPosition(), q = b->getPosition();
        if (p != q) return p.x != q.x ? p.x < q.x : p.y < q.y;
        return a->getType().getID() < b->getType().getID();
    });
    for (size_t i = 0; i < all.size(); ++i) startRank[all[i]->getID()] = static_cast<int>(i);
}

bool unitBefore(Unit a, Unit b) {
#ifdef OPENBW
    auto rank = [](Unit u) {
        auto it = startRank.find(u->getID());
        return it != startRank.end() ? it->second : 1000000 + u->getID();
    };
    return rank(a) < rank(b);
#else
    return a->getID() < b->getID();
#endif
}

std::vector<Unit> ordered(const Unitset& units) {
    std::vector<Unit> out(units.begin(), units.end());
#ifdef OPENBW
    std::sort(out.begin(), out.end(), unitBefore);
#endif
    return out;
}
std::vector<Unit> myUnits() { return ordered(Broodwar->self()->getUnits()); }

// 이 행동이 만드는 것의 생산·건설·연구 시간(프레임)
int buildFrames(int a) {
    if (upgradeOf(a) != UpgradeTypes::None) return upgradeOf(a).upgradeTime(upgradeOf(a).maxRepeats());
    return typeOf(a) != UnitTypes::None ? typeOf(a).buildTime() : 0;
}

bool knownAction(int a) { return typeOf(a) != UnitTypes::None || upgradeOf(a) != UpgradeTypes::None; }
}  // namespace

ExecutorShared& executorShared() {
    static ExecutorShared* s = new ExecutorShared();  // 프로세스 종료 때 소멸자를 돌리지 않는다(스레드 join 중 교착 방지)
    return *s;
}

BuildExecutor::BuildExecutor()
    : sh_(executorShared()), server_(sh_.server), serverStarted_(sh_.serverStarted),
      lastId_(sh_.lastId), lastReply_(sh_.lastReply) {}
// 서버는 멈추지 않는다. 게임이 끝나면 BWAPI가 이 객체를 지우고 다음 게임에서 새로 만들지만 연결은 유지된다.
BuildExecutor::~BuildExecutor() = default;

// ------------------------------------------------------------------ 수명
void BuildExecutor::onStart() {
    inGame_ = true;
    // 시작 자리 고정. OpenBW 는 게임을 만들 때 시드로 자리를 섞으므로(sync.h start_game) 원하는 자리가 나올 때까지
    // 시드를 정해진 규칙으로 바꿔 가며 다시 시작한다(restartMatch). 같은 시드면 늘 같은 게임에 닿는다.
    // 받아 둔 reset 은 건드리지 않는다. 맞는 자리의 게임이 응답한다
    const int wantStart = std::atoi(envOr("BUILD_EXEC_START_PLAYER", "-1").c_str());
    wrongStart_ = startFailed_ = false;
    if (wantStart >= 0 && Broodwar->self()->getID() != wantStart) {
        if (++sh_.startRolls <= kMaxStartRolls) { wrongStart_ = true; return; }
        startFailed_ = true;
    }
    sh_.startRolls = 0;
    endFrame_ = -1;
    zealotsCompleted_ = 0;
    dragoonsCompleted_ = 0;
    made_.clear();
    merging_.clear();
    merges_.clear();
    summoned_.clear();
    warpFrom_.clear();
    goal_.clear();
    cyberCores_ = 0;
    siteBlocked_.clear();
    toGas_.clear();
    gasSent_.clear();
    setupRules();
    commandLog_.clear();
    workerPatch_.clear();
    patches_.clear();
    watches_.clear();
    mainNexus_ = nullptr;
    wantRestart_ = false;
    lastWaitFrame_ = 0;
    badTiles_.clear();
    walkGrid_.clear();
    placeFailFrame_.clear();
    groundDist_.clear();
    quietSpot_ = Positions::Invalid;
    lastRebalanceFrame_ = 0;
    expansionCache_ = TilePositions::Invalid;
    scout_ = nullptr;
    expansionCacheDepots_ = -1;
    gameId_ = std::to_string(static_cast<long long>(std::time(nullptr))) + "-" + std::to_string(++sh_.games);
    enemyBuildings_.clear();
    lastEnemyPrune_ = 0;
    rallyMode_ = 0;
    rallyManual_ = rallyNow_ = Positions::Invalid;
    lastRallyFrame_ = -1000;
    // 이전 모듈 객체가 reset 을 받고 게임을 재시작한 경우: 목표·시드를 넘겨받는다(응답은 아래에서)
    if (sh_.resetPending) {
        target_ = sh_.resetTarget;
        targetDragoons_ = sh_.resetDragoons;
        goal_ = sh_.resetGoal;
        seed_ = sh_.resetSeed;
        pending_ = Pending();
        pending_.active = true;
        pending_.id = sh_.resetId;
        pending_.type = "reset";
        sh_.resetPending = false;
    }

    waitEvery_ = std::atoi(envOr("BUILD_EXEC_WAIT_EVERY", "200").c_str());
    frameSkip_ = std::atoi(envOr("BUILD_EXEC_FRAME_SKIP", "0").c_str());
    gui_ = envOr("BUILD_EXEC_GUI", "0") == "1";
    logPath_ = envOr("BUILD_EXEC_LOG", "build_exec_log.jsonl");
#ifdef OPENBW
    maxFrames_ = std::atoi(envOr("BUILD_EXEC_MAX_FRAMES", "0").c_str());
    noChangeFrames_ = std::atoi(envOr("BUILD_EXEC_NO_CHANGE_FRAMES", "-1").c_str());
#else
    maxFrames_ = std::atoi(envOr("BUILD_EXEC_MAX_FRAMES", "40000").c_str());
    noChangeFrames_ = std::atoi(envOr("BUILD_EXEC_NO_CHANGE_FRAMES", "0").c_str());
#endif
    logic_ = envOr("BUILD_EXEC_LOGIC", "1") != "0";
    liveFrameMs_ = std::atoi(envOr("BUILD_EXEC_LIVE_FRAME_MS", "0").c_str());
    room_.clear();
    ended_ = false;
    lastChangeFrame_ = 0;
    lastProgress_.clear();
    issuedSupply_ = Broodwar->self()->supplyUsed();
    curSpeed_ = -1;

    if (!serverStarted_) {
        std::string host = envOr("BUILD_EXEC_HOST", "0.0.0.0");
        int port = std::atoi(envOr("BUILD_EXEC_PORT", "15800").c_str());
        // 여러 게임을 한꺼번에 띄울 때: 빈 포트를 직접 열고 그 번호를 파일에 적는다. 부르는 쪽이 미리 고르면 두 게임이 같은 포트를
        // 열 수 있다. Windows 의 SO_REUSEADDR 은 그것을 막지 않아, 남의 게임에 붙어 엉뚱한 응답을 받았다 (2026-12-23)
        const std::string portFile = envOr("BUILD_EXEC_PORT_FILE", "");
        if (!portFile.empty()) port = 0;
        else if (port <= 0) port = kDefaultPort;
        serverStarted_ = server_.start(host, port);
        if (serverStarted_ && !portFile.empty()) std::ofstream(portFile) << server_.port() << '\n';
        Broodwar->printf("BuildExecutor: %s %s:%d", serverStarted_ ? "listening" : server_.lastError().c_str(), host.c_str(), port);
    }

    Broodwar->enableFlag(Flag::UserInput);  // 디버그용 수동 조작 허용. 학습 중에는 손대지 않는다
    setupSpeed();

    for (auto u : myUnits())
        if (u->getType().isResourceDepot()) mainNexus_ = u;
    if (Broodwar->enemy()) enemyStart_ = Broodwar->enemy()->getStartLocation();
    if (enemyStart_ == TilePositions::Unknown || enemyStart_ == TilePositions::None) {
        // 적 위치를 모르면 맵 중앙을 향한다
        enemyStart_ = TilePosition(Broodwar->mapWidth() / 2, Broodwar->mapHeight() / 2);
    }
    rankStartUnits();
    assignMinerals();
    openTrace();

    // 이전 에피소드가 reset을 기다리다 재시작된 경우: 첫 프레임 관측을 돌려준다
    if (pending_.active && pending_.type == "reset" && startFailed_) {
        sendError(pending_.id, "start player " + std::to_string(wantStart) + " not available on this map", true);
        pending_ = Pending();
    } else if (pending_.active && pending_.type == "reset") {
        lastId_ = pending_.id;
        lastReply_ = obsJson(pending_.id, true, false, -1, "");
        reply(lastReply_);
        pending_ = Pending();
        episodeActive_ = true;
    }
}

void BuildExecutor::setupRules() {
    rules_ = Rules();
#ifdef OPENBW
    const std::string want = envOr("BUILD_EXEC_RULES", "all");
    auto on = [&](const char* name) { return want == "all" || ("," + want + ",").find("," + std::string(name) + ",") != std::string::npos; };
    rules_.lock = on("lock");
    rules_.site = on("site");
    rules_.gate = on("gate");
    rules_.gas = on("gas");
    rules_.away = on("away");
    siteBias_ = std::atof(envOr("BUILD_EXEC_SITE_BIAS", "0.5").c_str());
#endif
}

void BuildExecutor::onEnd(bool) {
    inGame_ = false;
    if (trace_.is_open()) trace_.close();
}

void BuildExecutor::restartMatch() {
#ifdef OPENBW
    // OpenBW: restartGame()이 동작하지 않는다(BUGS.txt). 게임을 떠나면 BWAPILauncher가
    // auto_restart != OFF 일 때 같은 설정으로 다음 게임을 만든다(MPQ는 다시 읽지 않음).
    // 자리와 시작 유닛의 방향은 게임을 만들 때 정해지므로 시드는 그 전에 넘긴다. 엔진은 원래 시계로 시드를 정한다.
    // build_openbw.py 가 sync.h 사본에 이 환경 변수를 읽는 줄을 넣어 둔다. 원본 1.16.1은 bwapi.ini의 seed_override로 고정한다.
    std::string seed;
    if (sh_.resetPending && sh_.resetSeed >= 0)
        seed = std::to_string(static_cast<unsigned>(sh_.resetSeed) + 0x9E3779B9u * static_cast<unsigned>(sh_.startRolls));
#ifdef _WIN32
    _putenv_s("OPENBW_GAME_SEED", seed.c_str());
#else
    setenv("OPENBW_GAME_SEED", seed.c_str(), 1);
#endif
    Broodwar->leaveGame();
#else
    Broodwar->restartGame();  // 싱글 플레이어에서만 동작. onEnd → onStart 순으로 다시 들어온다
#endif
}

void BuildExecutor::openTrace() {
    traceLast_.clear();
    std::string path = envOr("BUILD_EXEC_TRACE", "");
    if (path.empty() || !mainNexus_) return;
    trace_.open(path, std::ios::trunc);
    mj::Writer w;
    std::vector<int> facing;  // 시작 일꾼이 바라보는 방향(도). 엔진이 게임을 만들 때 시드로 정한다
    for (auto u : myUnits()) if (u->getType().isWorker()) facing.push_back(static_cast<int>(u->getAngle() * 57.2958));
    w.key("seed").value(envOr("OPENBW_GAME_SEED", "")).key("facing").intArray(facing);
    w.key("nexus_tile").intArray({mainNexus_->getTilePosition().x, mainNexus_->getTilePosition().y});
    w.key("enemy_tile").intArray({enemyStart_.x, enemyStart_.y});
    w.key("nexus").intArray({mainNexus_->getPosition().x, mainNexus_->getPosition().y});
    trace_ << w.str() << '\n';
    for (size_t i = 0; i < patches_.size(); ++i) {
        mj::Writer p;
        p.key("patch").value(static_cast<int>(i)).key("id").value(patches_[i]->getID())
         .key("x").value(patches_[i]->getPosition().x).key("y").value(patches_[i]->getPosition().y).key("distance").value(patches_[i]->getDistance(mainNexus_));
        trace_ << p.str() << '\n';
    }
}

// 한 줄 = [프레임, 유닛 ID, 유형, 완성, 명령, 대상 ID, 운반(1 미네랄, 2 가스), x, y]. 앞의 여섯 가지(유형~운반) 중 바뀐 것이 있을 때만 적는다
void BuildExecutor::traceFrame() {
    for (auto u : myUnits()) {
        Unit t = u->getOrderTarget();
        std::vector<int> now{u->getType().getID(), u->isCompleted(), u->getOrder().getID(), t ? t->getID() : -1,
                             u->isCarryingMinerals() ? 1 : u->isCarryingGas() ? 2 : 0};
        auto it = traceLast_.find(u->getID());
        if (it != traceLast_.end() && it->second == now) continue;
        traceLast_[u->getID()] = now;
        trace_ << '[' << Broodwar->getFrameCount() << ',' << u->getID();
        for (int v : now) trace_ << ',' << v;
        trace_ << ',' << u->getPosition().x << ',' << u->getPosition().y << "]\n";
    }
}

void BuildExecutor::setupSpeed() {
    Broodwar->setLocalSpeed(0);
    Broodwar->setFrameSkip(frameSkip_);
    Broodwar->setGUI(gui_);
    Broodwar->setCommandOptimizationLevel(0);  // 명령을 합치지 않는다. 한 프레임 한 명령의 기록을 지킨다
}

// ------------------------------------------------------------------ 매 프레임
void BuildExecutor::onFrame() {
    if (!inGame_) return;
    if (wrongStart_) { inGame_ = false; restartMatch(); return; }
    if (server_.takeDisconnectEvent() && pending_.active) {
        pending_ = Pending();  // 상대가 끊겼다. 대기 명령 취소
    }
    handleMessages();

    // 프레임 블로킹: 에피소드 중 명령이 없으면 다음 메시지가 올 때까지 이 프레임에서 멈춘다.
    // AI의 생각 시간·네트워크 지연이 게임 시간에 섞이지 않는다. 끊기면 풀린다.
#ifdef OPENBW
    // 창도 사람도 없으므로 에피소드 밖에서도(접속 전, 종료 뒤) 멈춰 기다린다. 안 그러면 노는 동안 코어 하나를 다 쓴다
    auto idle = [&] { return !live_ && !pending_.active && !wantRestart_; };
#else
    auto idle = [&] { return !live_ && episodeActive_ && !pending_.active && endFrame_ < 0 && server_.connected() && !wantRestart_; };
#endif
    while (idle()) {
        std::string line;
        if (server_.waitLine(line, blockTimeoutMs_)) handleMessage(line);
        if (server_.takeDisconnectEvent()) { pending_ = Pending(); episodeActive_ = false; }
    }

    if (wantRestart_) {
        wantRestart_ = false;
        restartMatch();
        return;
    }

#ifdef OPENBW
    // 창이 없는 OpenBW 는 있는 힘껏 돈다. 라이브 제어 루프를 시험할 때는 사람이 하는 게임처럼 시계에 맞춰 흐르게 한다
    if (live_ && liveFrameMs_ > 0) {
        nextFrameAt_ = std::max(nextFrameAt_ + std::chrono::milliseconds(liveFrameMs_), std::chrono::steady_clock::now() - std::chrono::seconds(1));
        std::this_thread::sleep_until(nextFrameAt_);
    }
#endif

    if (trace_.is_open()) traceFrame();
    checkBuildWatches();
    checkMerges();
    for (auto u : Broodwar->self()->getUnits())
        if (u->getType().isBuilding() && !u->isCompleted() && u->getRemainingBuildTime() == 0) warpFrom_.emplace(u->getID(), Broodwar->getFrameCount());
    autoMine();
#ifdef OPENBW
    // 덩이는 하나씩 마른다(1500). 남는 일꾼을 옮기는 규칙은 학습하는 판에서도 같아야 한다. 기지가 하나면 아무 일도 하지 않는다
    if (!live_ && Broodwar->getFrameCount() - lastRebalanceFrame_ >= 24) { spreadWorkers(); gatherArmy(); lastRebalanceFrame_ = Broodwar->getFrameCount(); }
#endif
    if (live_) {
        if (Broodwar->getFrameCount() % 1200 == 0) badTiles_.clear();  // 거부 자리는 일시적일 수 있다(유닛이 서 있던 경우)
        processRequests();
        if (Broodwar->getFrameCount() - lastRebalanceFrame_ >= 24) { rebalanceBases(); lastRebalanceFrame_ = Broodwar->getFrameCount(); }
        if (Broodwar->getFrameCount() - lastRallyFrame_ >= 48) { updateRally(); lastRallyFrame_ = Broodwar->getFrameCount(); }
        if (Broodwar->getFrameCount() - lastEnemyPrune_ >= 24) { pruneEnemyBuildings(); lastEnemyPrune_ = Broodwar->getFrameCount(); }
        if (rallyNow_.isValid()) {
            Broodwar->drawCircleMap(rallyNow_, 12, rallyMode_ == 1 ? Colors::Yellow : Colors::Green, false);
            Broodwar->drawTextMap(rallyNow_.x - 14, rallyNow_.y - 22, "rally%s", rallyMode_ == 1 ? "" : " (auto)");
        }
    }
    // 업그레이드 중인 건물(포지) 위에 '업그레이드 L레벨 남은초'와 작은 막대
    for (auto u : myUnits()) {
        if (!u->isUpgrading()) continue;
        UpgradeType up = u->getUpgrade();
        int lvl = Broodwar->self()->getUpgradeLevel(up) + 1;
        int total = std::max(1, up.upgradeTime(lvl)), rem = u->getRemainingUpgradeTime();
        Position pp = u->getPosition();
        Broodwar->drawTextMap(pp.x - 40, pp.y - 36, "%s L%d %ds", up.getName().substr(8).c_str(), lvl, rem / 24);
        Broodwar->drawBoxMap(pp.x - 40, pp.y - 24, pp.x + 40, pp.y - 20, Colors::Grey, false);
        int fill = 80 * (total - rem) / total;
        if (fill > 0) Broodwar->drawBoxMap(pp.x - 39, pp.y - 23, pp.x - 40 + fill, pp.y - 21, Colors::Cyan, true);
    }
    {
        // 우측 하단: 진행 중인 업그레이드마다 막대 하나 (진행률 막대 위로 쌓는다)
        int yy = 262;
        for (auto u : myUnits()) {
            if (!u->isUpgrading()) continue;
            UpgradeType up = u->getUpgrade();
            int lvl = Broodwar->self()->getUpgradeLevel(up) + 1;
            int total = std::max(1, up.upgradeTime(lvl)), rem = u->getRemainingUpgradeTime();
            int fill = 200 * (total - rem) / total;
            Broodwar->drawTextScreen(430, yy - 11, "%s L%d  %ds", up.c_str(), lvl, rem / 24);
            Broodwar->drawBoxScreen(430, yy, 630, yy + 6, Colors::Grey, false);
            if (fill > 0) Broodwar->drawBoxScreen(431, yy + 1, 430 + fill, yy + 5, Colors::Cyan, true);
            yy -= 22;
        }
    }
    if (!progressText_.empty()) {
        // 우측 하단(하단 UI 패널 바로 위): 글 한 줄 + 막대
        const int x0 = 430, y0 = 286, w = 200, hgt = 8;
        Broodwar->drawTextScreen(x0, y0 - 12, "%s", progressText_.c_str());
        if (progressPermille_ >= 0) {
            Broodwar->drawBoxScreen(x0, y0, x0 + w, y0 + hgt, Colors::Grey, false);
            int fill = w * progressPermille_ / 1000;
            if (fill > 0) Broodwar->drawBoxScreen(x0 + 1, y0 + 1, x0 + fill, y0 + hgt - 1, Colors::Green, true);
        }
    }
    if (!hudText_.empty()) {
        int y = 4;
        size_t start = 0;
        while (start <= hudText_.size()) {
            size_t end = hudText_.find('|', start);
            std::string line = hudText_.substr(start, end == std::string::npos ? std::string::npos : end - start);
            Broodwar->drawTextScreen(4, y, "%s", line.c_str());
            y += 12;
            if (end == std::string::npos) break;
            start = end + 1;
        }
    }

    // 에피소드 중에는 최대 속도, 대기 중에는 보통 속도(창이 응답하고 CPU 를 덜 쓴다)
    int wantSpeed = live_ ? -1 : ((episodeActive_ || pending_.active) ? 0 : 42);  // 라이브: 게임 기본 속도
    if (wantSpeed != curSpeed_) { Broodwar->setLocalSpeed(wantSpeed); curSpeed_ = wantSpeed; }

    if (pending_.active && pending_.type == "step") {
        // 안전장치: 실행 불가능한 명령(인구·자원이 영원히 안 되는 경우)으로 게임이 끝없이 돌지 않게 한다
        if (maxFrames_ > 0 && Broodwar->getFrameCount() > maxFrames_) {
            finishPending(false, "frame limit " + std::to_string(maxFrames_));
            return;
        }
        // 적도 사람도 없으면 가장 긴 건설보다 오래 아무 변화가 없는 판은 앞으로도 바뀌지 않는다
        if (endsOnFailure() && pending_.action != 8 && endFrame_ < 0) {
            int now = Broodwar->getFrameCount();
            std::vector<int> cur = progress();
            if (cur != lastProgress_) { lastProgress_ = cur; lastChangeFrame_ = now; }
            int since = std::max(lastChangeFrame_, pending_.sinceFrame), limit = noChangeLimit();
            if (now - since >= limit) {
                finishPending(false, "no change for " + std::to_string(limit) + " frames (waiting: "
                              + (pending_.awaitingEnd ? "last unit" : lastWhy_) + ")");
                return;
            }
        }
        if (pending_.awaitingEnd) {
            // 마지막 질럿 명령은 완성까지 기다렸다가 done=true, end_frame과 함께 응답한다 (SimBackend와 같은 의미)
            if (endFrame_ >= 0) finishPending(true, "");
            else if (Broodwar->getFrameCount() - lastWaitFrame_ >= waitEvery_) {
                lastWaitFrame_ = Broodwar->getFrameCount();
                mj::Writer w;
                w.key("type").value("wait").key("id").value(pending_.id).key("frame").value(lastWaitFrame_).key("reason").value("awaiting last unit");
                reply(w.str());
            }
            return;
        }
        if (pending_.action == 8) {
            if (Broodwar->getFrameCount() >= pending_.untilFrame) {
                // 에피소드가 끝난 뒤의 대기도 허용한다(측정용). done 은 endFrame_ 로 판단된다
                std::string out = obsJson(pending_.id, true, endFrame_ >= 0 || ended_, endFrame_, "");
                lastId_ = pending_.id;
                lastReply_ = out;
                pending_ = Pending();
                reply(out);
            }
            return;
        }
        if (endFrame_ >= 0) {
            finishPending(false, "episode already finished");
            return;
        }
        std::string why;
        if (tryExecute(pending_.action, why)) {
            int frame = Broodwar->getFrameCount();
            commandLog_.push_back(pending_.action);
            logObservation(pending_.action, frame);
            if ((pending_.action == 3 || (pending_.action == 7 && targetDragoons_ > 0) || goal_.count(pending_.action)) && goalIssued()) {
                pending_.awaitingEnd = true;  // 종료 프레임은 onUnitComplete가 정한다
                lastWaitFrame_ = frame;
            } else {
                finishPending(true, "");
            }
        } else if (!probing() && why.rfind("fatal:", 0) == 0) {
            // 영원히 불가능한 명령(인구 한도 초과, 선행 건물 없음, 반복 거부)은 기다리지 않고 바로 accepted=false 로 응답한다
            finishPending(false, why.substr(6));
            return;
        } else if (Broodwar->getFrameCount() - lastWaitFrame_ >= waitEvery_) {
            lastWaitFrame_ = Broodwar->getFrameCount();
            mj::Writer w;
            w.key("type").value("wait").key("id").value(pending_.id).key("frame").value(lastWaitFrame_).key("reason").value(why);
            reply(w.str());
        }
        lastWhy_ = why;
    }
}

// 진행 상황: 유닛 수, 완성된 수, 큐에 있는 수, 놓이지 않은 건설, 실행한 명령. 미네랄은 넣지 않는다. 일꾼이 있는 한 늘 쌓여서,
// 질럿이 영영 나오지 않는 판에서도 "변화"로 보인다
std::vector<int> BuildExecutor::progress() const {
    int units = 0, done = 0, queued = 0;
    for (auto u : myUnits()) {
        ++units;
        if (u->isCompleted()) ++done;
        queued += static_cast<int>(u->getTrainingQueue().size()) + (u->isUpgrading() ? 1 : 0);
    }
    return {units, done, queued, static_cast<int>(watches_.size()), static_cast<int>(commandLog_.size())};
}

// 변화 없이 기다려 주는 한계 = 가장 긴 생산·건설 시간 x 1.5. 기본 빌드(일꾼·파일런·게이트·질럿)에서는 게이트 900 → 1350.
// 넥서스나 업그레이드처럼 더 긴 것을 시킨 판은 그 시간을 기준으로 한다
int BuildExecutor::noChangeLimit() const {
    if (noChangeFrames_ > 0) return noChangeFrames_;
    int longest = std::max(UnitTypes::Protoss_Gateway.buildTime(), buildFrames(pending_.action));
    for (int a : commandLog_) longest = std::max(longest, buildFrames(a));
    return longest * 3 / 2;
}

// ------------------------------------------------------------------ 이벤트
void BuildExecutor::onUnitCreate(Unit unit) {
    if (unit->getPlayer() != Broodwar->self()) return;
    // 건설 확인은 checkBuildWatches()가 건물 수로 한다. 여기서는 디버그 출력만
    if (unit->getType().isBuilding()) Broodwar->printf("placed %s at frame %d", unit->getType().c_str(), Broodwar->getFrameCount());
}

void BuildExecutor::onUnitComplete(Unit unit) {
    if (unit->getPlayer() != Broodwar->self()) return;
    UnitType t = unit->getType();
    if (isMerge(t)) return;       // 아콘은 합쳐진 순간 이 이벤트가 오지만 소환이 320프레임 더 걸린다. checkMerges() 가 센다
    ++made_[t.getID()];
    if (t == UnitTypes::Protoss_Zealot) ++zealotsCompleted_;
    if (t == UnitTypes::Protoss_Dragoon) ++dragoonsCompleted_;
    if (!t.isBuilding()) checkGoal();
    if (t == UnitTypes::Protoss_Probe) {
        // 새 일꾼 배정: 2배수 미만 기지(가까운 곳 먼저) → 3배수 미만 → 가장 가까운 기지, 그 기지에서 가장 덜 붐비는 덩이.
        // 사용자 규칙(2026-11-08 밤): 목표는 3배수, 각 기지는 2배수를 남기고 넘는 일꾼은 멀티로.
        // 예전엔 본진 덩이 목록(patches_)에서만 골라 멀티가 있어도 새 일꾼이 본진으로 갔다
        std::vector<Unit> fresh{unit};
#ifdef OPENBW
        // 시작 일꾼도 첫 프레임에 이 이벤트를 받는데, 받는 순서가 메모리 주소 순서다. 다 모은 뒤 정해진 순서로 배정한다.
        // 받는 대로 배정하면 프로세스 60개 중 하나꼴로 다른 게임이 됐다(2026-12-22)
        if (startWorkersLeft_ > 0 && startRank.count(unit->getID())) {
            startWorkers_.push_back(unit);
            if (--startWorkersLeft_ > 0) return;
            fresh.swap(startWorkers_);
            startWorkers_.clear();
            std::sort(fresh.begin(), fresh.end(), unitBefore);
        }
#endif
        for (auto u : fresh) {
            Unit p = choosePatch(u);
            if (p) { workerPatch_[u->getID()] = p; u->gather(p); }
        }
    } else if (t == UnitTypes::Protoss_Cybernetics_Core) {
        ++cyberCores_;
    } else if (t == UnitTypes::Protoss_Nexus && unit != mainNexus_) {
        rebalanceWorkers(unit);
    } else if (t == UnitTypes::Protoss_Assimilator) {
        // 가스 일꾼 3기: 가장 가까운 미네랄 일꾼(건설 중·가스 중 제외). 이후 A1·A2 는 가스 일꾼을 건드리지 않는다
        std::vector<Unit> cands;
        for (auto u : myUnits())
            // 다른 가스 건물로 가기로 한 일꾼(toGas_)은 뺀다. 둘이 비슷한 때 완성되면 같은 일꾼을 다시 뽑아 한쪽이 끝까지 1기로 캤다 (2026-12-23)
            if (u->getType().isWorker() && u->isCompleted() && !isBuilder(u) && !u->isGatheringGas() && !u->isConstructing() && !toGas_.count(u->getID()))
                cands.push_back(u);
        if (rules_.gas) {
            // 완성된 순간의 위치로 고르면 몇 프레임 차이로 다른 일꾼이 뽑힌다. 배정으로 고른다: 둘 이상 붙은 덩이, 먼 덩이부터
            std::map<int, int> load;
            for (auto u : cands) if (Unit p = minedPatch(u)) ++load[p->getID()];
            // 그 가스 건물이 딸린 기지에서 캐는 일꾼을 먼저. 기지가 하나면 모두 같다
            Unit home = mainNexus_;
            for (auto u : myUnits()) if (u->getType().isResourceDepot() && u->isCompleted() && u->getDistance(unit) < home->getDistance(unit)) home = u;
            auto key = [&](Unit u) {
                Unit p = minedPatch(u);
                if (!p) return std::make_tuple(countCompleted(UnitTypes::Protoss_Nexus) > 1 && u->getDistance(home) > 400, -99, 0);
                return std::make_tuple(p->getDistance(home) >= 320, -load[p->getID()], -p->getDistance(home));
            };
            std::vector<Unit> chosen;
            while (chosen.size() < 3 && !cands.empty()) {
                auto it = std::min_element(cands.begin(), cands.end(), [&](Unit a, Unit b) { return key(a) != key(b) ? key(a) < key(b) : unitBefore(a, b); });
                if (Unit p = minedPatch(*it)) --load[p->getID()];
                chosen.push_back(*it);
                cands.erase(it);
            }
            for (auto u : chosen) toGas_[u->getID()] = unit;
            return;
        }
        std::sort(cands.begin(), cands.end(), [&](Unit a, Unit b) { return a->getDistance(unit) < b->getDistance(unit); });
        for (size_t i = 0; i < cands.size() && i < 3; ++i) cands[i]->gather(unit);
        Broodwar->printf("assimilator done: %d workers to gas", static_cast<int>(std::min<size_t>(3, cands.size())));
    }
}

bool BuildExecutor::goalIssued() const {
    auto issued = [&](int a) { return static_cast<int>(std::count(commandLog_.begin(), commandLog_.end(), a)); };
    for (auto& g : goal_) if (issued(g.first) < g.second) return false;
    return issued(3) >= target_ && issued(7) >= targetDragoons_;
}

void BuildExecutor::checkGoal() {
    if ((target_ + targetDragoons_ <= 0 && goal_.empty()) || endFrame_ >= 0) return;
    if (zealotsCompleted_ < target_ || dragoonsCompleted_ < targetDragoons_) return;
    for (auto& g : goal_) if (madeOf(typeOf(g.first)) < g.second) return;
    endFrame_ = Broodwar->getFrameCount();
    logObservation(9, endFrame_);
    if (trace_.is_open()) { traceFrame(); trace_.flush(); }
    Broodwar->printf("target %d+%d reached at frame %d", target_, targetDragoons_, endFrame_);
    if (pending_.active && pending_.type == "step") {
        if (pending_.awaitingEnd) finishPending(true, "");
        else finishPending(false, "target reached before command");
    }
    episodeActive_ = false;
}

void BuildExecutor::onUnitDiscover(Unit unit) {
    if (!unit || !Broodwar->enemy() || unit->getPlayer() != Broodwar->enemy()) return;
    if (unit->getType().isBuilding()) enemyBuildings_[unit->getID()] = SeenBuilding{unit->getType(), unit->getPosition()};
}

void BuildExecutor::onUnitDestroy(Unit unit) {
    enemyBuildings_.erase(unit->getID());
    if (unit == scout_) scout_ = nullptr;
    workerPatch_.erase(unit->getID());
    for (auto& w : watches_) if (w.builder == unit) w.builder = nullptr;
    if (unit->getPlayer() == Broodwar->self()) {
        if (unit->getType().isBuilding()) ++lostBuildings_; else ++lostUnits_;
        lastLossFrame_ = Broodwar->getFrameCount();
    }
}

void BuildExecutor::onSendText(std::string text) {
    if (text == "/status") {
        Broodwar->printf("frame %d target %d zealots %d pending %s", Broodwar->getFrameCount(), target_, zealotsCompleted_, pending_.active ? pending_.type.c_str() : "-");
        return;
    }
    // 사람이 채팅창에 친 글을 클라이언트에 그대로 전달한다 (라이브 모드의 목표 입력 통로: 예 "질럿 3")
    Broodwar->sendText("%s", text.c_str());
    if (server_.connected()) {
        mj::Writer w;
        w.key("type").value("text").key("frame").value(Broodwar->getFrameCount()).key("text").value(text);
        reply(w.str());
    }
}

// ------------------------------------------------------------------ 프로토콜
void BuildExecutor::handleMessages() {
    std::string line;
    // 한 프레임에 여러 줄을 처리한다(상태 조회가 명령 뒤에 밀리지 않게). 단 step은 하나만 받는다
    for (int n = 0; n < 16 && server_.pollLine(line); ++n) handleMessage(line);
}

void BuildExecutor::handleMessage(const std::string& line) {
    mj::Object m;
    if (!mj::parseObject(line, m)) { sendError(-1, "JSON 오류", false); return; }
    std::string type = m["type"].asString();
    int id = m.count("id") ? m["id"].asInt(-1) : -1;

    if ((type == "step" || type == "reset") && id >= 0 && id == lastId_) {
        reply(lastReply_);  // 같은 id 재전송: 명령을 두 번 내리지 않는다
        return;
    }
    if (type == "hello") {
        if (m["version"].asInt() != kProtocolVersion) { sendError(id, "version 1 필요", true); return; }
        mj::Writer w;
        w.key("type").value("hello").key("id").value(id).key("version").value(kProtocolVersion);
#ifdef OPENBW
        w.key("backend").value("openbw");
#else
        w.key("backend").value("bwapi-1.16.1");
#endif
        w.key("game").value("bw");
        w.key("actions").raw("{\"0\":\"worker\",\"1\":\"pylon\",\"2\":\"gateway\",\"3\":\"zealot\",\"5\":\"assimilator\","
                             "\"6\":\"core\",\"7\":\"dragoon\",\"10\":\"citadel\",\"11\":\"archives\",\"12\":\"high_templar\","
                             "\"13\":\"dark_templar\",\"4\":\"nexus\",\"14\":\"forge\",\"15\":\"up_weapons\","
                             "\"16\":\"up_armor\",\"17\":\"up_shields\",\"8\":\"wait\","
                             "\"18\":\"robotics\",\"19\":\"support_bay\",\"20\":\"observatory\",\"21\":\"stargate\",\"22\":\"fleet_beacon\","
                             "\"23\":\"tribunal\",\"24\":\"shuttle\",\"25\":\"reaver\",\"26\":\"observer\",\"27\":\"scout\",\"28\":\"corsair\","
                             "\"29\":\"carrier\",\"30\":\"arbiter\",\"31\":\"archon\",\"32\":\"dark_archon\"}");
        w.key("latency_frames").value(Broodwar->getLatencyFrames());
        w.key("end_includes_lag").value(false);
        w.key("live_v2").value(true);  // request / observe / cancel 지원
        reply(w.str());
    } else if (type == "reset") {
        target_ = m["target"].asInt(0);
        targetDragoons_ = m.count("dragoons") ? m["dragoons"].asInt(0) : 0;
        // units = "행동:수,행동:수": 질럿과 드라군이 아닌 유닛의 목표
        goal_.clear();
        std::istringstream units(m.count("units") ? m["units"].asString() : "");
        for (std::string part; std::getline(units, part, ',');) {
            int a = -1, n = 0;
            if (std::sscanf(part.c_str(), "%d:%d", &a, &n) != 2 || n <= 0 || typeOf(a) == UnitTypes::None || typeOf(a).isBuilding()) { goal_.clear(); sendError(id, "units 는 \"행동:수\" 의 목록이어야 한다", false); return; }
            goal_[a] = n;
        }
        if (target_ < 0 || targetDragoons_ < 0 || (target_ + targetDragoons_ <= 0 && goal_.empty())) { sendError(id, "target 필요", false); return; }
        seed_ = m.count("seed") ? m["seed"].asInt(-1) : -1;
        // 라이브 모드(사람과 함께): 게임을 재시작하지도 멈추지도 않는다. target 은 게임 시작부터 센 절대 질럿 수.
        // 보통 속도·화면 켬. 사람의 채팅은 text 메시지로 전달된다.
        if (m.count("live") && m["live"].kind == mj::Value::Bool && m["live"].b) {
            if (pending_.active && pending_.type == "step") { sendError(id, "busy: 이전 명령 대기 중", false); return; }
            live_ = true;
            endFrame_ = -1;
            pending_ = Pending();
            Broodwar->setGUI(true);
            Broodwar->setLocalSpeed(-1);
            curSpeed_ = -1;
            lastId_ = id;
            lastReply_ = obsJson(id, true, false, -1, "");
            reply(lastReply_);
            episodeActive_ = true;
            return;
        }
        live_ = false;
        pending_ = Pending();
        pending_.active = true;
        pending_.id = id;
        pending_.type = "reset";
        episodeActive_ = false;
#ifdef OPENBW
        const bool needRestart = true;  // 시드는 게임을 만들 때만 먹으므로 첫 판도 새로 만든다. 모든 판이 같은 길을 지난다
#else
        const bool needRestart = Broodwar->getFrameCount() > 0 || !commandLog_.empty() || endFrame_ >= 0;
#endif
        if (needRestart) {
            // 게임 재시작. BWAPI가 이 객체를 지우고 새로 만들므로 응답에 필요한 값은 공유 상태에 둔다
            sh_.resetPending = true;
            sh_.resetId = id;
            sh_.resetTarget = target_;
            sh_.resetDragoons = targetDragoons_;
            sh_.resetGoal = goal_;
            sh_.resetSeed = seed_;
            sh_.startRolls = 0;
            wantRestart_ = true;  // 다음 onStart에서 응답
        } else {
            lastId_ = id;
            lastReply_ = obsJson(id, true, false, -1, "");
            reply(lastReply_);
            pending_ = Pending();
            episodeActive_ = true;
        }
    } else if (type == "step") {
        if (pending_.active) { sendError(id, "busy: 이전 명령 대기 중", false); return; }
        int action = m["action"].asInt(-1);
        if (endsOnFailure() && action != 8) {
            // 끝난 판에는 명령을 받지 않는다. 예전엔 거부된 뒤에도 다음 명령이 실행돼 끝난 판이 이어졌다
            if (ended_) { reply(obsJson(id, false, true, endFrame_, "episode already finished")); return; }
            if (action == 9 || !knownAction(action)) {
                ended_ = true;
                reply(obsJson(id, false, true, endFrame_, action == 9 ? "ended by agent" : "unknown action " + std::to_string(action)));
                return;
            }
        }
        if (action == 9) { reply(obsJson(id, false, true, endFrame_, "ended by agent")); return; }
        if (action != 8 && !knownAction(action)) { sendError(id, "모르는 action", false); return; }
        if (action == 8) {
            // 대기: frames 프레임 뒤의 관측을 돌려준다(측정·대기용). 명령열 기록에는 넣지 않는다
            int frames = m.count("frames") ? m["frames"].asInt(0) : waitEvery_;
            if (frames <= 0) { sendError(id, "frames 필요", false); return; }
            pending_ = Pending();
            pending_.active = true;
            pending_.id = id;
            pending_.type = "step";
            pending_.action = 8;
            pending_.sinceFrame = Broodwar->getFrameCount();
            pending_.untilFrame = pending_.sinceFrame + frames;
            lastWaitFrame_ = pending_.sinceFrame;
            return;
        }
        pending_ = Pending();
        pending_.active = true;
        pending_.id = id;
        pending_.type = "step";
        pending_.action = action;
        pending_.sinceFrame = Broodwar->getFrameCount();
        room_.clear();
        lastWaitFrame_ = pending_.sinceFrame;
    } else if (type == "stop") {
        pending_ = Pending();
        episodeActive_ = false;
        mj::Writer w;
        w.key("type").value("status").key("id").value(id).key("stopped").value(true);
        reply(w.str());
    } else if (type == "request") {
        // 라이브 v2: 비동기 요청. 즉시 ack 하고 실행은 실행기가 책임진다(순서대로, 조건이 되는 첫 프레임에)
        int action = m["action"].asInt(-1);
        mj::Writer w;
        w.key("type").value("ack").key("id").value(id);
        if (!live_) { w.key("accepted").value(false).key("reason").value("live mode only"); reply(w.str()); return; }
        if (!knownAction(action)) { w.key("accepted").value(false).key("reason").value("unknown action"); reply(w.str()); return; }
        Request r;
        // 실행기가 고유 id 를 매긴다 (클라이언트 메시지 id 는 재접속 때 겹칠 수 있다)
        r.id = ++sh_.nextRequestId; r.action = action; r.state = "queued"; r.frameIn = Broodwar->getFrameCount();
        requests_.push_back(r);
        w.key("accepted").value(true).key("request_id").value(r.id);
        reply(w.str());
    } else if (type == "observe") {
        reply(snapshotJson(id));
    } else if (type == "cancel") {
        // 아직 실행하지 않은(queued) 요청을 지운다. request_id 가 있으면 그것만, 없으면 전부. 이미 나간 건설은 실행기가 끝까지 책임진다
        int rid = m.count("request_id") ? m["request_id"].asInt(-1) : -1;
        int n = 0;
        for (auto& r : requests_)
            if (r.state == "queued" && (rid < 0 || r.id == rid)) { r.state = "failed"; r.reason = "cancelled"; r.doneFrame = Broodwar->getFrameCount(); ++n; }
        mj::Writer w;
        w.key("type").value("status").key("id").value(id).key("cancelled").value(n);
        reply(w.str());
    } else if (type == "army") {
        // 전체 병력 명령. op=attack: 일꾼·건물 제외 완성 병력 전부(하이템플러는 이동)를 attackTarget() 으로: 본 적 있는 적 건물(안개 속 포함) 중
        // 본진에서 가장 가까운 것 → 적 본진 추정(우리 것이 아닌 시작 위치, 탐사 안 한 곳 먼저) → 맵 중앙. 한 번짜리 명령(뒤에 나온 유닛은 집결지로)
        std::string op = m["op"].asString();
        int sent = 0;
        std::string kind = "-";
        Position target = Positions::Invalid;
        if (op == "attack") {
            target = attackTarget(&kind);
            for (auto u : myUnits()) {
                if (!u->isCompleted() || u->getType().isWorker() || u->getType().isBuilding()) continue;
                // 아콘으로 합치러 가는 템플러는 둔다. 공격 명령을 주면 합치기가 취소된다
                if (merging_.count(u->getID()) && !isMerge(u->getType())) continue;
                if (u->canAttackMove()) { u->attack(target); ++sent; }
                // 하이템플러는 무기가 없어 공격 이동이 안 된다(BWAPI canAttackMove). 같은 곳으로 이동시켜 병력과 같이 간다 (사용자 2026-11-08 밤).
                // 사이오닉 스톰은 자동으로 쓰지 않는다 (사람이 쓴다)
                else if (u->getType() == UnitTypes::Protoss_High_Templar && u->canMove()) { u->move(target); ++sent; }
            }
        }
        mj::Writer w;
        w.key("type").value("status").key("id").value(id).key("op").value(op).key("units").value(sent).key("target").value(kind)
         .key("x").value(target.isValid() ? target.x : -1).key("y").value(target.isValid() ? target.y : -1);
        reply(w.str());
    } else if (type == "debug") {
        // 시험용(라이브): 사람의 행동을 흉내 낸다. spend = 요청 밖에서 명령(사람이 돈 씀), cancel_building = 건설 중인 건물 취소(손실),
        // attack_own = 자기 병력으로 자기 건물 공격(손실 유도)
        std::string op = m["op"].asString();
        std::string ut = m["unit_type"].asString();
        std::string result = "noop";
        if (op == "spend") {
            // 사람은 예비 자원을 지키지 않는다: 예비를 잠시 0 으로 두고 실행해야 '예비 해제' 시험이 성립한다
            // (2026-11-08: 시험 지출이 예비를 지켜 남는 돈만 써서 해제가 확인되지 않았다)
            std::string why;
            int keepM = reserveMinerals_, keepG = reserveGas_;
            reserveMinerals_ = reserveGas_ = 0;
            bool ok = tryExecute(m["action"].asInt(-1), why);
            reserveMinerals_ = keepM;
            reserveGas_ = keepG;
            result = ok ? "spent" : ("refused: " + why);
        } else if (op == "cancel_building") {
            for (auto u : myUnits())
                if (u->getType().isBuilding() && !u->isCompleted() && (ut.empty() || std::string(u->getType().c_str()) == ut)) { u->cancelConstruction(); result = std::string("cancelled ") + u->getType().c_str(); break; }
        } else if (op == "attack_own") {
            Unit target = nullptr;
            for (auto u : myUnits())
                if (u->getType().isBuilding() && u->isCompleted() && std::string(u->getType().c_str()) == ut && u != mainNexus_) { target = u; break; }
            int n = m["attackers"].asInt(4), sent = 0;
            if (target)
                for (auto u : myUnits())
                    if (sent < n && !u->getType().isBuilding() && !u->getType().isWorker() && u->isCompleted()) { u->attack(target); ++sent; }
            result = target ? ("attacking with " + std::to_string(sent)) : "no target";
        }
        mj::Writer w;
        w.key("type").value("status").key("id").value(id).key("debug").value(result);
        reply(w.str());
    } else if (type == "rally") {
        // 집결지. op=here: 지금 화면 중앙(사람이 보고 있는 곳, 땅으로 갈 수 있는 가장 가까운 타일), auto: 자동 규칙, off: 관리 끔(게이트 집결지 해제)
        std::string op = m["op"].asString();
        if (op == "here") {
            Position sc = Broodwar->getScreenPosition() + Position(320, 180);  // 화면 640x480 중 아래 콘솔을 뺀 지도 영역의 중앙
            Position snapped = snapReachable(sc, 8);
            if (snapped.isValid()) { rallyMode_ = 1; rallyManual_ = snapped; }
        } else if (op == "auto") {
            rallyMode_ = 0;
        } else if (op == "off") {
            rallyMode_ = 2;
            rallyNow_ = Positions::Invalid;
            for (auto u : myUnits())
                if (u->getType() == UnitTypes::Protoss_Gateway && u->isCompleted()) u->setRallyPoint(u);
        }
        lastRallyFrame_ = -1000;  // 다음 프레임에 바로 반영
        mj::Writer w;
        w.key("type").value("status").key("id").value(id).key("op").value(op).key("mode").value(rallyMode_)
         .key("x").value(rallyMode_ == 1 ? rallyManual_.x : -1).key("y").value(rallyMode_ == 1 ? rallyManual_.y : -1);
        reply(w.str());
    } else if (type == "rebalance") {
        // 가장 최근 완성된 멀티 넥서스로 본진 초과 일꾼을 옮긴다 (사람이 직접 지은 멀티도 됨)
        Unit depot = nullptr;
        for (auto u : myUnits())
            if (u->getType() == UnitTypes::Protoss_Nexus && u->isCompleted() && u != mainNexus_ && (!depot || u->getID() > depot->getID())) depot = u;
        if (depot) rebalanceWorkers(depot);
        mj::Writer w;
        w.key("type").value("status").key("id").value(id).key("rebalanced").value(depot != nullptr);
        reply(w.str());
    } else if (type == "progress") {
        // 우측 하단 진행 막대. frac 0~1 (1000분율 정수로 받는다), text 한 줄
        progressText_ = m["text"].asString();
        progressPermille_ = std::max(-1, std::min(1000, m["permille"].asInt(-1)));
        mj::Writer w;
        w.key("type").value("status").key("id").value(id).key("progress").value(true);
        reply(w.str());
    } else if (type == "hud") {
        // 화면 왼쪽 위에 띄울 상태 글(클라이언트가 갱신). 줄바꿈은 '|'
        hudText_ = m["text"].asString();
        mj::Writer w;
        w.key("type").value("status").key("id").value(id).key("hud").value(true);
        reply(w.str());
    } else if (type == "reserve") {
        // 예비 자원: 이 양은 쓰지 않는다 (사람이 쓸 몫). 명령 시점 판정에서 뺀다
        reserveMinerals_ = std::max(0, m["minerals"].asInt(0));
        reserveGas_ = std::max(0, m["gas"].asInt(0));
        mj::Writer w;
        w.key("type").value("status").key("id").value(id).key("reserve_minerals").value(reserveMinerals_).key("reserve_gas").value(reserveGas_);
        reply(w.str());
    } else if (type == "status") {
        mj::Writer w;
        w.key("type").value("status").key("id").value(id).key("frame").value(Broodwar->getFrameCount())
         .key("target").value(target_).key("zealots").value(zealotsCompleted_)
         .key("pending").value(pending_.active ? pending_.type : std::string("-"))
         .key("fps").value(Broodwar->getFPS()).key("latency_frames").value(Broodwar->getLatencyFrames());
        reply(w.str());
    } else if (type == "bye") {
        pending_ = Pending();
        episodeActive_ = false;
    } else {
        sendError(id, "모르는 type " + type, false);
    }
}

void BuildExecutor::reply(const std::string& json) { server_.sendLine(json); }

void BuildExecutor::sendError(int id, const std::string& msg, bool fatal) {
    mj::Writer w;
    w.key("type").value("error").key("id").value(id).key("message").value(msg).key("fatal").value(fatal);
    reply(w.str());
}

void BuildExecutor::finishPending(bool accepted, const std::string& error) {
    bool done = endFrame_ >= 0 || !accepted;
    std::string out = obsJson(pending_.id, accepted, done, endFrame_, error);
    lastId_ = pending_.id;
    lastReply_ = out;
    pending_ = Pending();
    if (done && endsOnFailure()) ended_ = true;
    if (done) episodeActive_ = false;  // 다음 reset까지 프레임 블로킹 해제 (게임은 그냥 흘러간다)
    reply(out);
}

std::vector<int> BuildExecutor::stateVector() const {
    Player me = Broodwar->self();
    // [minerals, gas, supply_used, supply_cap, workers, nexus, tech, gateways, zealots, iteration]
    return {me->minerals(), me->gas(), me->supplyUsed() / 2, me->supplyTotal() / 2,
            countCompleted(UnitTypes::Protoss_Probe), countAll(UnitTypes::Protoss_Nexus), cyberCores_,
            countAll(UnitTypes::Protoss_Gateway), zealotsCompleted_, Broodwar->getFrameCount()};
}

// ---- 라이브 v2
BuildExecutor::Request* BuildExecutor::findRequest(int id) {
    if (id < 0) return nullptr;
    for (auto& r : requests_) if (r.id == id) return &r;
    return nullptr;
}

// 큐의 첫 요청을 조건이 되는 첫 프레임에 실행한다(순서 보존). 건물은 놓일 때까지 issued, 유닛은 큐 진입이 done.
void BuildExecutor::processRequests() {
    Request* r = nullptr;
    for (auto& x : requests_) if (x.state == "queued") { r = &x; break; }
    if (!r) { pending_.retries = 0; return; }
    int frame = Broodwar->getFrameCount();
    size_t before = watches_.size();
    std::string why;
    if (tryExecute(r->action, why)) {
        commandLog_.push_back(r->action);
        logObservation(r->action, frame);
        if (typeOf(r->action).isBuilding()) {
            r->state = "issued";
            r->issuedFrame = frame;
            r->reason = "";
            if (watches_.size() > before) watches_.back().requestId = r->id;
        } else {
            r->state = "done";
            r->issuedFrame = r->doneFrame = frame;
            r->reason = "";
        }
        pending_.retries = 0;
    } else if (why.rfind("fatal:", 0) == 0) {
        r->state = "failed";
        r->reason = why.substr(6);
        r->doneFrame = frame;
        pending_.retries = 0;
    } else {
        r->reason = why;  // 대기 사유 (minerals, supply, X not complete ...)
        lastWhy_ = why;
        // 맨 앞이 돈이 아닌 것을 기다리면(건물 완성, 포지 사용 중, 정찰 대기 ...) 뒤의 일꾼·파일런 요청 하나를
        // 맨 앞 요청 비용을 남긴 채 먼저 실행한다. 목표 순서는 제어 루프가 지키므로(목표 하나씩 보냄) 이 범위면 안전하다
        bool resourceWait = why == "minerals" || why == "gas" || why == "supply" || why.rfind("nexus queue", 0) == 0;
        if (!resourceWait) {
            UnitType ht = typeOf(r->action);
            UpgradeType hu = upgradeOf(r->action);
            int holdM = ht != UnitTypes::None ? ht.mineralPrice() : (hu != UpgradeTypes::None ? hu.mineralPrice(Broodwar->self()->getUpgradeLevel(hu) + 1) : 0);
            for (auto& x : requests_) {
                if (&x == r || x.state != "queued" || (x.action != 0 && x.action != 1)) continue;
                reserveMinerals_ += holdM;
                size_t before2 = watches_.size();
                std::string why2;
                bool ok = tryExecute(x.action, why2);
                reserveMinerals_ -= holdM;
                if (ok) {
                    commandLog_.push_back(x.action);
                    if (typeOf(x.action).isBuilding()) { x.state = "issued"; x.issuedFrame = frame; if (watches_.size() > before2) watches_.back().requestId = x.id; }
                    else { x.state = "done"; x.issuedFrame = x.doneFrame = frame; }
                    x.reason = "";
                } else {
                    x.reason = why2;
                }
                break;  // 한 프레임에 하나만
            }
        }
    }
    // 오래된 완료·실패 요청은 정리 (최근 64개만 보관)
    if (requests_.size() > 64) {
        size_t keep = 0;
        for (auto& x : requests_) if (x.state == "queued" || x.state == "issued") ++keep;
        while (requests_.size() > 64 && requests_.size() > keep) {
            bool erased = false;
            for (size_t i = 0; i < requests_.size(); ++i)
                if (requests_[i].state == "done" || requests_[i].state == "failed") { requests_.erase(requests_.begin() + static_cast<long>(i)); erased = true; break; }
            if (!erased) break;
        }
    }
}

std::string BuildExecutor::requestsJson() const {
    std::string out = "[";
    bool first = true;
    for (auto& r : requests_) {
        mj::Writer j;
        j.key("id").value(r.id).key("action").value(r.action).key("state").value(r.state).key("reason").value(r.reason)
         .key("frame_in").value(r.frameIn).key("issued_frame").value(r.issuedFrame).key("done_frame").value(r.doneFrame);
        out += std::string(first ? "" : ",") + j.str();
        first = false;
    }
    return out + "]";
}

// 건물 상태: {"pylon":{"ready":n,"building":[남은],"pending":[경과]}, ...} — techJson 과 같은 꼴, 전 종류
std::string BuildExecutor::buildingsJson() const {
    int frame = Broodwar->getFrameCount();
    std::string out = "{";
    bool first = true;
    for (auto& e : kBuildings) {
        std::vector<int> building, pending;
        int ready = 0;
        for (auto u : myUnits())
            if (u->getType() == e.t) { if (u->isCompleted()) ++ready; else building.push_back(buildLeft(u)); }
        for (auto& w : watches_) if (w.type == e.t) pending.push_back(frame - w.issuedFrame);
        mj::Writer w;
        w.key("ready").value(ready).key("building").intArray(building).key("pending").intArray(pending);
        if (e.t == UnitTypes::Protoss_Assimilator) {
            // 완성 어시밀레이터마다 남은 가스. 0 이면 바닥나 한 번에 2씩(보통 8) 나온다 (2026-11-08 밤: 본진 가스가 바닥나 채취율 0.21 → 0.05)
            std::vector<int> left;
            for (auto u : myUnits()) if (u->getType() == e.t && u->isCompleted()) left.push_back(u->getResources());
            w.key("left").intArray(left);
        }
        out += std::string(first ? "" : ",") + "\"" + e.key + "\":" + w.str();
        first = false;
    }
    return out + "}";
}

// 기지마다: 자리, 완성까지 남은 시간, 보이는 덩이마다 남은 미네랄(left)과 붙은 일꾼 수(on), 넥서스 줄. 덩이는 넥서스에서 가까운 순
std::string BuildExecutor::basesJson() const {
    std::string out = "[";
    for (auto& bl : baseLoads(false)) {
        Unit d = bl.depot;
        std::vector<Unit> at = bl.patchUnits;
        // 넥서스가 막 완성되면 둘레의 덩이가 아직 시야에 없다. 8개를 2개로 알리면 받는 쪽이 고갈된 기지로 본다 (2026-12-23)
        for (auto m : ordered(Broodwar->getStaticMinerals())) {
            Position p = m->getInitialPosition(), c = d->getPosition();
            int dx = std::max(0, std::abs(p.x - c.x) - 96), dy = std::max(0, std::abs(p.y - c.y) - 64);
            if (!m->isVisible() && !m->exists() && m->getInitialResources() > 0 && dx * dx + dy * dy < 320 * 320
                && !Broodwar->isVisible(m->getInitialTilePosition()) && std::find(at.begin(), at.end(), m) == at.end()) at.push_back(m);
        }
        auto gap = [&](Unit m) {
            Position p = m->getInitialPosition(), c = d->getPosition();
            double dx = std::max(0, std::abs(p.x - c.x) - 96), dy = std::max(0, std::abs(p.y - c.y) - 64);
            return std::sqrt(dx * dx + dy * dy);
        };
        if (at.size() == bl.patchUnits.size()) std::stable_sort(at.begin(), at.end(), [&](Unit a, Unit b) { return a->getDistance(d) < b->getDistance(d); });
        else std::stable_sort(at.begin(), at.end(), [&](Unit a, Unit b) { return gap(a) < gap(b); });
        std::vector<int> left, on;
        for (auto m : at) {
            left.push_back(m->exists() ? m->getResources() : m->getInitialResources());
            on.push_back(static_cast<int>(std::count_if(bl.workers.begin(), bl.workers.end(), [&](Unit u) { return minedPatch(u) == m; })));
        }
        int geysers = 0;
        for (auto g : Broodwar->getStaticGeysers()) geysers += g->getInitialPosition().getDistance(d->getPosition()) < 400;
        mj::Writer b;
        // 일꾼 수에는 가스·건설 일꾼과 지난 배정을 세지 않는다
        b.key("id").value(d->getID()).key("done").value(d->isCompleted()).key("remaining").value(buildLeft(d))
         .key("x").value(d->getTilePosition().x).key("y").value(d->getTilePosition().y).key("patches").value(static_cast<int>(at.size())).key("workers").value(static_cast<int>(bl.workers.size()))
         .key("left").intArray(left).key("on").intArray(on).key("geysers").value(geysers)
         .key("queue").value(static_cast<int>(d->getTrainingQueue().size())).key("queue_remaining").value(d->getTrainingQueue().empty() ? 0 : d->getRemainingTrainTime());
        out += std::string(out.size() > 1 ? "," : "") + b.str();
    }
    return out + "]";
}

// 유닛 수: {"zealot":{"done":완성돼 살아 있는 수,"in_production":만드는 중과 대기,"last":생산 건물에서 그 마지막이 나올 때까지의 프레임,"dead":죽은 수,"merged":아콘으로 합쳐진 수}, ...}
std::string BuildExecutor::unitsJson() const {
    Player me = Broodwar->self();
    std::map<int, int> done, prod, last;
    for (auto u : myUnits()) {
        if (isMerge(u->getType())) ++(summoned_.count(u->getID()) ? done : prod)[u->getType().getID()];
        else if (u->isCompleted()) ++done[u->getType().getID()];
        if (!u->getType().isBuilding() || u->getTrainingQueue().empty()) continue;
        int left = u->getRemainingTrainTime();
        bool running = left > 0 || u->getBuildUnit();       // lineLeft 와 같은 셈
        for (auto qt : u->getTrainingQueue()) {
            if (!running) left += qt.buildTime();
            running = false;
            ++prod[qt.getID()];
            last[qt.getID()] = std::max(last[qt.getID()], left);
        }
    }
    std::string out = "{";
    for (auto& e : kUnits) {
        const int id = e.t.getID();
        // 이 템플러로 만든 아콘의 수. 사람이 직접 합친 것도 센다
        int formed = 0;
        for (auto t : {UnitTypes::Protoss_Archon, UnitTypes::Protoss_Dark_Archon})
            if (partOf(t) == e.t) formed = madeOf(t) + prod[t.getID()];
        // 합쳐진 템플러가 죽은 것으로 세어질 수 있어, 합친 적이 있으면 완성된 수에서 살아 있는 수와 합쳐진 수를 뺀다
        const int dead = formed ? std::max(0, madeOf(e.t) - done[id] - 2 * formed) : me->deadUnitCount(e.t);
        // 합치러 가는 둘은 아직 템플러로 보인다. 아콘 쪽에 세고 템플러에서는 뺀다
        int walking = 0;
        for (auto u : myUnits()) if (merging_.count(u->getID()) && u->getType() == e.t) ++walking;
        if (isMerge(e.t)) for (auto u : myUnits()) if (merging_.count(u->getID()) && u->getType() == partOf(e.t)) ++walking;
        const int merged = 2 * formed + (isMerge(e.t) ? 0 : walking);
        mj::Writer w;
        w.key("done").value(done[id] - (isMerge(e.t) ? 0 : walking)).key("in_production").value(prod[id] + (isMerge(e.t) ? walking / 2 : 0));
        if (last.count(id)) w.key("last").value(last[id]);
        w.key("dead").value(dead);
        if (merged) w.key("merged").value(merged);
        out += std::string(out.size() > 1 ? "," : "") + "\"" + e.key + "\":" + w.str();
    }
    return out + "}";
}

// 전력이 필요한 건물의 크기를 지은 순서대로: B = 4x3칸, S = 3x2칸. 파일런 둘레에 더 들어가는지가 순서에 달려 있다 (rl/formula.py 의 fits)
std::string BuildExecutor::laidOrder() const {
    std::vector<std::pair<int, char>> v;
    auto size = [](UnitType t) { return t.tileWidth() == 4 ? 'B' : 'S'; };
    for (auto u : myUnits()) if (u->getType().requiresPsi()) v.push_back({u->getID(), size(u->getType())});
    std::sort(v.begin(), v.end());      // 유닛 번호는 생긴 순서다
    std::string out;
    for (auto& x : v) out += x.second;
    for (auto& w : watches_) if (w.type.requiresPsi()) out += size(w.type);
    return out;
}

int BuildExecutor::madeOf(UnitType t) const {
    auto it = made_.find(t.getID());
    return it == made_.end() ? 0 : it->second;
}

// 완성된 생산 건물마다 새 유닛을 시작할 수 있을 때까지의 프레임: {"gateway":[0,310],"robotics":[],"stargate":[]}
std::string BuildExecutor::linesJson() const {
    std::string out = "{";
    for (auto& e : kBuildings) {
        if (e.t != UnitTypes::Protoss_Gateway && e.t != UnitTypes::Protoss_Robotics_Facility && e.t != UnitTypes::Protoss_Stargate) continue;
        std::vector<int> left;
        for (auto u : myUnits()) if (u->getType() == e.t && u->isCompleted() && u->isPowered()) left.push_back(lineLeft(u));
        mj::Writer w;
        w.key(e.key).intArray(left);
        std::string one = w.str();
        out += std::string(out.size() > 1 ? "," : "") + one.substr(1, one.size() - 2);
    }
    return out + "}";
}

// 업그레이드 상태: {"weapons":{"level":n,"max":3,"upgrading":bool,"remaining":f}, "armor":..., "shields":...}
std::string BuildExecutor::upgradesJson() const {
    struct E { const char* key; UpgradeType u; } list[] = {
        {"weapons", UpgradeTypes::Protoss_Ground_Weapons}, {"armor", UpgradeTypes::Protoss_Ground_Armor}, {"shields", UpgradeTypes::Protoss_Plasma_Shields}};
    Player me = Broodwar->self();
    std::string out = "{";
    bool first = true;
    for (auto& e : list) {
        int remaining = 0;
        for (auto u : myUnits()) if (u->isUpgrading() && u->getUpgrade() == e.u) remaining = u->getRemainingUpgradeTime();
        mj::Writer w;
        w.key("level").value(me->getUpgradeLevel(e.u)).key("max").value(me->getMaxUpgradeLevel(e.u))
         .key("upgrading").value(me->isUpgrading(e.u)).key("remaining").value(remaining);
        out += std::string(first ? "" : ",") + "\"" + e.key + "\":" + w.str();
        first = false;
    }
    return out + "}";
}

// 완전한 스냅샷. 계획은 이것만 보고 세운다. 내부 누적값 없이 매번 게임에서 계산한다.
std::string BuildExecutor::snapshotJson(int id) {
    Player me = Broodwar->self();
    int frame = Broodwar->getFrameCount();
    int reservedM = 0, reservedG = 0;
    for (auto& w : watches_) { reservedM += w.type.mineralPrice(); reservedG += w.type.gasPrice(); }
    // 일꾼 분류
    int wTotal = 0, wMin = 0, wGas = 0, wBuild = 0, wIdle = 0;
    for (auto u : myUnits()) {
        if (!u->getType().isWorker() || !u->isCompleted()) continue;
        ++wTotal;
        if (isBuilder(u) || u->isConstructing()) ++wBuild;
        else if (u->isGatheringGas() || u->isCarryingGas()) ++wGas;
        else if (u->isGatheringMinerals() || u->isCarryingMinerals()) ++wMin;
        else if (u->isIdle()) ++wIdle;
    }
    std::string bases = basesJson();
    // 게이트 큐, 병력 수(완성 + 생산 중)
    std::vector<int> gateQueue, gateRemaining;
    for (auto u : myUnits()) {
        if (u->getType() == UnitTypes::Protoss_Gateway && u->isCompleted() && u->isPowered()) {
            int q = static_cast<int>(u->getTrainingQueue().size());
            gateQueue.push_back(q);
            gateRemaining.push_back(q > 0 ? u->getRemainingTrainTime() : 0);
        }
    }
    // 위협: 자기 건물 반경 800px 안의 적 유닛(보이는 것)
    int enemiesNear = 0;
    if (Broodwar->enemy()) {
        for (auto e : Broodwar->enemy()->getUnits()) {
            if (!e->exists() || e->getType().isBuilding()) continue;
            for (auto b : myUnits())
                if (b->getType().isBuilding() && e->getDistance(b) < 800) { ++enemiesNear; break; }
        }
    }
    mj::Writer w;
    w.key("type").value("snapshot").key("id").value(id).key("frame").value(frame).key("live").value(live_).key("game_id").value(gameId_).key("map").value(Broodwar->mapFileName())
     .key("rally").raw(std::string("{\"mode\":\"") + (rallyMode_ == 0 ? "auto" : rallyMode_ == 1 ? "manual" : "off") + "\",\"x\":"
                       + std::to_string(rallyNow_.isValid() ? rallyNow_.x : -1) + ",\"y\":" + std::to_string(rallyNow_.isValid() ? rallyNow_.y : -1) + "}")
     .key("state").intArray(stateVector())
     .key("minerals").value(me->minerals()).key("gas").value(me->gas())
     .key("reserved_minerals").value(reservedM + reserveMinerals_).key("reserved_gas").value(reservedG + reserveGas_)
     .key("reserve_minerals").value(reserveMinerals_).key("reserve_gas").value(reserveGas_)
     .key("supply_used").value(me->supplyUsed() / 2).key("supply_in_use").value(supplyInUse() / 2).key("supply_total").value(me->supplyTotal() / 2)
     .key("workers").raw("{\"total\":" + std::to_string(wTotal) + ",\"minerals\":" + std::to_string(wMin) + ",\"gas\":" + std::to_string(wGas)
                         + ",\"building\":" + std::to_string(wBuild) + ",\"idle\":" + std::to_string(wIdle) + "}")
     .key("bases").raw(bases)
     .key("buildings").raw(buildingsJson())
     .key("gate_queue").intArray(gateQueue).key("gate_remaining").intArray(gateRemaining)
     .key("lines").raw(linesJson()).key("laid").value(laidOrder())
     .key("units").raw(unitsJson())
     .key("upgrades").raw(upgradesJson())
     .key("requests").raw(requestsJson())
     .key("watches").raw(watchesJson())
     .key("abandoned").raw(abandonedJson())
     .key("threat").raw("{\"enemies_near\":" + std::to_string(enemiesNear) + ",\"lost_units\":" + std::to_string(lostUnits_)
                        + ",\"lost_buildings\":" + std::to_string(lostBuildings_) + ",\"last_loss_frame\":" + std::to_string(lastLossFrame_) + "}");
    return w.str();
}

// 일꾼 분배 규칙(사용자 결정): 어시밀레이터마다 가스 3기 유지. 미네랄은 기지마다 덩이 2배수를 먼저 채우고 3배수까지.
// 3배수를 넘는 기지 → 2배수 미만 기지로, 모두 2배수 이상이면 3배수 미만 기지로. 한 번에 4기까지만 옮긴다.
// p 근처(반경 radius 타일)에서 본진에서 땅으로 갈 수 있는(BFS 거리 있음) 가장 가까운 타일 중심. 없으면 Invalid
Position BuildExecutor::snapReachable(Position p, int radius) const {
    const std::vector<int>& gd = groundDistance();
    const int W = Broodwar->mapWidth(), H = Broodwar->mapHeight();
    if (gd.empty() || !p.isValid()) return Positions::Invalid;
    TilePosition c0(p);
    int best = -1, bestD = 1 << 30;
    for (int dy = -radius; dy <= radius; ++dy)
        for (int dx = -radius; dx <= radius; ++dx) {
            int x = c0.x + dx, y = c0.y + dy;
            if (x < 0 || y < 0 || x >= W || y >= H || gd[static_cast<size_t>(y * W + x)] < 0) continue;
            int d = dx * dx + dy * dy;
            if (d < bestD) { bestD = d; best = y * W + x; }
        }
    if (best < 0) return Positions::Invalid;
    return Position(TilePosition(best % W, best / W)) + Position(16, 16);
}

// 자동 집결지 규칙 (2026-11-08):
//  - 멀티(본진 밖 넥서스, 짓는 중 포함)가 있으면: 본진에서 땅으로 가장 가까운 멀티 넥서스에서 적 본진 쪽으로 4타일
//  - 없으면: 본진 → 앞마당 자리 땅 길의 한가운데 (보통 본진 언덕길 근처)
// 지형 분석 라이브러리 없이 BFS 땅 거리만 쓴다. 맞지 않으면 rally 명령으로 화면 중앙을 지정한다
Position BuildExecutor::rallyAuto() const {
    const std::vector<int>& gd = groundDistance();
    const int W = Broodwar->mapWidth(), H = Broodwar->mapHeight();
    if (gd.empty() || !mainNexus_) return Positions::Invalid;
    // 넥서스(4x3) 둘레에서 BFS 거리가 가장 작은 타일 (넥서스 타일 자체도 정적 지형으로는 걸을 수 있다)
    auto nearest = [&](TilePosition tp, int* outIdx) {
        int best = 1 << 30, idx = -1;
        for (int dy = -2; dy <= 4; ++dy)
            for (int dx = -2; dx <= 5; ++dx) {
                int x = tp.x + dx, y = tp.y + dy;
                if (x < 0 || y < 0 || x >= W || y >= H) continue;
                int v = gd[static_cast<size_t>(y * W + x)];
                if (v >= 0 && v < best) { best = v; idx = y * W + x; }
            }
        if (outIdx) *outIdx = idx;
        return best;
    };
    Unit natural = nullptr;
    int natD = 1 << 30;
    for (auto u : myUnits()) {
        if (!u->getType().isResourceDepot() || u == mainNexus_) continue;
        int d = nearest(u->getTilePosition(), nullptr);
        if (d < natD) { natD = d; natural = u; }
    }
    if (natural) {
        Position from = natural->getPosition(), to = Position(enemyStart_) + Position(64, 48);
        double len = std::max(1.0, from.getDistance(to));
        Position p(from.x + static_cast<int>((to.x - from.x) * 128.0 / len), from.y + static_cast<int>((to.y - from.y) * 128.0 / len));
        return snapReachable(p, 4);
    }
    TilePosition site = findExpansion();
    if (!site.isValid()) return Positions::Invalid;
    // 앞마당 자리에서 거리가 1씩 줄어드는 이웃을 따라 본진 쪽으로 절반만 내려간다 (최단 땅 길의 한가운데)
    int cur = -1;
    int curD = nearest(site, &cur);
    if (cur < 0) return Positions::Invalid;
    const int half = curD / 2;
    while (gd[static_cast<size_t>(cur)] > half) {
        int x = cur % W, y = cur / W, next = -1;
        const int nx[4] = {x + 1, x - 1, x, x}, ny[4] = {y, y, y + 1, y - 1};
        for (int k = 0; k < 4; ++k) {
            if (nx[k] < 0 || ny[k] < 0 || nx[k] >= W || ny[k] >= H) continue;
            int j = ny[k] * W + nx[k];
            if (gd[static_cast<size_t>(j)] == gd[static_cast<size_t>(cur)] - 1) { next = j; break; }
        }
        if (next < 0) break;
        cur = next;
    }
    return Position(TilePosition(cur % W, cur / W)) + Position(16, 16);
}

// 완성된 게이트의 집결지를 지금 규칙의 자리로 맞춘다 (다를 때만 명령: 매번 명령하면 APM 낭비)
void BuildExecutor::updateRally() {
    if (rallyMode_ == 2) return;
    Position p = rallyMode_ == 1 ? rallyManual_ : rallyAuto();
    rallyNow_ = p;
    if (!p.isValid()) return;
    for (auto u : myUnits()) {
        if (u->getType() != UnitTypes::Protoss_Gateway || !u->isCompleted()) continue;
        Position cur = u->getRallyPosition();
        if (u->getRallyUnit() || !cur.isValid() || cur.getApproxDistance(p) > 32) u->setRallyPoint(p);
    }
}

void BuildExecutor::pruneEnemyBuildings() {
    for (auto it = enemyBuildings_.begin(); it != enemyBuildings_.end();) {
        Unit u = Broodwar->getUnit(it->first);
        bool seen = u && u->exists() && u->isVisible();
        if (seen) { it->second.pos = u->getPosition(); ++it; continue; }  // 보이면 위치 갱신 (뜬 테란 건물)
        if (Broodwar->isVisible(TilePosition(it->second.pos))) { it = enemyBuildings_.erase(it); continue; }  // 자리가 보이는데 없다
        ++it;
    }
}

Position BuildExecutor::attackTarget(std::string* kind) const {
    // 1) 본 적 있는 적 건물 중 본진에서 가장 가까운 것 (지금 안개 속이어도)
    Position from = mainNexus_ ? mainNexus_->getPosition() : Position(Broodwar->self()->getStartLocation());
    const SeenBuilding* best = nullptr;
    int bestD = 1 << 30;
    for (auto& kv : enemyBuildings_) {
        int d = from.getApproxDistance(kv.second.pos);
        if (d < bestD) { bestD = d; best = &kv.second; }
    }
    if (best) { if (kind) *kind = std::string("building ") + best->type.getName(); return best->pos; }
    // 2) 적 본진 추정: 우리 것이 아닌 시작 위치. 여럿이면 아직 탐사 안 한 것 중 가장 가까운 곳(탐사했는데 건물을 못 봤으면 거기 없다)
    TilePosition mine = Broodwar->self()->getStartLocation();
    TilePosition pick = TilePositions::Invalid;
    bool pickExplored = true;
    int pickD = 1 << 30;
    for (auto s : Broodwar->getStartLocations()) {
        if (s == mine) continue;
        bool explored = Broodwar->isExplored(s.x + 1, s.y + 1);
        int d = from.getApproxDistance(Position(s));
        if ((pickExplored && !explored) || (explored == pickExplored && d < pickD)) { pick = s; pickExplored = explored; pickD = d; }
    }
    if (pick.isValid()) { if (kind) *kind = "enemy start (guess)"; return Position(pick) + Position(64, 48); }
    // 3) 맵 중앙
    if (kind) *kind = "map center";
    return Position(Broodwar->mapWidth() * 16, Broodwar->mapHeight() * 16);
}

void BuildExecutor::rebalanceBases() {
    Player me = Broodwar->self();
    // 가스 보충
    for (auto a : myUnits()) {
        if (a->getType() != UnitTypes::Protoss_Assimilator || !a->isCompleted()) continue;
        // 가스로 가기로 정했지만 아직 미네랄을 내려놓으러 가는 일꾼(toGas_)도 센다. 안 세면 네 번째 일꾼을 더 보낸다 (2026-12-23)
        int gasWorkers = 0;
        for (auto& kv : toGas_) if (kv.second == a) ++gasWorkers;
        for (auto u : myUnits()) if (u->getType().isWorker() && !toGas_.count(u->getID()) && (u->isGatheringGas() || u->isCarryingGas()) && u->getDistance(a) < 400) ++gasWorkers;
        std::vector<Unit> cands;
        for (auto u : myUnits())
            if (u->getType().isWorker() && u->isCompleted() && !isBuilder(u) && !u->isConstructing() && !u->isGatheringGas() && !u->isCarryingGas()
                && !toGas_.count(u->getID()) && !u->isCarryingMinerals() && u->getDistance(a) < 600) cands.push_back(u);
        std::sort(cands.begin(), cands.end(), [&](Unit x, Unit y) { return x->getDistance(a) < y->getDistance(a); });
        for (size_t i = 0; i < cands.size() && gasWorkers < 3; ++i, ++gasWorkers) cands[i]->gather(a);
    }
    spreadWorkers();
}

// 기지 사이의 미네랄 일꾼 나누기
void BuildExecutor::spreadWorkers() {
    // 기지별 미네랄 일꾼 (캐는 덩이 기준. 옮기는 중인 일꾼은 받는 기지에 센다 → 같은 일꾼을 두 번 옮기지 않는다)
    std::vector<BaseLoad> bases;
    for (auto& b : baseLoads(true)) if (b.patches > 0) bases.push_back(b);
    if (bases.size() < 2) return;
    int moves = 0;
    const int kMaxMoves = 12;  // 앞마당 활성화를 늦추지 않게 한 번에 넉넉히 옮긴다 (2026-11-08: 4기씩이라 늦었다)
    for (int pass = 0; pass < 2 && moves < kMaxMoves; ++pass) {
        int fillTo = pass == 0 ? 2 : 3;     // 1차: 2배수 미만 기지 채우기, 2차: 3배수 미만 기지 채우기
        int takeAbove = pass == 0 ? 2 : 3;  // 1차: 2배수 넘는 기지에서, 2차: 3배수 넘는 기지에서
        for (auto& recv : bases) {
            while (moves < kMaxMoves && static_cast<int>(recv.workers.size()) < fillTo * recv.patches) {
                BaseLoad* donor = nullptr;
                for (auto& b : bases) if (&b != &recv && static_cast<int>(b.workers.size()) > takeAbove * b.patches && (!donor || b.workers.size() > donor->workers.size())) donor = &b;
                if (!donor) break;
                // 빈손 우선
                size_t pick = 0;
                for (size_t i = 0; i < donor->workers.size(); ++i) if (!donor->workers[i]->isCarryingMinerals()) { pick = i; break; }
                Unit u = donor->workers[pick];
                Unit target = leastLoadedPatch(recv, workerPatch_);
                if (!target) break;
                workerPatch_[u->getID()] = target;
                u->gather(target);
                recv.workers.push_back(u);
                donor->workers.erase(donor->workers.begin() + static_cast<long>(pick));
                ++moves;
            }
        }
    }
}

// 기술 건물 상태: {"assimilator":{"ready":n,"building":[남은프레임...],"pending":[경과프레임...]}, "core":..., "citadel":..., "archives":...}
std::string BuildExecutor::techJson() const {
    struct E { const char* key; UnitType t; } list[] = {
        {"assimilator", UnitTypes::Protoss_Assimilator}, {"core", UnitTypes::Protoss_Cybernetics_Core},
        {"citadel", UnitTypes::Protoss_Citadel_of_Adun}, {"archives", UnitTypes::Protoss_Templar_Archives},
        {"nexus", UnitTypes::Protoss_Nexus}};
    int frame = Broodwar->getFrameCount();
    std::string out = "{";
    bool first = true;
    for (auto& e : list) {
        std::vector<int> building, pending;
        int ready = 0;
        for (auto u : myUnits())
            if (u->getType() == e.t) { if (u->isCompleted()) ++ready; else building.push_back(buildLeft(u)); }
        for (auto& w : watches_) if (w.type == e.t) pending.push_back(frame - w.issuedFrame);
        mj::Writer w;
        w.key("ready").value(ready).key("building").intArray(building).key("pending").intArray(pending);
        out += std::string(first ? "" : ",") + "\"" + e.key + "\":" + w.str();
        first = false;
    }
    return out + "}";
}

// 건설 감시 상태: [{"type":"Protoss_Citadel_of_Adun","age":f,"retries":n,"builder":"idle|moving|none"}, ...]
std::string BuildExecutor::watchesJson() const {
    std::string out = "[";
    int frame = Broodwar->getFrameCount();
    bool first = true;
    for (auto& w : watches_) {
        std::string b = !w.builder || !w.builder->exists() ? "none" : (w.builder->isIdle() ? "idle" : (w.builder->isConstructing() ? "constructing" : "moving"));
        mj::Writer j;
        j.key("type").value(w.type.c_str()).key("age").value(frame - w.issuedFrame).key("retries").value(w.retries).key("builder").value(b);
        if (w.builder && w.builder->exists()) j.key("x").value(w.builder->getTilePosition().x).key("y").value(w.builder->getTilePosition().y);
        j.key("tx").value(w.tile.x).key("ty").value(w.tile.y);
        out += std::string(first ? "" : ",") + j.str();
        first = false;
    }
    return out + "]";
}

// 포기한 건설 유형 이름 목록. 한 번 보내면 비운다
std::string BuildExecutor::abandonedJson() {
    std::string out = "[";
    for (size_t i = 0; i < abandoned_.size(); ++i) out += (i ? "," : "") + mj::quote(abandoned_[i]);
    abandoned_.clear();
    return out + "]";
}

std::string BuildExecutor::obsJson(int id, bool accepted, bool done, int endFrame, const std::string& error) {
    int frame = Broodwar->getFrameCount();
    mj::Writer w;
    w.key("type").value("obs").key("id").value(id).key("frame").value(frame).key("iteration").value(frame)
     .key("state").intArray(stateVector()).key("accepted").value(accepted).key("done").value(done);
    if (endFrame >= 0) w.key("end_frame").value(endFrame); else w.key("end_frame").null();
    if (error.empty()) w.key("error").null(); else w.key("error").value(error);
    int zIssued = 0;
    for (auto u : myUnits())
        if (u->getType() == UnitTypes::Protoss_Gateway) zIssued += static_cast<int>(u->getTrainingQueue().size());
    // 스냅샷: 현재 상태에서 계획을 세울 수 있게 짓는 중인 건물의 남은 시간, 큐 상태를 싣는다
    std::vector<int> pylonsBuilding, gatesBuilding, gateQueue, gateRemaining;
    int nexusQueue = 0, nexusRemaining = 0, gas = 0, zealotsQueued = 0;
    for (auto u : myUnits()) {
        UnitType t = u->getType();
        if (t == UnitTypes::Protoss_Pylon && !u->isCompleted()) pylonsBuilding.push_back(buildLeft(u));
        else if (t == UnitTypes::Protoss_Gateway) {
            if (!u->isCompleted()) gatesBuilding.push_back(buildLeft(u));
            else {
                int q = static_cast<int>(u->getTrainingQueue().size());
                gateQueue.push_back(q);
                gateRemaining.push_back(q > 0 ? u->getRemainingTrainTime() : 0);
                zealotsQueued += q;
            }
        } else if (t == UnitTypes::Protoss_Nexus && u->isCompleted()) {
            nexusQueue += static_cast<int>(u->getTrainingQueue().size());
            if (!u->getTrainingQueue().empty()) nexusRemaining = u->getRemainingTrainTime();
        }
    }
    gas = Broodwar->self()->gas();
    // 명령은 냈지만 아직 놓이지 않은 건설(BuildWatch): 예약 비용과 명령 뒤 경과 프레임
    std::vector<int> pylonsPending, gatesPending;
    int reserved = 0, reservedGasPending = 0;
    for (auto& bw : watches_) {
        reserved += bw.type.mineralPrice();
        reservedGasPending += bw.type.gasPrice();
        if (bw.type == UnitTypes::Protoss_Pylon) pylonsPending.push_back(frame - bw.issuedFrame);
        else if (bw.type == UnitTypes::Protoss_Gateway) gatesPending.push_back(frame - bw.issuedFrame);
    }
    mj::Writer ex;
    if (endsOnFailure()) {
        // 지금 고를 수 있는 명령. available: 시키면 실행된다. 짓는 중인 건물도 있는 것으로 보고, 완성과 자원은 기다린다. ready: 바로 실행된다
        std::vector<int> available, ready;
        for (int a = 0; a <= kLastAction && !done && !ended_; ++a) {
            if (!knownAction(a)) continue;
            if (impossible(a).empty()) available.push_back(a);
            if (readyNow(a)) ready.push_back(a);
        }
        ex.key("available").intArray(available).key("ready").intArray(ready);
    }
    if (probing() && !pending_.never.empty()) ex.key("logic").value(pending_.never).key("logic_frame").value(pending_.neverFrame);
    ex.key("gateways_ready").value(countCompleted(UnitTypes::Protoss_Gateway))
      .key("pylons_ready").value(countCompleted(UnitTypes::Protoss_Pylon))
      .key("zealots_in_production").value(zIssued)
      .key("prefix").intArray(commandLog_)
      .key("live").value(live_)
      .key("map").value(Broodwar->mapFileName())
      .key("start_player").value(Broodwar->self()->getID())
      .key("start_tile").intArray({Broodwar->self()->getStartLocation().x, Broodwar->self()->getStartLocation().y})
      .key("zealots_completed").value(zealotsCompleted_).key("dragoons_completed").value(dragoonsCompleted_)
      .key("gas").value(gas)
      .key("nexus_queue").value(nexusQueue).key("nexus_remaining").value(nexusRemaining)
      .key("pylons_building").intArray(pylonsBuilding).key("gateways_building").intArray(gatesBuilding)
      .key("gate_queue").intArray(gateQueue).key("gate_remaining").intArray(gateRemaining)
      .key("reserved_minerals").value(reserved + reserveMinerals_).key("reserve_gas").value(reserveGas_)
      .key("reserved_gas").value(reservedGasPending + reserveGas_)
      .key("supply_issued").value(supplyInUse() / 2)
      .key("watches").raw(watchesJson())
      .key("abandoned").raw(abandonedJson())
      .key("tech").raw(techJson())
      .key("bases").raw(basesJson()).key("buildings").raw(buildingsJson()).key("lines").raw(linesJson()).key("laid").value(laidOrder()).key("units").raw(unitsJson())
      .key("pylons_pending_elapsed").intArray(pylonsPending).key("gateways_pending_elapsed").intArray(gatesPending);
    w.key("extra").raw(ex.str());
    return w.str();
}

void BuildExecutor::logObservation(int action, int frame) {
    std::ofstream f(logPath_, std::ios::app);
    if (!f) return;
    mj::Writer w;
    w.key("action").value(action).key("frame").value(frame).key("state").intArray(stateVector()).key("prefix").intArray(commandLog_);
    f << w.str() << '\n';
}

// ------------------------------------------------------------------ 자동 기능
void BuildExecutor::assignMinerals() {
    if (!mainNexus_) return;
    Position base = mainNexus_->getPosition();
    for (auto m : Broodwar->getStaticMinerals())
        if (m->getDistance(base) < 320) patches_.push_back(m);
    geysers_.clear();
    for (auto g : Broodwar->getStaticGeysers())
        if (g->getDistance(base) < 400) geysers_.push_back(g);
    std::sort(patches_.begin(), patches_.end(), [&](Unit a, Unit b) {
        int da = a->getDistance(base), db = b->getDistance(base);
        return da != db ? da < db : unitBefore(a, b);
    });
    mainPatches_ = patches_;      // 건물 자리는 늘 본진의 덩이로 정한다. patches_ 에는 멀티의 덩이가 더해진다 (2026-12-23: 멀티를 가면 게이트 자리가 없어졌다)
    if (patches_.empty()) return;
    std::vector<Unit> workers;
    for (auto u : myUnits())
        if (u->getType().isWorker()) workers.push_back(u);
    std::sort(workers.begin(), workers.end(), unitBefore);
    startWorkers_.clear();
    startWorkersLeft_ = static_cast<int>(workers.size());
    for (size_t i = 0; i < workers.size(); ++i) {
        Unit p = patches_[i % patches_.size()];
        workerPatch_[workers[i]->getID()] = p;
        workers[i]->gather(p);
    }
}

void BuildExecutor::autoMine() {
    for (auto u : myUnits()) {
        if (!u->getType().isWorker() || !u->isCompleted()) continue;
        if (isBuilder(u)) continue;  // 건설 가는 일꾼은 건드리지 않는다
        if (rules_.gas && toGas_.count(u->getID())) {
            Unit a = toGas_[u->getID()];
            int now = Broodwar->getFrameCount(), &sent = gasSent_[u->getID()];
            if (!a || !a->exists()) { toGas_.erase(u->getID()); gasSent_.erase(u->getID()); continue; }  // 가스 건물이 부서졌다
            workerPatch_.erase(u->getID());
            if (sent && now - sent < kGasConfirmFrames) continue;
            // 명령이 무시되는 때가 있다. 정말 가스로 가는 것을 보고 나서 놓아준다. 예전엔 한 번 보내고 끝내 2기로 캐는 판이 있었다 (2026-12-23)
            if (sent && (u->isGatheringGas() || u->isCarryingGas())) { toGas_.erase(u->getID()); gasSent_.erase(u->getID()); }
            else if (!u->isCarryingMinerals()) { u->gather(a); sent = now; }
            else if (u->getOrder() != Orders::ReturnMinerals) u->returnCargo();
            continue;
        }
        if (u->isGatheringGas() || u->isCarryingGas()) { workerPatch_.erase(u->getID()); continue; }  // 가스 일꾼: 미네랄 배정을 지운다
        // 실제로 캐러 가는 덩이로 배정을 맞춘다 (사람이 옮긴 일꾼, 덩이 바꾸기도 따라간다)
        Unit ot = u->getOrderTarget();
        auto own = workerPatch_.find(u->getID());
        if (rules_.lock && own != workerPatch_.end() && own->second && own->second->exists() && own->second->getResources() > 0) {
            // 도착한 덩이가 차 있으면 엔진이 옆 덩이로 보낸다. 배정된 덩이로 되돌린다
            if (ot && ot != own->second && u->getOrder() == Orders::MoveToMinerals && !u->isCarryingMinerals()) u->gather(own->second);
        } else if (ot && ot->exists() && ot->getType().isMineralField()) workerPatch_[u->getID()] = ot;
        if (!u->isIdle()) continue;
        auto it = workerPatch_.find(u->getID());
        Unit p = it != workerPatch_.end() ? it->second : nullptr;
        if (!p || !p->exists() || p->getResources() <= 0) {
            p = choosePatch(u);
            if (p) workerPatch_[u->getID()] = p;
        }
        if (p) u->gather(p);
    }
}

Unit BuildExecutor::minedPatch(Unit u) const {
    if (!u || !u->exists() || !u->getType().isWorker() || !u->isCompleted()) return nullptr;
    if (isBuilder(u) || u->isConstructing() || u->isGatheringGas() || u->isCarryingGas()) return nullptr;
    Unit t = u->getOrderTarget();
    if (t && t->exists() && t->getType().isMineralField()) return t;
    auto it = workerPatch_.find(u->getID());
    if (it != workerPatch_.end() && it->second && it->second->exists()) return it->second;
    return nullptr;
}

std::vector<BuildExecutor::BaseLoad> BuildExecutor::baseLoads(bool completedOnly) const {
    std::vector<BaseLoad> out;
    for (auto d : myUnits()) {
        if (!d->getType().isResourceDepot() || (completedOnly && !d->isCompleted())) continue;
        BaseLoad b;
        b.depot = d;
        for (auto m : ordered(Broodwar->getMinerals()))
            if (m->exists() && m->getResources() > 0 && m->getDistance(d) < 320) { ++b.patches; b.patchUnits.push_back(m); }
        out.push_back(b);
    }
    for (auto u : myUnits()) {
        Unit p = minedPatch(u);
        if (!p) continue;
        BaseLoad* best = nullptr;
        int bd = 1 << 30;
        for (auto& b : out) {
            int d = p->getDistance(b.depot);
            if (d < 320 && d < bd) { bd = d; best = &b; }
        }
        if (best) best->workers.push_back(u);
    }
    return out;
}

Unit BuildExecutor::leastLoadedPatch(const BaseLoad& b, const std::map<int, Unit>& assign) {
    Unit best = nullptr;
    int bestLoad = 1 << 30, bestD = 1 << 30;
    for (auto m : b.patchUnits) {
        int load = 0;
        for (auto& kv : assign) if (kv.second == m) ++load;
        int d = m->getDistance(b.depot);
        if (load < bestLoad || (load == bestLoad && d < bestD)) { bestLoad = load; bestD = d; best = m; }
    }
    return best;
}

Unit BuildExecutor::choosePatch(Unit u) const {
    std::vector<BaseLoad> bases = baseLoads(true);
    const BaseLoad* best = nullptr;
    int bestTier = 9, bestD = 1 << 30;
    for (auto& b : bases) {
        if (b.patches == 0) continue;
        int tier = loadTier(b), d = u->getDistance(b.depot);
        if (tier < bestTier || (tier == bestTier && d < bestD)) { bestTier = tier; bestD = d; best = &b; }
    }
    return best ? leastLoadedPatch(*best, workerPatch_) : nullptr;
}

int BuildExecutor::countCompleted(UnitType t) const {
    int n = 0;
    for (auto u : myUnits()) if (u->getType() == t && u->isCompleted()) ++n;
    return n;
}

int BuildExecutor::countAll(UnitType t) const {
    int n = 0;
    for (auto u : myUnits()) if (u->getType() == t) ++n;
    return n;
}

// 큐에서 대기 중(생산 시작 전)인 유닛의 인구. BW 의 supplyUsed() 는 생산이 시작된 유닛만 센다.
// 예전엔 실행기가 낸 명령을 누적(issuedSupply_)했는데 유닛이 죽어도 줄지 않아 인구가 남는데도 "불가"를 냈다(2026-11-08).
int BuildExecutor::queuedSupply() const {
    int s = 0;
    for (auto u : myUnits()) {
        auto q = u->getTrainingQueue();
        for (size_t i = 1; i < q.size(); ++i) s += q[i].supplyRequired();
    }
    return s;
}

int BuildExecutor::supplyInUse() const {
#ifdef OPENBW
    // 유닛과 큐를 직접 센다. 앞 유닛이 막 완성된 프레임에는 큐의 다음 유닛이 아직 생산을 시작하지 않아 supplyUsed() 에도
    // queuedSupply() 에도 없다. 그 한 프레임에 받은 질럿은 게임이 버려 에피소드가 끝나지 않았다 (2026-12-22).
    // 1.16.1 에도 있을 수 있는 틈이지만 확인하지 못해 그대로 둔다
    int s = 0;
    for (auto u : myUnits()) {
        s += u->getType().supplyRequired();
        auto q = u->getTrainingQueue();
        Unit now = u->getBuildUnit();
        for (size_t i = now && !now->isCompleted() ? 1 : 0; i < q.size(); ++i) s += q[i].supplyRequired();
    }
    return s;
#else
    return Broodwar->self()->supplyUsed() + queuedSupply();
#endif
}

bool BuildExecutor::canAffordSupply(UnitType t) const {
    return supplyInUse() + t.supplyRequired() <= Broodwar->self()->supplyTotal();
}

Unit BuildExecutor::pickBuilder(TilePosition near, const std::vector<int>* exclude) const {
    Unit best = nullptr;
    int bestD = 1 << 30;
    Position target(near);
    for (auto u : myUnits()) {
        if (!u->getType().isWorker() || !u->isCompleted()) continue;
        if (exclude && std::find(exclude->begin(), exclude->end(), u->getID()) != exclude->end()) continue;  // 전에 실패한 프로브
        if (u->isCarryingMinerals() || u->isConstructing()) continue;
        if (u->isGatheringGas() || u->isCarryingGas()) continue;  // 가스 일꾼(사람이 붙인 것)은 건설에 쓰지 않는다
        if (isBuilder(u)) continue;  // 다른 건설 명령을 수행하러 가는 중. 다시 고르면 그 명령이 취소된다
        int d = u->getDistance(target);
        if (d < bestD || (d == bestD && unitBefore(u, best))) { bestD = d; best = u; }
    }
    return best;
}

TilePosition BuildExecutor::findBuildTile(UnitType type, TilePosition anchor, int maxRadius, Unit builder, int pathMode) const {
    // 결정론적 나선 탐색. 같은 상황이면 같은 자리를 고른다 (노이즈 줄이기)
    for (int r = 0; r <= maxRadius; ++r) {
        for (int dx = -r; dx <= r; ++dx) {
            for (int dy = -r; dy <= r; ++dy) {
                if (std::max(std::abs(dx), std::abs(dy)) != r) continue;
                TilePosition t(anchor.x + dx, anchor.y + dy);
                if (!t.isValid()) continue;
                if (type.requiresPsi() && !Broodwar->hasPower(t, type)) continue;
                // checkExplored=true: 시야 밖 타일은 canBuildHere 가 통과해도 build() 가 Unbuildable_Location 으로 거부한다 (2026-11-08)
                if (!Broodwar->canBuildHere(t, type, builder, true)) continue;
                // canBuildHere 는 건물의 그림 크기로만 겹침을 본다. 그림이 작은 시타델은 파일런과 한 칸 겹쳐도 통과하고, 게임은 거부하고,
                // 여기서는 같은 자리를 끝없이 다시 골랐다 (2026-12-22, verify_logic.py). 칸이 비었는지 따로 본다
                bool occupied = false;
                for (int x = t.x; x < t.x + type.tileWidth(); ++x)
                    for (int y = t.y; y < t.y + type.tileHeight(); ++y) if (!Broodwar->isBuildable(x, y, true)) occupied = true;
                if (occupied) continue;
                if (badTiles_.count(t.x * 10000 + t.y)) continue;  // build() 가 거부했던 자리는 다시 고르지 않는다
                // 아직 놓이지 않은 건설 명령의 자리와 겹치면 피한다 (canBuildHere 는 명령만 내린 자리를 모른다)
                bool overlaps = false;
                for (auto& w : watches_) {
                    if (!w.tile.isValid()) continue;
                    bool sepX = t.x + type.tileWidth() <= w.tile.x || w.tile.x + w.type.tileWidth() <= t.x;
                    bool sepY = t.y + type.tileHeight() <= w.tile.y || w.tile.y + w.type.tileHeight() <= t.y;
                    if (!sepX && !sepY) { overlaps = true; break; }
                }
                if (overlaps) continue;
                // 길막 방지: 이 건물을 놓아도 본진에서 바깥으로 나가는 땅길이 남고, 건물 옆에서도 나갈 수 있어야 한다
                if (pathMode == 0 && !keepsPath(t, type, true)) continue;
                if (pathMode == 1 && !keepsPath(t, type, false)) continue;
                // 자원 길을 막지 않는다: 미네랄 덩이 근처, 간헐천 근처, 넥서스-간헐천 사이 통로(가스 일꾼 왕복)를 피한다
                if (mainNexus_) {
                    Position c(t.x * 32 + type.tileWidth() * 16, t.y * 32 + type.tileHeight() * 16);
                    bool blocks = false;
                    for (auto m : patches_) if (m->getDistance(c) < 96) blocks = true;
                    Position n = mainNexus_->getPosition();
                    for (auto g : geysers_) {
                        if (g->getDistance(c) < 160) blocks = true;
                        // 점 c 와 선분 n-g 의 거리
                        Position gp = g->getPosition();
                        double vx = gp.x - n.x, vy = gp.y - n.y, wx = c.x - n.x, wy = c.y - n.y;
                        double len2 = vx * vx + vy * vy;
                        double s = len2 > 0 ? std::max(0.0, std::min(1.0, (wx * vx + wy * vy) / len2)) : 0.0;
                        double dx = c.x - (n.x + s * vx), dy = c.y - (n.y + s * vy);
                        if (dx * dx + dy * dy < 96.0 * 96.0) blocks = true;
                    }
                    if (blocks) continue;
                }
                return t;
            }
        }
    }
    return TilePositions::Invalid;
}

// 규칙 site: 광물 쪽 기준점에서 가장 가까운 자리. 유닛이 서 있는지는 보지 않는다. 지나가는 일꾼 때문에 자리가 바뀌면
// 같은 명령열이 다른 판이 된다. 유닛이 막고 있으면 비킬 때까지 다시 시도한다(issueBuild)
TilePosition BuildExecutor::siteTile(UnitType type) const {
    if (!mainNexus_ || mainPatches_.empty()) return TilePositions::Invalid;
    Position n = mainNexus_->getPosition();
    double mx = 0, my = 0;
    for (auto m : mainPatches_) { mx += m->getInitialPosition().x; my += m->getInitialPosition().y; }
    mx /= mainPatches_.size(); my /= mainPatches_.size();
    const double rx = n.x + (mx - n.x) * siteBias_, ry = n.y + (my - n.y) * siteBias_;
    const int w = type.tileWidth(), h = type.tileHeight();
    // 일꾼이 다니는 길: 넥서스와 덩이·간헐천을 잇는 선분에서 떨어져야 한다
    auto nearLine = [&](Position c, Position g, double gap) {
        double vx = g.x - n.x, vy = g.y - n.y, len2 = vx * vx + vy * vy;
        double k = len2 > 0 ? std::max(0.0, std::min(1.0, ((c.x - n.x) * vx + (c.y - n.y) * vy) / len2)) : 0.0;
        double dx = std::max(0.0, std::abs(c.x - (n.x + k * vx)) - w * 16), dy = std::max(0.0, std::abs(c.y - (n.y + k * vy)) - h * 16);
        return dx * dx + dy * dy < gap * gap;
    };
    std::vector<std::pair<double, TilePosition>> spots;
    TilePosition nt = mainNexus_->getTilePosition();
    for (int x = nt.x - 16; x <= nt.x + 18; ++x)
        for (int y = nt.y - 16; y <= nt.y + 18; ++y) {
            TilePosition t(x, y);
            if (!t.isValid() || !TilePosition(x + w - 1, y + h - 1).isValid() || badTiles_.count(x * 10000 + y)) continue;
            Position c(x * 32 + w * 16, y * 32 + h * 16);
            spots.push_back({(c.x - rx) * (c.x - rx) + (c.y - ry) * (c.y - ry), t});
        }
    std::sort(spots.begin(), spots.end());
    // 파일런은 간격을 지킬 자리가 없으면 붙여 짓는다. 그때는 전력보다 인구가 필요하다. 한 칸 통로(마지막 단계)를 먼저 쓰면
    // 언덕 입구가 좁아져 일꾼과 드라군이 서로 막고 본진이 닫힌다 (2026-12-23: 파일런 18개째)
    for (int mode = 0; mode < (type == UnitTypes::Protoss_Pylon ? 3 : 2); ++mode)
        for (auto& s : spots) {
            TilePosition t = s.second;
            if (type.requiresPsi() && !Broodwar->hasPower(t, type)) continue;
            bool ok = true;
            for (int x = t.x; x < t.x + w && ok; ++x)
                for (int y = t.y; y < t.y + h && ok; ++y) ok = Broodwar->isBuildable(x, y, true) && Broodwar->isExplored(x, y);
            for (auto& b : watches_) {
                if (!ok || !b.tile.isValid()) continue;
                ok = t.x + w <= b.tile.x || b.tile.x + b.type.tileWidth() <= t.x || t.y + h <= b.tile.y || b.tile.y + b.type.tileHeight() <= t.y;
            }
            Position c(t.x * 32 + w * 16, t.y * 32 + h * 16);
            for (auto m : mainPatches_) if (ok && nearLine(c, m->getInitialPosition(), 40)) ok = false;
            for (auto g : geysers_) if (ok && nearLine(c, g->getInitialPosition(), 40)) ok = false;
            // 파일런끼리 붙으면 게이트를 놓을 전력 자리를 스스로 막는다. 5x4칸 떨어지면 짓는 순서와 상관없이 자리 수가 같다(파일런 1~4개에 4, 7, 9, 12. 짓는 순서를 섞으면 4개에 9까지 준다)
            if (ok && mode < 1 && type == UnitTypes::Protoss_Pylon) {
                auto close = [&](TilePosition p) { return std::abs(p.x - t.x) < 5 && std::abs(p.y - t.y) < 4; };
                for (auto u : myUnits()) if (u->getType() == type && close(u->getTilePosition())) ok = false;
                for (auto& b : watches_) if (b.type == type && b.tile.isValid() && close(b.tile)) ok = false;
            }
            // 새 일꾼은 넥서스 아래쪽으로 나온다. 넥서스 둘레 한 칸은 비운다
            if (ok && t.x < nt.x + 5 && t.x + w > nt.x - 1 && t.y < nt.y + 4 && t.y + h > nt.y - 1) ok = false;
            if (ok && keepsPath(t, type, mode == 0)) return t;
        }
    return TilePositions::Invalid;
}

// 기지 자리들과, 본진에서 그 자리로 가는 땅길에서 가장 먼 넓은 곳. 맵 가운데에 모았더니 본진과 앞마당 사이의 길을 막아
// 파일런을 지으러 가는 일꾼이 영영 닿지 못했다 (2026-12-23)
Position BuildExecutor::quietSpot() const {
    if (quietSpot_.isValid()) return quietSpot_;
    const std::vector<int>& gd = groundDistance();
    const int W = Broodwar->mapWidth(), H = Broodwar->mapHeight();
    if (gd.empty()) return quietSpot_;
    std::vector<int> away(gd.size(), -1), q;
    auto mark = [&](int i) { if (away[static_cast<size_t>(i)] < 0) { away[static_cast<size_t>(i)] = 0; q.push_back(i); } };
    for (auto m : Broodwar->getStaticMinerals()) {
        TilePosition t = m->getInitialTilePosition();
        int cur = -1;
        for (int y = std::max(0, t.y - 3); y <= std::min(H - 1, t.y + 3); ++y)
            for (int x = std::max(0, t.x - 3); x <= std::min(W - 1, t.x + 4); ++x) {
                int i = y * W + x;
                if (gd[static_cast<size_t>(i)] >= 0 && (cur < 0 || gd[static_cast<size_t>(i)] < gd[static_cast<size_t>(cur)])) cur = i;
            }
        while (cur >= 0) {                                   // 거리가 1씩 줄어드는 이웃을 따라 본진까지
            mark(cur);
            int x = cur % W, y = cur / W, next = -1;
            const int nx[4] = {x + 1, x - 1, x, x}, ny[4] = {y, y, y + 1, y - 1};
            for (int k = 0; k < 4 && next < 0; ++k)
                if (nx[k] >= 0 && ny[k] >= 0 && nx[k] < W && ny[k] < H && gd[static_cast<size_t>(ny[k] * W + nx[k])] == gd[static_cast<size_t>(cur)] - 1 && gd[static_cast<size_t>(cur)] > 0) next = ny[k] * W + nx[k];
            cur = next;
        }
    }
    for (size_t head = 0; head < q.size(); ++head) {
        int i = q[head], x = i % W, y = i / W;
        const int nx[4] = {x + 1, x - 1, x, x}, ny[4] = {y, y, y + 1, y - 1};
        for (int k = 0; k < 4; ++k) {
            if (nx[k] < 0 || ny[k] < 0 || nx[k] >= W || ny[k] >= H) continue;
            size_t j = static_cast<size_t>(ny[k] * W + nx[k]);
            if (gd[j] < 0 || away[j] >= 0) continue;
            away[j] = away[static_cast<size_t>(i)] + 1;
            q.push_back(static_cast<int>(j));
        }
    }
    int best = -1, bestAway = 0;
    for (int y = 5; y < H - 5; ++y)
        for (int x = 5; x < W - 5; ++x) {
            size_t i = static_cast<size_t>(y * W + x);
            if (away[i] <= bestAway) continue;
            int open = 0;
            for (int dy = -5; dy <= 5; ++dy) for (int dx = -5; dx <= 5; ++dx) open += gd[static_cast<size_t>((y + dy) * W + x + dx)] >= 0;
            if (open >= 100) { best = static_cast<int>(i); bestAway = away[i]; }       // 11x11 가운데 100칸. 드라군 70기가 들어간다
        }
    if (best >= 0) quietSpot_ = Position(TilePosition(best % W, best / W)) + Position(16, 16);
    return quietSpot_;
}

// 학습하는 판에는 집결지가 없어 다 나온 유닛이 게이트를 둘러싼다. 나올 자리가 없으면 엔진은 다 만든 유닛을 취소하고 돈을 돌려준다
// (2026-12-23: 게이트 3개에서 드라군 70을 시키면 57~68기에서 멈췄다). 일꾼이 다니지 않는 곳(quietSpot)으로 보낸다.
// 24기부터만 한다. 그보다 작은 판은 막히지 않고, 규칙을 넣기 전과 한 프레임도 다르지 않다
void BuildExecutor::gatherArmy() {
    std::vector<Unit> army;
    for (auto u : myUnits()) {
        UnitType t = u->getType();
        if (!t.isBuilding() && !t.isWorker() && !t.isFlyer() && t.canMove() && u->isCompleted()) army.push_back(u);
    }
    if (army.size() < 24) return;
    const Position mid = quietSpot();
    if (!mid.isValid()) return;
    for (auto u : army) {
        // 아콘이 목표면 템플러는 합체하러 가는 중일 수 있다
        if ((u->getType() == UnitTypes::Protoss_High_Templar && goal_.count(31)) || (u->getType() == UnitTypes::Protoss_Dark_Templar && goal_.count(32))) continue;
        if (u->isIdle() && u->getDistance(mid) > 480) u->move(mid);
    }
}

// 멀티 완성(또는 rebalance 메시지): 그 기지의 덩이를 등록하고, 본진에서 덩이당 2기를 넘는 일꾼을 옮긴다.
// 본진 일꾼은 (건설·가스 제외) 전부 세고, 옮길 때는 빈손을 먼저 고른다. 미네랄을 든 일꾼을 세지 않으면 초과분이 0 으로 나온다(2026-11-08).
void BuildExecutor::rebalanceWorkers(Unit depot) {
    if (!depot || !mainNexus_ || depot == mainNexus_) return;
    std::vector<Unit> newPatches;
    for (auto m : Broodwar->getStaticMinerals())
        if (m->getInitialPosition().getDistance(depot->getPosition()) < 320) {
            newPatches.push_back(m);
            if (std::find(patches_.begin(), patches_.end(), m) == patches_.end()) patches_.push_back(m);
        }
    std::sort(newPatches.begin(), newPatches.end(), [&](Unit a, Unit b) {
        return a->getInitialPosition().getDistance(depot->getPosition()) < b->getInitialPosition().getDistance(depot->getPosition()); });
    int mainPatches = 0;
    for (auto m : patches_) if (m->getInitialPosition().getDistance(mainNexus_->getPosition()) < 320) ++mainPatches;
    std::vector<Unit> mainWorkers;
    for (auto u : myUnits())
        if (u->getType().isWorker() && u->isCompleted() && !isBuilder(u) && !u->isGatheringGas() && !u->isCarryingGas()
            && u->getDistance(mainNexus_) < 400) mainWorkers.push_back(u);
    std::stable_sort(mainWorkers.begin(), mainWorkers.end(), [](Unit a, Unit b) { return !a->isCarryingMinerals() && b->isCarryingMinerals(); });
    int excess = static_cast<int>(mainWorkers.size()) - 2 * mainPatches;
    int moved = 0;
    for (size_t i = 0; i < mainWorkers.size() && excess > 0 && !newPatches.empty(); ++i, --excess, ++moved) {
        Unit target = newPatches[i % newPatches.size()];
        workerPatch_[mainWorkers[i]->getID()] = target;
        mainWorkers[i]->gather(target);
    }
    Broodwar->printf("expansion: %d patches, main workers %d (cap %d), moved %d", static_cast<int>(newPatches.size()),
                     static_cast<int>(mainWorkers.size()), 2 * mainPatches, moved);
}

// 앞마당: 본진 밖 미네랄 무리 중 땅길이 있고 가장 가까운 것. 넥서스 자리는 무리 둘레에서 canBuildHere 를 만족하며
// 덩이·간헐천까지 거리 합이 가장 작은 타일. (BWEM 없이 단순 규칙. 결정론: 같은 맵이면 같은 자리)
TilePosition BuildExecutor::findExpansion() const {
    int depots = 0;
    for (auto u : myUnits()) if (u->getType().isResourceDepot()) ++depots;
    for (auto& w : watches_) if (w.type.isResourceDepot()) ++depots;
    if (expansionCacheDepots_ == depots && expansionCache_.isValid()) return expansionCache_;
    expansionCache_ = computeExpansion();
    expansionCacheDepots_ = depots;
    return expansionCache_;
}

// 본진 넥서스에서 각 타일까지의 땅 거리(타일, 정적 지형 기준 BFS). 게임당 한 번 계산
const std::vector<int>& BuildExecutor::groundDistance() const {
    const int W = Broodwar->mapWidth(), H = Broodwar->mapHeight();
    if (groundDist_.size() == static_cast<size_t>(W * H) || !mainNexus_) return groundDist_;
    if (walkGrid_.size() != static_cast<size_t>(W * H)) {
        walkGrid_.assign(static_cast<size_t>(W * H), 0);
        for (int y = 0; y < H; ++y)
            for (int x = 0; x < W; ++x)
                walkGrid_[static_cast<size_t>(y * W + x)] = Broodwar->isWalkable(4 * x + 1, 4 * y + 1) && Broodwar->isWalkable(4 * x + 2, 4 * y + 1)
                    && Broodwar->isWalkable(4 * x + 1, 4 * y + 2) && Broodwar->isWalkable(4 * x + 2, 4 * y + 2);
    }
    groundDist_.assign(static_cast<size_t>(W * H), -1);
    std::vector<int> q;
    TilePosition nt = mainNexus_->getTilePosition();
    for (int y = nt.y - 1; y <= nt.y + 3; ++y)
        for (int x = nt.x - 1; x <= nt.x + 4; ++x)
            if (x >= 0 && y >= 0 && x < W && y < H && walkGrid_[static_cast<size_t>(y * W + x)] && groundDist_[static_cast<size_t>(y * W + x)] < 0) {
                groundDist_[static_cast<size_t>(y * W + x)] = 0;
                q.push_back(y * W + x);
            }
    for (size_t head = 0; head < q.size(); ++head) {
        int i = q[head], x = i % W, y = i / W, d = groundDist_[static_cast<size_t>(i)];
        const int nx[4] = {x + 1, x - 1, x, x}, ny[4] = {y, y, y + 1, y - 1};
        for (int k = 0; k < 4; ++k) {
            if (nx[k] < 0 || ny[k] < 0 || nx[k] >= W || ny[k] >= H) continue;
            size_t j = static_cast<size_t>(ny[k] * W + nx[k]);
            if (!walkGrid_[j] || groundDist_[j] >= 0) continue;
            groundDist_[j] = d + 1;
            q.push_back(static_cast<int>(j));
        }
    }
    return groundDist_;
}

TilePosition BuildExecutor::computeExpansion() const {
    if (!mainNexus_) return TilePositions::Invalid;
    Position base = mainNexus_->getPosition();
    // 이미 넥서스가 있는 곳(자기 것)은 제외
    std::vector<Position> ownDepots;
    for (auto u : myUnits()) if (u->getType().isResourceDepot()) ownDepots.push_back(u->getPosition());
    // 명령은 냈지만 아직 놓이지 않은 넥서스 자리도 '있는 것'으로 친다 (n 을 연달아 치면 같은 자리를 두 번 고르지 않게)
    for (auto& w : watches_) if (w.type.isResourceDepot() && w.tile.isValid()) ownDepots.push_back(Position(w.tile.x * 32 + 64, w.tile.y * 32 + 48));
    // 상대의 본진은 멀티 자리가 아니다 (2026-12-23: P2 에서 다섯째로 골라 일꾼이 그 앞에서 끝없이 기다렸다)
    // 상대 위치를 모르면(enemyStart_ 는 맵 가운데) 시작 자리가 둘인 맵에서만 나머지 하나로 안다
    const auto& starts = Broodwar->getStartLocations();
    for (auto t : starts) if (t == enemyStart_ || (starts.size() == 2 && t != Broodwar->self()->getStartLocation())) ownDepots.push_back(Position(t.x * 32 + 64, t.y * 32 + 48));
    // 미네랄 무리 만들기 (덩이 간 거리 200px 이내 연결)
    // 시야 밖 자원은 exists()/getResources() 가 0 이고 getType() 은 Unknown 이다. 초기 자원량·초기 위치·초기 유형을 쓴다
    // (2026-11-08 "no expansion site" 두 번: 처음엔 자원량, 다음엔 유형이 원인)
    std::vector<Unit> res;
    for (auto m : Broodwar->getStaticMinerals()) if (m->getInitialResources() > 0) res.push_back(m);
    for (auto g : Broodwar->getStaticGeysers()) res.push_back(g);
    auto posOf = [](Unit u) { return u->getInitialPosition(); };
    std::vector<int> cluster(res.size(), -1);
    int nc = 0;
    for (size_t i = 0; i < res.size(); ++i) {
        if (cluster[i] >= 0) continue;
        cluster[i] = nc;
        std::vector<size_t> stack{i};
        while (!stack.empty()) {
            size_t a = stack.back(); stack.pop_back();
            for (size_t b = 0; b < res.size(); ++b)
                if (cluster[b] < 0 && posOf(res[a]).getDistance(posOf(res[b])) < 200) { cluster[b] = nc; stack.push_back(b); }
        }
        ++nc;
    }
    TilePosition best = TilePositions::Invalid;
    double bestDist = 1e18;
    for (int k = 0; k < nc; ++k) {
        std::vector<Unit> members;
        for (size_t i = 0; i < res.size(); ++i) if (cluster[i] == k) members.push_back(res[i]);
        int minerals = 0;
        for (auto m : members) if (m->getInitialType().isMineralField()) ++minerals;
        if (minerals < 4) continue;
        Position center(0, 0);
        for (auto m : members) center += posOf(m);
        center = Position(center.x / static_cast<int>(members.size()), center.y / static_cast<int>(members.size()));
        bool taken = false;
        for (auto& d : ownDepots) if (d.getDistance(center) < 400) taken = true;
        if (taken) continue;
        // 땅 거리: 무리 중심 근처에서 BFS 거리가 있는 가장 가까운 타일. 직선 거리는 절벽 너머 기지를 '가깝다'고 본다
        const std::vector<int>& gd = groundDistance();
        double dist = 1e9;
        {
            TilePosition cc(center);
            const int W = Broodwar->mapWidth(), H = Broodwar->mapHeight();
            for (int dy = -8; dy <= 8; ++dy)
                for (int dx = -8; dx <= 8; ++dx) {
                    int x = cc.x + dx, y = cc.y + dy;
                    if (x < 0 || y < 0 || x >= W || y >= H || gd.empty()) continue;
                    int v = gd[static_cast<size_t>(y * W + x)];
                    if (v >= 0 && v < dist) dist = v;
                }
        }
        if (dist >= 1e9 || dist >= bestDist) continue;
        // 무리 둘레에서 넥서스 자리 찾기. 게임 규칙: 자원 저장소는 모든 자원과 타일 3칸 간격(변 기준). 그 안에서 자원 중심까지
        // 거리 제곱합이 가장 작은 칸(BWEM/BWTA 와 같은 기준). 예전의 '중심 거리 112px' 어림은 호 안쪽·간헐천 옆을 고르는 일이 있었다.
        TilePosition ct(center);
        TilePosition site = TilePositions::Invalid;
        double siteScore = 1e18;
        for (int dy = -12; dy <= 12; ++dy)
            for (int dx = -12; dx <= 12; ++dx) {
                TilePosition t(ct.x + dx, ct.y + dy);
                if (!t.isValid()) continue;
                bool ok = true;
                for (int y = t.y; y < t.y + 3 && ok; ++y)
                    for (int x = t.x; x < t.x + 4 && ok; ++x)
                        if (x >= Broodwar->mapWidth() || y >= Broodwar->mapHeight() || !Broodwar->isBuildable(x, y, false)) ok = false;
                if (!ok) continue;
                // 점수: 넥서스 4x3 상자와 각 자원 상자 사이의 타일 간격(체비셰프)의 합. 규칙상 최소 3칸이고, 많은 자원이 3칸에 붙을수록
                // 채취 왕복이 짧다(BWEM 의 기지 위치 점수와 같은 생각). 예전 '중심 거리 제곱합'은 2x1 미네랄·4x2 간헐천 모양을 무시해
                // 호 바깥쪽으로 밀렸다 (2026-11-08 사용자 정찰로 확인)
                double score = 0;
                for (auto m : members) {
                    TilePosition rt = m->getInitialTilePosition();
                    int rw = m->getInitialType().tileWidth(), rh = m->getInitialType().tileHeight();
                    int gx = std::max({0, rt.x - (t.x + 4), t.x - (rt.x + rw)});
                    int gy = std::max({0, rt.y - (t.y + 3), t.y - (rt.y + rh)});
                    bool okX = (t.x >= rt.x + rw + 3) || (rt.x >= t.x + 4 + 3);
                    bool okY = (t.y >= rt.y + rh + 3) || (rt.y >= t.y + 3 + 3);
                    if (!okX && !okY) { ok = false; break; }
                    double d = std::max(gx, gy);
                    score += m->getInitialType().isMineralField() ? d : 1.5 * d;  // 간헐천은 가스 왕복이 더 자주라 가중
                }
                if (!ok) continue;
                if (score < siteScore) { siteScore = score; site = t; }
            }
        // 땅길 확인은 (자원 위가 아닌) 넥서스 자리 기준으로
        if (site.isValid() && Broodwar->hasPath(base, Position(site.x * 32 + 64, site.y * 32 + 48))) {
            best = site; bestDist = dist;
            Broodwar->printf("expansion site (%d,%d) score %.1f for %d resources", site.x, site.y, siteScore, static_cast<int>(members.size()));
        }
        else Broodwar->printf("expansion cluster %d: %d minerals, site %s, path %d", k, minerals, site.isValid() ? "ok" : "none",
                              site.isValid() ? (int)Broodwar->hasPath(base, Position(site.x * 32 + 64, site.y * 32 + 48)) : -1);
    }
    Broodwar->printf("expansion: %d clusters, best %s", nc, best.isValid() ? "found" : "none");
    return best;
}

// 건물을 (t, type) 에 놓았다고 가정하고, 타일 격자 BFS 로 넥서스 주변 → 적 방향 목표까지 땅길이 있는지 본다.
// 보행 가능: 타일 가운데 2x2 미니타일(8px)이 모두 걸을 수 있을 때(경사로는 보행 가능·건설 불가라 isBuildable 로는 안 된다).
// 장애물: 모든 건물(자기·상대·중립), 미네랄·간헐천, 아직 놓이지 않은 건설 명령 자리, 그리고 새 건물.
bool BuildExecutor::keepsPath(TilePosition t, UnitType type, bool strict) const {
    const int W = Broodwar->mapWidth(), H = Broodwar->mapHeight();
    if (W <= 0 || H <= 0 || !mainNexus_) return true;
    std::vector<char> blocked(static_cast<size_t>(W * H), 0);
    auto block = [&](TilePosition tp, int tw, int th) {
        for (int y = tp.y; y < tp.y + th; ++y)
            for (int x = tp.x; x < tp.x + tw; ++x)
                if (x >= 0 && y >= 0 && x < W && y < H) blocked[static_cast<size_t>(y * W + x)] = 1;
    };
    if (walkGrid_.size() != static_cast<size_t>(W * H)) {
        walkGrid_.assign(static_cast<size_t>(W * H), 0);
        for (int y = 0; y < H; ++y)
            for (int x = 0; x < W; ++x)
                walkGrid_[static_cast<size_t>(y * W + x)] = Broodwar->isWalkable(4 * x + 1, 4 * y + 1) && Broodwar->isWalkable(4 * x + 2, 4 * y + 1)
                    && Broodwar->isWalkable(4 * x + 1, 4 * y + 2) && Broodwar->isWalkable(4 * x + 2, 4 * y + 2);
    }
    for (size_t i = 0; i < blocked.size(); ++i) if (!walkGrid_[i]) blocked[i] = 1;
    for (auto u : Broodwar->getAllUnits()) {
        UnitType ut = u->getType();
        if (ut.isBuilding() || ut.isMineralField() || ut == UnitTypes::Resource_Vespene_Geyser)
            block(u->getTilePosition(), ut.tileWidth(), ut.tileHeight());
    }
    for (auto& w : watches_) if (w.tile.isValid()) block(w.tile, w.type.tileWidth(), w.type.tileHeight());
    std::vector<char> blockedPre = blocked;  // 새 건물을 놓기 전
    block(t, type.tileWidth(), type.tileHeight());

    // 길의 폭: 드라군 같은 큰 유닛은 한 칸 틈을 못 지난다. 2x2 블록이 모두 빈 곳만 '지나갈 수 있는 자리'로 보고 BFS 한다
    // (블록의 왼쪽 위 칸을 대표로). 2026-11-08 한 칸 틈으로 드라군이 갇힌 뒤 강화.
    // strict: 2x2 블록(큰 유닛 통로). 완화: 한 칸이면 통로로 본다
    auto freeBlockIn = [&](const std::vector<char>& g, int x, int y) {
        if (x < 0 || y < 0 || x >= W || y >= H) return false;
        if (!strict) return !g[static_cast<size_t>(y * W + x)];
        if (x + 1 >= W || y + 1 >= H) return false;
        return !g[static_cast<size_t>(y * W + x)] && !g[static_cast<size_t>(y * W + x + 1)]
            && !g[static_cast<size_t>((y + 1) * W + x)] && !g[static_cast<size_t>((y + 1) * W + x + 1)];
    };
    auto freeBlock = [&](int x, int y) { return freeBlockIn(blocked, x, y); };
    // 놓기 전에 큰 유닛이 지날 수 있던 칸(어떤 2x2 빈 블록에든 속함)
    auto coverablePre = [&](int x, int y) {
        if (!strict) return freeBlockIn(blockedPre, x, y);
        for (int dx = -1; dx <= 0; ++dx)
            for (int dy = -1; dy <= 0; ++dy)
                if (freeBlockIn(blockedPre, x + dx, y + dy)) return true;
        return false;
    };
    TilePosition nt = mainNexus_->getTilePosition();
    int nw = mainNexus_->getType().tileWidth(), nh = mainNexus_->getType().tileHeight();
    std::vector<int> q;
    std::vector<char> seen(static_cast<size_t>(W * H), 0);  // 블록 대표 칸 기준
    auto push = [&](int x, int y) {
        if (!freeBlock(x, y)) return;
        size_t i = static_cast<size_t>(y * W + x);
        if (seen[i]) return;
        seen[i] = 1;
        q.push_back(static_cast<int>(i));
    };
    // 출발: 넥서스 둘레(2칸 두께)에서 시작하는 모든 빈 블록
    for (int x = nt.x - 2; x <= nt.x + nw; ++x)
        for (int y = nt.y - 2; y <= nt.y + nh; ++y) push(x, y);
    TilePosition goal = enemyStart_.isValid() ? enemyStart_ : TilePosition(W / 2, H / 2);
    bool reachedGoal = false;
    for (size_t head = 0; head < q.size(); ++head) {
        int i = q[head];
        int x = i % W, y = i / W;
        if (std::abs(x - goal.x) <= 6 && std::abs(y - goal.y) <= 6) reachedGoal = true;
        push(x + 1, y); push(x - 1, y); push(x, y + 1); push(x, y - 1);
    }
    if (!reachedGoal) return false;
    // 새 건물 둘레의 빈 칸은 전부, 그 칸을 덮는 2x2 블록 중 하나가 닿아야 한다. 아니면 그 칸은 새 건물이 만든 주머니다
    auto covered = [&](int x, int y) {
        if (!strict) return x >= 0 && y >= 0 && x < W && y < H && seen[static_cast<size_t>(y * W + x)] != 0;
        for (int dx = -1; dx <= 0; ++dx)
            for (int dy = -1; dy <= 0; ++dy) {
                int bx = x + dx, by = y + dy;
                if (bx < 0 || by < 0) continue;
                if (seen[static_cast<size_t>(by * W + bx)]) return true;
            }
        return false;
    };
    // 원래 한 칸짜리 홈(절벽·건물 옆)은 새 건물 탓이 아니다. 놓기 전에 지날 수 있던 칸이 놓은 뒤 닿지 않을 때만 주머니로 본다
    // (2026-11-08: 이 구분이 없어서 게이트 자리가 전부 떨어져 8초마다 건설 실패).
    for (int x = t.x - 1; x <= t.x + type.tileWidth(); ++x)
        for (int y = t.y - 1; y <= t.y + type.tileHeight(); ++y) {
            if (x < 0 || y < 0 || x >= W || y >= H) continue;
            if (blocked[static_cast<size_t>(y * W + x)]) continue;
            if (coverablePre(x, y) && !covered(x, y)) return false;
        }
    return true;
}

// 짓는 중인 건물이 완성될 때까지의 프레임. 엔진의 남은 시간은 0 이 된 뒤에 소환 마무리가 71프레임 더 있다(코어: 897 남았다고 하고 970 뒤에 완성).
// 이것을 빼고 알려 줘서 중간 상태의 계획이 건물마다 3초씩 일찍 완성된다고 봤다 (2026-12-23)
int BuildExecutor::buildLeft(Unit u) const {
    if (u->isCompleted()) return 0;
    const int left = u->getRemainingBuildTime(), now = Broodwar->getFrameCount();
    if (left > 0) return left + kWarpFrames;
    auto it = warpFrom_.find(u->getID());
    return std::max(1, kWarpFrames - (it == warpFrom_.end() ? 0 : now - it->second));
}

// 완성된 생산 건물이 새 유닛을 시작할 수 있을 때까지의 프레임
int BuildExecutor::lineLeft(Unit u) const {
    auto line = u->getTrainingQueue();
    if (line.empty()) return 0;
    if (!rules_.gate) return u->getRemainingTrainTime() + (static_cast<int>(line.size()) - 1) * 600;
    // 앞 유닛이 막 나온 프레임에는 남은 시간이 0 으로 읽힌다. 그때는 줄 첫 유닛의 생산 시간 전체가 남은 것이다
    int left = u->getRemainingTrainTime();
    // 단, 첫 프레임에는 막 나온 유닛이 아직 줄에 있다(getBuildUnit). 그것까지 세면 비는 게이트를 두고 다른 줄에 세운다 (2026-12-23)
    for (size_t i = left > 0 || u->getBuildUnit() ? 1 : 0; i < line.size(); ++i) left += line[i].buildTime();
    return left;
}

// 생산을 가장 먼저 시작할 수 있는 생산 건물(maker: 게이트, 로보틱스, 스타게이트). 짓는 중인 게이트도 후보이고, 그쪽이 더 빠르면 nullptr + waiting=true 로 기다린다
// (2026-11-08: 완성된 첫 게이트 하나에 질럿이 줄 서서 계획기가 게이트를 더 짓는 쪽을 골랐다 — 8게이트 사건)
Unit BuildExecutor::pickProducer(UnitType maker, bool* waiting) const {
    Unit best = nullptr;
    int bestStart = 1 << 30;
    bool bestDone = false;
    for (auto u : myUnits()) {
        if (u->getType() != maker) continue;
        if (u->isCompleted() && !u->isPowered()) continue;  // 파일런이 부서져 전력이 끊긴 게이트는 생산 불가 (train → Unit_Busy)
        int start = u->isCompleted() ? lineLeft(u) : buildLeft(u);
        if (start < bestStart || (start == bestStart && (u->isCompleted() != bestDone ? u->isCompleted() : unitBefore(u, best)))) { bestStart = start; best = u; bestDone = u->isCompleted(); }
    }
    if (best && !bestDone) { if (waiting) *waiting = true; return nullptr; }
    if (waiting) *waiting = false;
    return best;
}

// 명령을 내릴 수 있으면 내리고 true. 아니면 why에 이유(접두사 "fatal:"이면 재시도 없이 실패).
bool BuildExecutor::pendingOf(UnitType t) const {
    for (auto& w : watches_) if (w.type == t) return true;
    return false;
}

// 업그레이드 (공·방·쉴드). 다음 레벨을 포지에서 시작하면 done. 2·3레벨은 아카이브 필요, 진행 중이면 끝날 때까지 기다린다
bool BuildExecutor::tryUpgrade(UpgradeType up, std::string& why) {
    Player me = Broodwar->self();
    int level = me->getUpgradeLevel(up);
    if (level >= me->getMaxUpgradeLevel(up)) { why = "fatal:upgrade maxed"; return false; }
    if (me->isUpgrading(up)) { why = "upgrading (previous level)"; return false; }
    int next = level + 1;
    UnitType req = up.whatsRequired(next);
    if (req != UnitTypes::None && countCompleted(req) == 0 && !probing()) {
        bool coming = countAll(req) > 0 || pendingOf(req);
        for (auto& r : requests_) if (r.state == "queued" && typeOf(r.action) == req) coming = true;
        if (!coming) { why = std::string("fatal:requires ") + req.c_str(); return false; }
        why = std::string(req.c_str()) + " not complete";
        return false;
    }
    UnitType where = up.whatUpgrades();
    if (countCompleted(where) == 0) {
        bool coming = countAll(where) > 0 || pendingOf(where);
        for (auto& r : requests_) if (r.state == "queued" && typeOf(r.action) == where) coming = true;
        if (!coming) { why = std::string("fatal:requires ") + where.c_str(); return false; }
        why = std::string(where.c_str()) + " not complete";
        return false;
    }
    int reserved = 0, reservedGas = 0;
    for (auto& w : watches_) { reserved += w.type.mineralPrice(); reservedGas += w.type.gasPrice(); }
    if (me->minerals() - reserved - reserveMinerals_ < up.mineralPrice(next)) { why = "minerals"; return false; }
    if (up.gasPrice(next) > 0) {
        if (countAll(UnitTypes::Protoss_Assimilator) == 0 && !pendingOf(UnitTypes::Protoss_Assimilator)) { why = "fatal:needs gas (no assimilator)"; return false; }
        if (me->gas() - reservedGas - reserveGas_ < up.gasPrice(next)) { why = "gas"; return false; }
    }
    Unit forge = nullptr;
    for (auto u : myUnits())
        if (u->getType() == where && u->isCompleted() && u->isPowered() && !u->isUpgrading() && !u->isResearching()) { forge = u; break; }
    if (!forge) {
        bool coming = countAll(where) > countCompleted(where) || pendingOf(where);
        why = coming ? std::string(where.c_str()) + " not complete" : std::string(where.c_str()) + " busy";
        return false;
    }
    if (!forge->upgrade(up)) { why = "upgrade refused: " + std::string(Broodwar->getLastError().c_str()); ++pending_.retries; return false; }
    return true;
}

int BuildExecutor::pylonsComing() const {
    int n = countAll(UnitTypes::Protoss_Pylon) - countCompleted(UnitTypes::Protoss_Pylon);
    for (auto& w : watches_) if (w.type == UnitTypes::Protoss_Pylon) ++n;
    return n;
}

// 앞으로 쓸 수 있는 미네랄의 최대치: 가진 것 - 예약 + 일꾼이 든 것 + 넥서스(짓는 중 포함) 둘레에 남은 것.
// 일꾼은 넥서스에서 320 안의 덩이만 캔다(baseLoads). 놓이지 않은 넥서스가 있으면 새 덩이를 모르므로 끝없다고 본다
int BuildExecutor::mineralsReachable() const {
    int sum = Broodwar->self()->minerals();
    std::vector<Unit> depots;
    for (auto& w : watches_) {
        if (w.type.isResourceDepot()) return 1 << 30;
        sum -= w.type.mineralPrice();
    }
    for (auto u : myUnits()) {
        if (u->getType().isResourceDepot()) depots.push_back(u);
        if (u->isCarryingMinerals()) sum += 8;
    }
    for (auto m : Broodwar->getMinerals())
        for (auto d : depots) if (m->getDistance(d) < 320) { sum += m->getResources(); break; }
    return sum;
}

// 논리적으로 불가능한 명령: 이미 내린 명령이 모두 완성되고 자원이 얼마든지 모여도 조건이 채워지지 않는다.
// 적이 없으므로 다음 명령이 없으면 아무것도 바뀌지 않는다. 기다리지 않고 바로 끝낸다.
// 규칙은 짐작으로 넣지 않는다. tools/verify_logic.py 로 게임 시간 10분 동안 실행도 변화도 없는 것을 확인한 것만 넣는다
std::string BuildExecutor::impossible(int action) const {
    Player me = Broodwar->self();
    auto exists = [&](UnitType t) { return countAll(t) > 0 || pendingOf(t); };
    UpgradeType up = upgradeOf(action);
    if (up != UpgradeTypes::None) {
        int next = me->getUpgradeLevel(up) + (me->isUpgrading(up) ? 1 : 0) + 1;
        if (next > me->getMaxUpgradeLevel(up)) return "upgrade maxed";
        for (UnitType req : {up.whatUpgrades(), up.whatsRequired(next)})
            if (req != UnitTypes::None && !exists(req)) return std::string("requires ") + req.c_str();
        if (up.gasPrice(next) > 0 && !exists(UnitTypes::Protoss_Assimilator)) return "needs gas (no assimilator)";
        if (mineralsReachable() < up.mineralPrice(next)) return "minerals exhausted";
        return "";
    }
    UnitType type = typeOf(action);
    if (isMerge(type)) return partsLeft(type, false) >= 2 ? "" : std::string("requires 2 ") + partOf(type).c_str();
    if (type.supplyRequired() > 0) {
        // 오고 있는 파일런과 넥서스가 줄 인구까지 센다 (BW 2배 단위, 최대 200). 넥서스를 빼먹으면 넥서스를 짓는 동안의 일꾼을 잘못 막는다
        int nexuses = countAll(UnitTypes::Protoss_Nexus) - countCompleted(UnitTypes::Protoss_Nexus);
        for (auto& w : watches_) if (w.type == UnitTypes::Protoss_Nexus) ++nexuses;
        int total = std::min(400, me->supplyTotal() + UnitTypes::Protoss_Pylon.supplyProvided() * pylonsComing()
                                  + UnitTypes::Protoss_Nexus.supplyProvided() * nexuses);
        if (supplyInUse() + type.supplyRequired() > total) return total >= 400 ? "supply maxed (200)" : "supply impossible (need pylon)";
    }
    for (auto& kv : type.requiredUnits()) {
        UnitType req = kv.first;
        if (req == UnitTypes::Protoss_Nexus || req == UnitTypes::Protoss_Probe || req == UnitTypes::Protoss_Pylon) continue;
        if (!exists(req)) return std::string("requires ") + req.c_str();
    }
    if (type.requiresPsi() && !exists(UnitTypes::Protoss_Pylon)) return "no pylon";
    if (type.gasPrice() > 0 && !exists(UnitTypes::Protoss_Assimilator)) return "needs gas (no assimilator)";
    if (mineralsReachable() < type.mineralPrice()) return "minerals exhausted";
    if (type == UnitTypes::Protoss_Assimilator && !freeGeyser() && !geyserComing()) return "no free geyser";
    if (type == UnitTypes::Protoss_Nexus && !findExpansion().isValid()) return "no expansion site";
    // 파일런 둘레에 자리가 없는 경우는 논외로 둔다(2026-12-22 사용자 결정). 변화 없는 시간으로 끝난다
    return "";
}

// 완성된 파일런의 전력이 닿는 곳에 자리가 있는가. 가장 느슨한 기준(길막 무시)으로 찾는다
bool BuildExecutor::hasRoom(UnitType type) const {
    if (rules_.site) return siteTile(type).isValid();
    int now = Broodwar->getFrameCount();
    auto it = room_.find(type.getID());
    if (it != room_.end() && now - it->second.first < 24) return it->second.second;
    Unit builder = nullptr;
    for (auto u : myUnits()) if (u->getType().isWorker() && u->isCompleted()) { builder = u; break; }
    bool found = false;
    for (auto u : myUnits())
        if (!found && u->getType() == UnitTypes::Protoss_Pylon && u->isCompleted())
            found = findBuildTile(type, u->getTilePosition(), 16, builder, 2).isValid();
    room_[type.getID()] = {now, found};
    return found;
}

// 자원 말고는 기다릴 것이 없는가: 필요한 건물이 완성돼 있고, 인구가 남고, 만들 건물의 생산 줄이 비어 있다
bool BuildExecutor::conditionsMet(int action) const {
    if (!impossible(action).empty()) return false;
    Player me = Broodwar->self();
    auto gasFlows = [&](int price) { return me->gas() >= price || countCompleted(UnitTypes::Protoss_Assimilator) > 0; };
    UpgradeType up = upgradeOf(action);
    if (up != UpgradeTypes::None) {
        int next = me->getUpgradeLevel(up) + 1;
        UnitType req = up.whatsRequired(next);
        if (me->isUpgrading(up) || !gasFlows(up.gasPrice(next)) || (req != UnitTypes::None && countCompleted(req) == 0)) return false;
        for (auto u : myUnits())
            if (u->getType() == up.whatUpgrades() && u->isCompleted() && u->isPowered() && !u->isUpgrading() && !u->isResearching()) return true;
        return false;
    }
    UnitType type = typeOf(action);
    if (isMerge(type)) return partsLeft(type, true) >= 2;
    if (type.supplyRequired() > 0 && !canAffordSupply(type)) return false;
    for (auto& kv : type.requiredUnits()) {
        UnitType req = kv.first;
        if (req == UnitTypes::Protoss_Nexus || req == UnitTypes::Protoss_Probe || req == UnitTypes::Protoss_Pylon) continue;
        if (countCompleted(req) == 0) return false;
    }
    if (type.requiresPsi() && countCompleted(UnitTypes::Protoss_Pylon) == 0) return false;
    if (!gasFlows(type.gasPrice())) return false;
    if (type.isBuilding()) return true;
    UnitType maker = type.whatBuilds().first;
    for (auto u : myUnits()) if (u->getType() == maker && u->isCompleted() && u->isPowered() && u->getTrainingQueue().size() < 5) return true;
    return false;
}

// 기다림 없이 바로 실행되는가. tryExecute 가 보는 나머지 조건(자원, 건설 일꾼, 자리)을 명령은 내리지 않고 확인한다
bool BuildExecutor::readyNow(int action) const {
    if (!conditionsMet(action)) return false;
    Player me = Broodwar->self();
    int minerals = me->minerals() - reserveMinerals_, gas = me->gas() - reserveGas_;
    for (auto& w : watches_) { minerals -= w.type.mineralPrice(); gas -= w.type.gasPrice(); }
    UpgradeType up = upgradeOf(action);
    if (up != UpgradeTypes::None) {
        int next = me->getUpgradeLevel(up) + 1;
        return minerals >= up.mineralPrice(next) && gas >= up.gasPrice(next);
    }
    UnitType type = typeOf(action);
    if (isMerge(type)) return true;
    if (minerals < type.mineralPrice() || gas < type.gasPrice()) return false;
    if (type == UnitTypes::Protoss_Probe) return true;
    if (!type.isBuilding()) {
        Unit gate = pickProducer(type.whatBuilds().first);  // 곧 완성될 건물이 더 빠르면 그것을 기다린다
        return gate && gate->getTrainingQueue().size() < 5;
    }
    if (type.requiresPsi() && !hasRoom(type)) return false;
    TilePosition near = mainNexus_ ? mainNexus_->getTilePosition() : TilePositions::Origin;
    if (type == UnitTypes::Protoss_Nexus) near = findExpansion();
    else if (type == UnitTypes::Protoss_Assimilator) {
        if (!freeGeyser()) return false;                   // 딸린 넥서스가 아직 짓는 중이다
        near = freeGeyser()->getInitialTilePosition();
    }
    Unit builder = pickBuilder(near);
    if (!builder) return false;
    return type != UnitTypes::Protoss_Nexus || Broodwar->canBuildHere(near, type, builder, true);  // 멀티 자리를 아직 못 봤으면 정찰부터 한다
}

// 아직 어시밀레이터가 없는(명령도 안 낸) 본진 간헐천
// 짓고 있는 넥서스에 딸린 간헐천이 있는가. 그 넥서스가 완성되면 쓸 수 있다
bool BuildExecutor::geyserComing() const {
    std::vector<Position> sites;
    for (auto u : myUnits()) if (u->getType().isResourceDepot() && !u->isCompleted()) sites.push_back(u->getPosition());
    for (auto& w : watches_) if (w.type.isResourceDepot()) { TilePosition t = w.tile.isValid() ? w.tile : w.anchor; sites.push_back(Position(t.x * 32 + 64, t.y * 32 + 48)); }
    for (auto g : Broodwar->getStaticGeysers()) for (auto& p : sites) if (g->getInitialPosition().getDistance(p) < 400) return true;
    return false;
}

Unit BuildExecutor::freeGeyser() const {
    std::vector<Unit> all = geysers_;                       // 본진 것 먼저, 그다음 완성된 멀티의 것을 넥서스가 생긴 순서로
    for (auto d : myUnits()) {
        if (!d->getType().isResourceDepot() || !d->isCompleted() || d == mainNexus_) continue;
        for (auto g : ordered(Broodwar->getStaticGeysers())) if (g->getInitialPosition().getDistance(d->getPosition()) < 400) all.push_back(g);
    }
    for (auto g : all) {
        bool taken = false;
        for (auto u : Broodwar->getUnitsOnTile(g->getInitialTilePosition()))
            if (u->getType() == UnitTypes::Protoss_Assimilator) taken = true;
        for (auto& w : watches_) if (w.type == UnitTypes::Protoss_Assimilator && w.anchor == g->getInitialTilePosition()) taken = true;
        if (!taken) return g;
    }
    return nullptr;
}

// at 에서 가까운 빈 자리 가운데 skip 번째. 둘레 48픽셀에 다른 유닛과 건물이 없고 땅으로 갈 수 있다
Position BuildExecutor::openSpot(Unit a, Unit b, Position at, int skip) const {
    for (int r = 0; r <= 320; r += 64)
        for (int k = 0; k < (r ? 8 : 1); ++k) {
            const int dx[8] = {1, 0, -1, 0, 1, -1, -1, 1}, dy[8] = {0, 1, 0, -1, 1, 1, -1, -1};
            Position p(at.x + r * dx[k], at.y + r * dy[k]);
            if (!p.isValid() || !a->hasPath(p)) continue;
            bool ok = true;
            for (int x = -40; x <= 40 && ok; x += 8) for (int y = -40; y <= 40 && ok; y += 8) ok = Position(p.x + x, p.y + y).isValid() && Broodwar->isWalkable((p.x + x) / 8, (p.y + y) / 8);
            for (auto u : Broodwar->getUnitsInRectangle(p.x - 48, p.y - 48, p.x + 48, p.y + 48)) if (u != a && u != b && !u->isFlying()) ok = false;
            if (ok && skip-- <= 0) return p;
        }
    return at;
}

// 합치러 가던 템플러 둘이 건물이나 먼저 나온 아콘을 사이에 두고 멈추는 일이 있다. 서로를 목표로 걸어 돌아가는 길을 찾지 못한다
// (2026-12-23: 다크 템플러 4기를 연달아 합치면 둘째 쌍이 멈춰 있었다).
// 멈추지 않고 제자리에서 흔들리기도 한다(P2 에서 아콘 하나가 영영 안 나옴). 그래서 가까워지고 있는지도 본다.
// 둘 다 24프레임 동안 움직이지 않거나 96프레임 동안 가까워지지 않으면 가까운 빈 자리로 둘 다 보내고, 만나면 다시 합치게 한다
void BuildExecutor::checkMerges() {
    const int now = Broodwar->getFrameCount();
    // 소환이 끝난 아콘을 센다. isCompleted() 는 합쳐진 순간부터 참이라 명령(order)으로 본다. 합쳐진 직후 한 프레임은 ResetCollision 이다
    for (auto u : myUnits()) {
        const Order o = u->getOrder();
        if (!isMerge(u->getType()) || o == Orders::CompletingArchonSummon || o == Orders::ResetCollision || o == Orders::ArchonWarp || o == Orders::DarkArchonMeld) continue;
        if (!summoned_.insert(u->getID()).second) continue;
        ++made_[u->getType().getID()];
        checkGoal();
    }
    for (size_t i = 0; i < merges_.size();) {
        Merge& m = merges_[i];
        const UnitType part = partOf(m.whole);
        const bool gone = !m.a->exists() || !m.b->exists() || m.a->getType() != part || m.b->getType() != part;
        if (gone) { merges_.erase(merges_.begin() + static_cast<long>(i)); continue; }
        if (m.a->getPosition() != m.pa || m.b->getPosition() != m.pb) { m.pa = m.a->getPosition(); m.pb = m.b->getPosition(); m.frame = now; }
        const int apart = m.walking ? std::max(m.a->getDistance(m.spot), m.b->getDistance(m.spot)) : m.a->getDistance(m.b);
        if (apart < m.nearest - 4) { m.nearest = apart; m.nearFrame = now; }
        // 가까워진 것만 보고 합치면 좁은 길 안에서 또 멈춘다. 둘 다 그 자리에 온 뒤에 합친다
        if (m.walking && m.a->getDistance(m.spot) < 48 && m.b->getDistance(m.spot) < 48) {
            m.a->useTech(m.whole == UnitTypes::Protoss_Archon ? TechTypes::Archon_Warp : TechTypes::Dark_Archon_Meld, m.b);
            m.walking = false;
            m.frame = m.nearFrame = now;
            m.nearest = 1 << 30;
        } else if (now - m.frame >= 24 || now - m.nearFrame >= 96) {
            m.spot = openSpot(m.a, m.b, m.a->getPosition(), m.tries++);      // 또 막히면 다음에는 다른 자리로
            // 겹쳐 서 있는 아콘은 비키게 한다. 소환이 끝나야 움직일 수 있다
            for (auto u : myUnits())
                if (isMerge(u->getType()) && summoned_.count(u->getID()) && std::min(u->getDistance(m.a), u->getDistance(m.b)) < 48) u->move(openSpot(u, u, u->getPosition(), 4 + m.tries));
            m.a->move(m.spot);
            m.b->move(m.spot);
            m.walking = true;
            m.frame = m.nearFrame = now;
            m.nearest = 1 << 30;
        }
        ++i;
    }
}

// 합칠 수 있는 템플러의 수. now=false 면 만드는 중인 것까지
int BuildExecutor::partsLeft(UnitType whole, bool now) const {
    const UnitType part = partOf(whole);
    int n = 0;
    for (auto u : myUnits()) {
        if (u->getType() == part && u->isCompleted() && !merging_.count(u->getID())) ++n;
        if (!now && u->getType().isBuilding()) for (auto q : u->getTrainingQueue()) n += q == part;
    }
    return n;
}

// 템플러 둘을 합친다. 가장 가까운 한 쌍을 고른다
bool BuildExecutor::tryMerge(UnitType whole, std::string& why) {
    if (partsLeft(whole, true) < 2) {
        const UnitType part = partOf(whole);
        bool coming = partsLeft(whole, false) >= 2;
        for (auto& r : requests_) if (r.state == "queued" && typeOf(r.action) == part) coming = true;
        why = coming ? std::string(part.c_str()) + " not complete" : std::string("fatal:requires 2 ") + part.c_str();
        return false;
    }
    std::vector<Unit> free;
    for (auto u : myUnits()) if (u->getType() == partOf(whole) && u->isCompleted() && !merging_.count(u->getID())) free.push_back(u);
    Unit a = nullptr, b = nullptr;
    int best = 1 << 30;
    for (size_t i = 0; i < free.size(); ++i)
        for (size_t j = i + 1; j < free.size(); ++j)
            if (free[i]->getDistance(free[j]) < best) { best = free[i]->getDistance(free[j]); a = free[i]; b = free[j]; }
    if (!a->useTech(whole == UnitTypes::Protoss_Archon ? TechTypes::Archon_Warp : TechTypes::Dark_Archon_Meld, b)) {
        why = "merge refused: " + std::string(Broodwar->getLastError().c_str());
        ++pending_.retries;
        return false;
    }
    merging_.insert(a->getID());
    merging_.insert(b->getID());
    merges_.push_back({a, b, whole, Broodwar->getFrameCount(), a->getPosition(), b->getPosition(), a->getPosition(), 0, false, 1 << 30, Broodwar->getFrameCount()});
    return true;
}

bool BuildExecutor::tryExecute(int action, std::string& why) {
    Player me = Broodwar->self();
    const bool probe = probing();
    if (endsOnFailure() && pending_.never.empty()) {
        std::string never = impossible(action);
        if (!never.empty() && !probe) { why = "fatal:" + never; return false; }
        if (!never.empty()) { pending_.never = never; pending_.neverFrame = Broodwar->getFrameCount(); }
    }
    if (upgradeOf(action) != UpgradeTypes::None) return tryUpgrade(upgradeOf(action), why);
    UnitType type = typeOf(action);
    if (type == UnitTypes::None) { why = "fatal:unknown action"; return false; }

    if (pending_.retries > kMaxBuildRetries && !probe) { why = "fatal:command refused repeatedly (last: " + lastWhy_ + ")"; return false; }
    if (isMerge(type)) return tryMerge(type, why);

    // 스타1은 건물 비용을 명령 때가 아니라 일꾼이 도착해 놓을 때 뺀다. 아직 놓이지 않은 건설 명령의 비용(미네랄·가스)을 예약해
    // 두지 않으면 같은 돈으로 두 번 명령하게 된다 (2026-11-08 실게임: 게이트 2개 명령에 1개만 지어짐).
    int reserved = 0, reservedGas = 0;
    for (auto& w : watches_) { reserved += w.type.mineralPrice(); reservedGas += w.type.gasPrice(); }
    if (me->minerals() - reserved - reserveMinerals_ < type.mineralPrice()) { why = "minerals"; return false; }
    if (type.gasPrice() > 0) {
        if (countAll(UnitTypes::Protoss_Assimilator) == 0 && !pendingOf(UnitTypes::Protoss_Assimilator)) {
            why = "fatal:needs gas (no assimilator)"; return false;
        }
        if (me->gas() - reservedGas - reserveGas_ < type.gasPrice()) { why = "gas"; return false; }
    }
    // 검증 모드: 변화가 멎은 뒤에는 선행 건물과 전력 검사를 건너뛰고 게임에 직접 시도한다. 이 코드가 규칙을 잘못 알고 있어도 드러나게.
    // 인구는 건너뛰지 않는다. 다른 유닛을 만드는 중에는 게임이 생산 줄에 받아 주기도 해서 "실행됨"으로 잘못 보인다. 게임의 인구 값이 늘기를 기다린다
    const bool settled = probe && Broodwar->getFrameCount() - std::max(lastChangeFrame_, pending_.sinceFrame) > 100;
    if (type.supplyRequired() > 0 && !canAffordSupply(type)) {
        // 짓고 있는(명령만 내린 것 포함) 파일런이 모두 완성돼도 모자라면 영원히 불가능 → 즉시 실패
        int pylonsComing = countAll(UnitTypes::Protoss_Pylon) - countCompleted(UnitTypes::Protoss_Pylon);
        for (auto& w : watches_) if (w.type == UnitTypes::Protoss_Pylon) ++pylonsComing;
        // 라이브: 큐에서 차례를 기다리는 파일런 요청도 '오고 있는 것'이다. 안 세면 계획이 뒤에 둔 파일런 때문에 앞 유닛이 즉시 실패한다 (2026-11-08)
        for (auto& r : requests_) if (r.state == "queued" && r.action == 1) ++pylonsComing;
        int futureTotal = std::min(400, me->supplyTotal() + 16 * pylonsComing);  // BW 2배 단위, 최대 200
        int used = supplyInUse();
        if (me->supplyTotal() >= 400) { why = "fatal:supply maxed (200)"; return false; }  // 파일런으로 해결되지 않는다
        // 시뮬레이터에서는 impossible() 이 판정한다(넥서스 인구 포함)
        if (used + type.supplyRequired() > futureTotal && !endsOnFailure()) { why = "fatal:supply impossible (need pylon)"; return false; }
        why = "supply";
        return false;
    }
    // 선행 건물 (BWAPI requiredUnits). 짓는 중이거나 명령된 것이 있으면 기다리고, 아무것도 없으면 즉시 실패
    for (auto& kv : type.requiredUnits()) {
        UnitType req = kv.first;
        if (settled) break;
        if (req == UnitTypes::Protoss_Nexus || req == UnitTypes::Protoss_Probe || req == UnitTypes::Protoss_Pylon) continue;
        if (countCompleted(req) >= 1) continue;
        bool queuedAhead = false;
        for (auto& r : requests_) if (r.state == "queued" && typeOf(r.action) == req) queuedAhead = true;
        if (countAll(req) >= 1 || pendingOf(req) || queuedAhead) { why = std::string(req.c_str()) + " not complete"; return false; }
        why = std::string("fatal:requires ") + req.c_str();
        return false;
    }
    if (type.requiresPsi() && countCompleted(UnitTypes::Protoss_Pylon) == 0 && !settled) {
        why = (countAll(UnitTypes::Protoss_Pylon) || pendingOf(UnitTypes::Protoss_Pylon)) ? "pylon not complete" : "fatal:no pylon";
        return false;
    }

    if (!type.isBuilding()) {
        Unit producer = nullptr;
        if (type == UnitTypes::Protoss_Probe) {
            // 완성된 넥서스 중 큐가 가장 짧은 곳 (멀티가 있으면 큐를 같이 쓴다). 같으면 일꾼이 필요한 기지(2배수 미만 → 3배수 미만)
            // 의 넥서스: 새 일꾼이 걸어서 옮겨 가지 않게
            std::vector<BaseLoad> loads = baseLoads(true);
            auto tierOf = [&](Unit d) { for (auto& b : loads) if (b.depot == d) return b.patches > 0 ? loadTier(b) : 3; return 3; };
            int bestQ = 1 << 30, bestT = 9;
            for (auto u : myUnits()) {
                if (u->getType() != UnitTypes::Protoss_Nexus || !u->isCompleted()) continue;
                int q = static_cast<int>(u->getTrainingQueue().size()), tr = tierOf(u);
                if (q < bestQ || (q == bestQ && tr < bestT)) { bestQ = q; bestT = tr; producer = u; }
            }
            if (!producer) { why = "fatal:no nexus"; return false; }
            if (producer->getTrainingQueue().size() >= 5) { why = "nexus queue full"; return false; }
        } else {
            bool waitGate = false;
            const UnitType maker = type.whatBuilds().first;
            const std::string name = maker == UnitTypes::Protoss_Gateway ? "gateway" : maker.c_str();
            producer = pickProducer(maker, &waitGate);
            if (!producer) {
                bool unpowered = false;
                for (auto u : myUnits()) if (u->getType() == maker && u->isCompleted() && !u->isPowered()) unpowered = true;
                int pylonsComing = countAll(UnitTypes::Protoss_Pylon) - countCompleted(UnitTypes::Protoss_Pylon);
                for (auto& w : watches_) if (w.type == UnitTypes::Protoss_Pylon) ++pylonsComing;
                if (!waitGate && unpowered && pylonsComing == 0) { why = "fatal:" + name + " unpowered (need pylon)"; return false; }
                why = (waitGate || countAll(maker)) ? name + " not complete" : "fatal:no " + name;
                return false;
            }
            // 큐(5칸)가 차 있으면 기다린다. OpenBW 의 train() 은 찬 큐에도 true 를 돌려주고 게임이 명령을 버려,
            // 질럿 하나가 사라지고 에피소드가 끝나지 않았다 (2026-12-22)
            if (producer->getTrainingQueue().size() >= 5) { why = name + " queue full"; return false; }
        }
        if (!producer->train(type)) { why = "train refused: " + std::string(Broodwar->getLastError().c_str()); ++pending_.retries; return false; }
        issuedSupply_ += type.supplyRequired();
        return true;
    }

    // 건물
    TilePosition anchor;
    if (type == UnitTypes::Protoss_Pylon) {
        if (!mainNexus_) { why = "fatal:no nexus"; return false; }
        TilePosition nt = mainNexus_->getTilePosition();
        int dx = enemyStart_.x > nt.x ? 1 : (enemyStart_.x < nt.x ? -1 : 0);
        int dy = enemyStart_.y > nt.y ? 1 : (enemyStart_.y < nt.y ? -1 : 0);
        int dist = countAll(UnitTypes::Protoss_Pylon) == 0 ? 5 : 7;  // SC2 봇: 첫 파일런 3, 이후 5~7 (SC1 타일 단위로 조정)
        anchor = TilePosition(nt.x + dx * dist, nt.y + dy * dist);
    } else if (type == UnitTypes::Protoss_Nexus) {
        anchor = findExpansion();
        if (!anchor.isValid()) { why = "fatal:no expansion site"; return false; }
    } else if (type == UnitTypes::Protoss_Assimilator) {
        Unit target = freeGeyser();
        if (!target && geyserComing()) { why = "Protoss_Nexus not complete"; return false; }
        if (!target) { why = "fatal:no free geyser"; return false; }
        anchor = target->getInitialTilePosition();
    } else {
        Unit pylon = nullptr;
        for (auto u : myUnits()) if (u->getType() == UnitTypes::Protoss_Pylon && u->isCompleted()) { pylon = u; break; }
        if (!pylon && !settled) { why = "pylon not complete"; return false; }
        anchor = pylon ? pylon->getTilePosition() : mainNexus_->getTilePosition();
    }
    Unit builder = nullptr;
    TilePosition tile;
    int before = countAll(type);
    int frameNow = Broodwar->getFrameCount();
    auto cool = placeFailFrame_.find(type.getID());
    if (cool != placeFailFrame_.end() && frameNow - cool->second < (settled ? 240 : 24)) { why = "no build tile (cooldown)"; return false; }
    if (!issueBuild(type, anchor, builder, tile, why)) {
        if (why == "no build tile" || settled) placeFailFrame_[type.getID()] = frameNow;
        if (why == "no build tile" && type.requiresPsi()) {
            // 전력 범위 안에 자리가 없다: 오고 있는 파일런이 없으면 기다려도 안 풀린다 → 파일런 필요를 바로 알린다
            int coming = countAll(UnitTypes::Protoss_Pylon) - countCompleted(UnitTypes::Protoss_Pylon);
            for (auto& w : watches_) if (w.type == UnitTypes::Protoss_Pylon) ++coming;
            for (auto& r : requests_) if (r.state == "queued" && r.action == 1) ++coming;
            if (coming == 0 && !endsOnFailure()) { why = "fatal:no powered space (need pylon)"; return false; }
        }
        if (why != "scouting expansion site" && why != "waiting expansion site clear" && why != "site blocked by a unit") ++pending_.retries;  // 정찰·비킴 대기는 실패로 세지 않는다
        return false;
    }
    // 명령 실행 시각은 build()를 내린 지금이다. SC2 로그도 명령 시점에 기록했다.
    // 건물이 실제로 놓이는지는 BuildWatch가 다음 프레임부터 확인하고, 응답은 지금 보낸다
    BuildWatch w;
    w.builder = builder;
    w.type = type;
    w.anchor = anchor;
    w.tile = tile;
    w.issuedFrame = Broodwar->getFrameCount();
    w.expectedCount = before;
    w.from = w.area = builder->getPosition();
    w.movedFrame = w.areaFrame = w.issuedFrame;
    watches_.push_back(w);
    return true;
}

// 일꾼을 고르고 자리를 찾아 build()를 내린다. 실패하면 why에 이유.
bool BuildExecutor::issueBuild(UnitType type, TilePosition anchor, Unit& builderOut, TilePosition& tileOut, std::string& why,
                               const std::vector<int>* exclude) {
    Unit builder = pickBuilder(anchor, exclude);
    if (!builder) { why = "no free worker"; return false; }
    TilePosition tile = TilePositions::Invalid;
    const bool site = rules_.site && type != UnitTypes::Protoss_Assimilator && type != UnitTypes::Protoss_Nexus;
    if (type == UnitTypes::Protoss_Assimilator) tile = anchor;
    else if (site) {
        tile = siteTile(type);
        if (tile.isValid()) builder = pickBuilder(TilePosition(tile.x + type.tileWidth() / 2, tile.y + type.tileHeight() / 2), exclude);
    }
    else if (type == UnitTypes::Protoss_Nexus) {
        // 앞마당 자리(점수 최적)에 정확히 짓는다. 안 되면 미탐사면 정찰, 아니면 비키기를 기다린다(둘 다 실패로 안 셈).
        // 예전엔 ±3칸에서 '처음 찾은' 자리로 바꿔 왼쪽 위로 치우쳤다 (2026-11-08: (94,39) 대신 (91,39)).
        // ±3칸 대체 자리는 '다 보이는데 움직이지 않는 것(건물 등)이 480프레임 넘게 막을 때'만 쓴다.
        // 정찰 중·유닛이 서 있을 때는 대체 타이머를 세지 않는다 (2026-11-08 밤: 적 공격으로 정찰 프로브가 죽어 정찰이 길어지자
        // 타이머가 차서, 아직 덜 보인 (94,39) 대신 이미 보이던 (92,39)·(93,39) 로 바뀌었다. 사용자 확인: (94,39) 가 맞다)
        bool unexplored = false;
        for (int y = anchor.y; y < anchor.y + 3; ++y)
            for (int x = anchor.x; x < anchor.x + 4; ++x)
                if (!Broodwar->isExplored(x, y)) unexplored = true;
        // 자리를 보러 간 일꾼이 그대로 짓는다. 부를 때마다 가장 가까운 일꾼을 새로 고르면 여럿이 가서 서로 막는다 (2026-12-23: P1 의 셋째 기지가 1200프레임 늦었다)
        Unit s = scout_;
        if (s && s->exists() && scoutAnchor_ == anchor && !s->isConstructing() && !s->isCarryingMinerals()
            && !(exclude && std::find(exclude->begin(), exclude->end(), s->getID()) != exclude->end())) builder = s;
        scout_ = builder;
        scoutAnchor_ = anchor;
        if (!unexplored && Broodwar->canBuildHere(anchor, type, builder, true)) tile = anchor;
        else if (unexplored) {
            nexusWaitSince_ = -1;
            builder->move(Position(anchor.x * 32 + 64, anchor.y * 32 + 48));
            // 다른 건물처럼 값을 예약하고 일꾼이 가는 동안 다음 명령을 받는다. 보이면 checkBuildWatches 가 짓게 한다
            if (rules_.away) { builderOut = builder; tileOut = anchor; return true; }
            why = "scouting expansion site";
            return false;
        } else {
            int now = Broodwar->getFrameCount();
            // 자리 위의 지상 유닛(건설 일꾼 제외). 자기 유닛이면 본진 쪽으로 비키게 한다
            bool mobile = false;
            Position lt(anchor), rb(Position(anchor) + Position(4 * 32 - 1, 3 * 32 - 1));
            for (auto u : Broodwar->getUnitsInRectangle(lt, rb)) {
                if (u == builder || u->isFlying() || u->getType().isBuilding() || u->getType().isNeutral()) continue;
                mobile = true;
                if (u->getPlayer() == Broodwar->self() && !u->isConstructing() && !u->isMoving() && !isBuilder(u) && mainNexus_)
                    u->move(mainNexus_->getPosition());
            }
            if (mobile) nexusWaitSince_ = -1;
            else if (nexusWaitSince_ < 0 || nexusWaitAnchor_ != anchor) { nexusWaitSince_ = now; nexusWaitAnchor_ = anchor; }
            if (!mobile && now - nexusWaitSince_ > 480) {
                int bestD = 1 << 30;
                for (int dy = -3; dy <= 3; ++dy)
                    for (int dx = -3; dx <= 3; ++dx) {
                        TilePosition t2(anchor.x + dx, anchor.y + dy);
                        int d = dx * dx + dy * dy;
                        if (d < bestD && t2.isValid() && Broodwar->canBuildHere(t2, type, builder, true)) { bestD = d; tile = t2; }
                    }
            }
            if (!tile.isValid()) {
                builder->move(Position(anchor.x * 32 + 64, anchor.y * 32 + 48));
                why = "waiting expansion site clear";
                return false;
            }
        }
        nexusWaitSince_ = -1;
    }
    else {
        // 기준점 후보: 요청된 앵커, 그리고 모든 완성 파일런(앵커에서 가까운 순). 엄격(2칸 통로) → 완화(1칸) → 무검사
        std::vector<TilePosition> anchors{anchor};
        std::vector<Unit> pylons;
        for (auto u : myUnits()) if (u->getType() == UnitTypes::Protoss_Pylon && u->isCompleted()) pylons.push_back(u);
        std::sort(pylons.begin(), pylons.end(), [&](Unit a, Unit b) { return a->getDistance(Position(anchor)) < b->getDistance(Position(anchor)); });
        for (auto u : pylons) anchors.push_back(u->getTilePosition());
        for (int mode = 0; mode < 3 && !tile.isValid(); ++mode) {
            for (auto& a : anchors) {
                tile = findBuildTile(type, a, mode == 0 ? 12 : 16, builder, mode);
                if (tile.isValid()) break;
            }
            if (tile.isValid() && mode > 0) Broodwar->printf("warning: %s placed with %s path check", type.c_str(), mode == 1 ? "relaxed" : "no");
        }
    }
    if (tile == TilePositions::Invalid) { why = "no build tile"; return false; }
    if (!builder->build(type, tile)) {
        why = "build refused: " + std::string(Broodwar->getLastError().c_str());
        // 지나가던 유닛이 막았으면 비키기를 기다린다. 오래 서 있으면(다 나온 질럿) 다른 자리로 간다
        if (site && Broodwar->getLastError() == Errors::Unbuildable_Location && ++siteBlocked_[tile.x * 10000 + tile.y] < 48) { why = "site blocked by a unit"; return false; }
        // 검증 모드에서 선행 건물이 없어 거부된 것은 자리 탓이 아니다
        bool tileFault = !probing() || Broodwar->getLastError() == Errors::Unbuildable_Location;
        if (tileFault && type != UnitTypes::Protoss_Assimilator && type != UnitTypes::Protoss_Nexus) badTiles_.insert(tile.x * 10000 + tile.y);
        return false;
    }
    builderOut = builder;
    tileOut = tile;
    return true;
}

bool BuildExecutor::isBuilder(Unit u) const {
    for (auto& w : watches_) if (w.builder == u) return true;
    return false;
}

// 내려진 건설 명령이 건물로 이어졌는지 본다. 막혔으면(일꾼이 놀고 건물이 없음) 다시 내린다.
void BuildExecutor::checkBuildWatches() {
    int now = Broodwar->getFrameCount();
    for (size_t i = 0; i < watches_.size();) {
        BuildWatch& w = watches_[i];
        // 놓였는지: 명령한 자리에 그 유형 건물이 생겼는가. 예전엔 '유형 수가 늘었나'로 봐서, 같은 유형을 여러 개 명령하면
        // 첫 건물 하나에 감시가 전부 풀렸다 (2026-11-08: 파일런 3개 중 1개 놓이자 예약 300이 풀리고 예비 해제 오탐)
        bool placed = false;
        if (w.tile.isValid()) {
            for (auto u : Broodwar->getUnitsOnTile(w.tile.x, w.tile.y))
                if (u->getType() == w.type && u->getPlayer() == Broodwar->self()) placed = true;
        } else {
            int sameBefore = 0;  // 이 감시보다 먼저 만든 같은 유형 감시 수
            for (size_t k = 0; k < i; ++k) if (watches_[k].type == w.type) ++sameBefore;
            placed = countAll(w.type) > w.expectedCount + sameBefore;
        }
        if (placed) {
            if (Request* r = findRequest(w.requestId)) { r->state = "done"; r->doneFrame = now; }
            if (w.type.isResourceDepot()) nexusWaitSince_ = -1;
            watches_.erase(watches_.begin() + static_cast<long>(i));
            continue;
        }
        // 아직 못 본 멀티 자리로 가던 일꾼: 자리가 보이면 그때 짓는 명령을 준다
        if (rules_.away && w.type.isResourceDepot() && w.builder && w.builder->exists() && !w.builder->isConstructing()
            && Broodwar->canBuildHere(w.tile, w.type, w.builder, true) && w.builder->getLastCommandFrame() + 8 <= now) w.builder->build(w.type, w.tile);
        bool stuck = !w.builder || !w.builder->exists() || (w.builder->isIdle() && now - w.issuedFrame > Broodwar->getLatencyFrames() + 8);
        // 덩이 사이의 틈에서 캐던 일꾼은 건설 명령을 받고도 빠져나오지 못할 때가 있다. 예전엔 600프레임을 그냥 보냈다 (2026-12-23)
        if (w.builder && w.builder->getPosition().getDistance(w.from) > 4) { w.from = w.builder->getPosition(); w.movedFrame = now; }
        if (w.builder && w.builder->getPosition().getDistance(w.area) > kPacingRange) { w.area = w.builder->getPosition(); w.areaFrame = now; }
        const int far = w.builder && w.tile.isValid() ? w.builder->getDistance(Position(w.tile)) : 0;
        bool jammed = (now - w.movedFrame >= kJammedFrames && far > 96) || (now - w.areaFrame >= kPacingFrames && far > 48);
        int confirm = w.type.isResourceDepot() ? kBuildConfirmFrames * 3 : kBuildConfirmFrames;
        if ((stuck || jammed || now - w.issuedFrame > confirm) && now - w.issuedFrame >= kReissueInterval) {
            if (++w.retries > kMaxBuildRetries) {
                Broodwar->printf("build %s abandoned after %d retries", w.type.c_str(), w.retries);
                abandoned_.push_back(w.type.c_str());
                if (Request* r = findRequest(w.requestId)) { r->state = "failed"; r->reason = "abandoned after " + std::to_string(w.retries) + " retries"; r->doneFrame = now; }
                if (w.type.isResourceDepot()) nexusWaitSince_ = -1;
                watches_.erase(watches_.begin() + static_cast<long>(i));
                continue;
            }
            // 이 프로브는 못 갔다(갇혔거나 다른 일): 다음엔 다른 프로브를 고른다. 모두 실패했으면 목록을 비우고 다시 돈다
            if (w.builder && std::find(w.tried.begin(), w.tried.end(), w.builder->getID()) == w.tried.end()) w.tried.push_back(w.builder->getID());
            Unit b = nullptr;
            TilePosition tile;
            std::string why;
            // 다시 고를 때 자기 자리를 겹침으로 치지 않도록 잠시 비운다
            TilePosition oldTile = w.tile;
            w.tile = TilePositions::Invalid;
            bool ok = issueBuild(w.type, w.anchor, b, tile, why, &w.tried);
            if (!ok && why == "no free worker" && !w.tried.empty()) { w.tried.clear(); ok = issueBuild(w.type, w.anchor, b, tile, why); }
            if (ok) {
                // 갇힌 일꾼은 캐던 덩이로 돌려보낸다. 그냥 두면 나중에 풀려나 같은 건물을 하나 더 지을 수 있다
                auto own = jammed && b != w.builder ? workerPatch_.find(w.builder->getID()) : workerPatch_.end();
                if (own != workerPatch_.end() && own->second) w.builder->gather(own->second);
                w.builder = b;
                w.tile = tile;
                w.issuedFrame = now;
                w.from = w.area = b->getPosition();
                w.movedFrame = w.areaFrame = now;
            }
            else {
                // 실패해도 다음 시도는 kReissueInterval 뒤 (예전엔 매 프레임 다시 시도해 200프레임 만에 '201회'로 포기했다, 2026-11-08 밤)
                w.issuedFrame = now;
                w.tile = oldTile;
                if (why == "scouting expansion site" || why == "waiting expansion site clear") --w.retries;  // 대기는 실패가 아니다
                if (now % 240 == 0 || w.retries % 20 == 0) Broodwar->printf("re-issue %s failed: %s", w.type.c_str(), why.c_str());
            }
        }
        ++i;
    }
}
