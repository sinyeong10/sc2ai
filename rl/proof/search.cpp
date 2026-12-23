// 최고 기록보다 빠를 수 있는 명령열이 남아 있는지 찾는다. 규칙과 근거는 docs/스타1-최적증명.md 에 있다.
//
// 돌려 본 판의 모든 앞부분은 정확한 상태를 안다(기준점). 그 뒤는 실제보다 늦지 않은 시각(하한)으로만 계산한다.
// 하한이 최고 기록보다 늦으면 그 앞부분으로 시작하는 명령열은 전부 버린다. 남은 것은 하나씩 출력해 실제로 돌리게 한다.
//   search find  < 입력 : 돌려 볼 명령열을 "L 명령열 그 명령열의 하한 그 앞부분의 하한" 으로 출력. 하나도 없으면 증명이 끝난 것이다
//                          입력에 "P 앞부분" 줄이 있으면 그 앞부분으로 시작하는 명령열만 본다(게임 중간의 상태에서 하는 증명)
//   search audit < 입력 : 기록된 판마다 하한이 실제 시각보다 늦은 곳이 있는지 센다. 하나라도 있으면 하한이 틀린 것이다
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <map>
#include <numeric>
#include <set>
#include <string>
#include <unordered_map>
#include <vector>
using namespace std;

const int H = 9000, INF = 1 << 28, LAT = 3, CLASSES = 9, CHAIN = 70, UNKNOWN = 8;
struct Rect { int x0, y0, x1, y1; };
struct Event { int f, order, target, carry, x, y; };
struct Worker { int done, own; vector<Event> ev; };
struct Game { string seq; int end; vector<int> t, minerals, gas; vector<pair<int, int>> built; vector<Worker> workers; };

double V, ACC;
Rect nexus_, refinery_, patch_[UNKNOWN];
int buildTime[8], trainTime[8], resetPhase;
const int COST[8] = {50, 100, 150, 100, 0, 100, 200, 125};
int Z, D, thr, maxWorkers, maxPylons, maxGates;
vector<Game> games;
unordered_map<string, pair<int, int>> anchors;  // 앞부분 -> (판, 길이)
set<string> dead, played;

// ---- 엔진 규칙에서 나온 최소 시간 ----
double gap(Rect a, Rect b) {
    return hypot(max({a.x0 - b.x1, b.x0 - a.x1, 0}), max({a.y0 - b.y1, b.y0 - a.y1, 0}));
}
const double MARGIN = 2;      // 경유점에 내려앉는 걸음은 근사 거리로 재서 조금 길 수 있다
int fastLeg(double d) { d -= MARGIN; return d <= 0 ? 1 : max(1, (int)ceil(d / V - 1e-9)); }
int restLeg(double d) {       // 멈춰 있다가 출발
    d -= MARGIN;
    double x = 0, v = 0;
    int n = 0;
    while (x < d - 1e-9) { v = min(V, v + ACC); x += v; ++n; }
    return max(1, n);
}
int nextReset(int t) { int r = t + 1; while (r % 150 != resetPhase) ++r; return r; }
// 명령이 s 에 처음 처리되고 m 프레임 뒤에 조건이 갖춰질 때, 엔진이 그것을 알아채는 가장 이른 프레임. 9프레임마다 보고, 150프레임마다 어긋난다
int check(int s, int m) {
    int grid = s + 9 * ((m + 8) / 9), r = nextReset(s);
    if (grid < r) return grid;
    int x = max(r, s + m);
    return (x - r) % 9 == 8 ? x + 1 : x;
}
int checkFrom(int s, int m) { int b = INF; for (int i = 0; i < 10; ++i) b = min(b, check(s + i, m)); return b; }  // s 이후 아무 때나 시작해도
bool resetIn(int a, int b) { return nextReset(a) <= b; }
int mineAndReturn(int exec, double back) { return checkFrom(checkFrom(exec, 75) + 1, restLeg(back)); }
double nearest;               // 넥서스에서 가장 가까운 덩이까지의 거리
// t 에 내려놓고 빨라야 w 에 덩이에 닿을 때의 다음 반납. 재설정과 겹치면 다른 덩이를 캘 수 있으므로 가장 가까운 덩이로 친다
int roundTrip(int t, int w, double back) {
    int b = INF;
    for (int j = 0; j < 20; ++j) b = min(b, mineAndReturn(w + j + 1, resetIn(t, w + j + 3) ? min(back, nearest) : back));
    return b;
}

double dist_[CLASSES];
vector<int> nextLoad[CLASSES], firstLoad;
vector<short> chain[CLASSES];
void buildTables() {
    for (int c = 0; c < UNKNOWN; ++c) dist_[c] = gap(patch_[c], nexus_);
    nearest = dist_[UNKNOWN] = *min_element(dist_, dist_ + UNKNOWN);
    vector<int> near_(H + 500), own(H + 500);      // 캐기 시작하는 프레임마다의 반납. 일꾼마다 다시 세지 않게 미리 만든다
    for (int e = 0; e < H + 500; ++e) near_[e] = mineAndReturn(e, nearest);
    for (int c = 0; c < UNKNOWN; ++c) {
        nextLoad[c].assign(H + 400, INF);
        for (int e = 0; e < H + 500; ++e) own[e] = mineAndReturn(e, dist_[c]);
        for (int t = H; t >= 0; --t) {
            const int w = check(t + 1, fastLeg(dist_[c])), r = nextReset(t);
            nextLoad[c][t] = nextLoad[c][t + 1];
            for (int j = 0; j < 20; ++j) nextLoad[c][t] = min(nextLoad[c][t], (r <= w + j + 3 ? near_ : own)[w + j + 1]);   // roundTrip 과 같다
        }
    }
    nextLoad[UNKNOWN].assign(H + 400, INF);
    firstLoad.assign(H + 400, INF);
    for (int t = 0; t <= H; ++t) for (int c = 0; c < UNKNOWN; ++c) nextLoad[UNKNOWN][t] = min(nextLoad[UNKNOWN][t], nextLoad[c][t]);
    for (int t = H; t >= 0; --t) firstLoad[t] = min(firstLoad[t + 1], mineAndReturn(t + 1 + restLeg(nearest - 20) + 1, nearest));
    for (int c = 0; c < CLASSES; ++c) {
        chain[c].assign((size_t)(H + 1) * CHAIN, 32000);
        for (int e = 0; e <= H; ++e) for (int i = 0, t = e; i < CHAIN && t <= H; ++i, t = nextLoad[c][t]) chain[c][(size_t)e * CHAIN + i] = (short)t;
    }
}
int count(int c, int e, int t) {
    if (e > t) return 0;
    const short* p = &chain[c][(size_t)e * CHAIN];
    return (int)(upper_bound(p, p + CHAIN, (short)min(t, 31999)) - p);
}

// ---- 상태 ----
struct State {
    int t = -1, base = 0, loads = 0, gasLoads = 0, spent = 0, gasSpent = 0, credit = 0, used = 4, z = 0, d = 0, end = 0;
    int nw = 0, cls[30], e[30], gasWorkers = 0, commands = 0;   // 미네랄 일꾼과 다음 반납
    int nexusFree = -INF, births[8], nb = 0;                    // 넥서스 줄
    int np = 0, pylon[6], ng = 0, gate[8], busy[8], core = -1, ref = -1;
    bool refExact = false;
    const Game* g = nullptr; int k = 0;                         // 기준점
};
int gasGap() { return 38; }                                     // 안에 한 기씩, 37프레임 + 드나듦
int gasFirst() { return LAT + 2 + 37 + 1 + checkFrom(0, fastLeg(gap(refinery_, nexus_))) % 1000; }
int gasFirst_;
int gasAt(const State& s, int t) {
    if (s.ref < 0) return 0;
    int f = s.ref + gasFirst_, rule = t < f ? 0 : 1 + (t - f) / gasGap();
    return min(rule, s.gasLoads + 4 + max(0, t - s.base) / gasGap());
}
int loadsAt(const State& s, int t, int gasNeed) {
    int n = s.loads, cut = INF, a[30];
    for (int i = 0; i < s.nw; ++i) n += a[i] = count(s.cls[i], s.e[i], t);
    if (s.ref >= 0 && s.refExact) cut = s.ref;
    if (gasNeed > 0) cut = min(cut, t - gasFirst_ - gasGap() * (max(1, gasNeed - s.gasLoads) - 1));  // 이만큼 모였다면 늦어도 그때는 가스 일꾼이 빠졌다
    int leave = 3 - s.gasWorkers;
    if (cut < t && leave > 0 && s.nw >= leave) {   // 빠지는 세 기는 들고 있던 것만 더 낸다. 가장 덜 버는 세 기로 친다
        for (int i = 0; i < s.nw; ++i) a[i] -= count(s.cls[i], s.e[i], max(cut, s.base));
        partial_sort(a, a + leave, a + s.nw);
        for (int i = 0; i < leave; ++i) n -= max(0, a[i] - 1);
    }
    return n;
}
bool rich(const State& s, int t, int m, int g) {
    if (g > 0 && gasAt(s, t) * 8 - s.gasSpent < g) return false;
    return 50 + 8 * (loadsAt(s, t, g > 0 ? (s.gasSpent + g + 7) / 8 : 0) + s.credit) - s.spent >= m;
}
int when(const State& s, int t, int m, int g) {
    if (rich(s, t, m, g)) return t;
    int lo = t, step = 32, hi = t + step;
    while (!rich(s, hi, m, g)) { lo = hi; step *= 2; hi += step; if (hi > H) return INF; }
    while (hi - lo > 1) { int c = (lo + hi) / 2; (rich(s, c, m, g) ? hi : lo) = c; }
    return hi;
}
void addWorker(State& s, int c, int e) { if (s.nw < 30) { s.cls[s.nw] = c; s.e[s.nw++] = min(e, H); } }
int birth(State& s, int t) { s.nexusFree = max(t + LAT, s.nexusFree + 1) + trainTime[0]; return s.nexusFree; }
void train(State& s, int t, int a) {
    int b = 0, best = INF;
    for (int i = 0; i < s.ng; ++i) { int at = max({s.gate[i], t + LAT, s.busy[i] + 1}); if (at < best) best = at, b = i; }
    s.busy[b] = best + trainTime[a];
    s.end = max(s.end, s.busy[b]);
    (a == 3 ? s.z : s.d)++;
}
int placedAt(int t) { return t + LAT + 2; }  // 명령이 닿고, 멈추고, 놓는 데 적어도 한 프레임씩

// 배정된 덩이가 own 인 일꾼이 t 의 상태에서 다음 미네랄을 내려놓을 수 있는 가장 이른 프레임. 가스로 빠졌으면 INF
int nextFrom(const Worker& w, int t) {
    int i = -1;
    while (i + 1 < (int)w.ev.size() && w.ev[i + 1].f <= t) ++i;
    const double own = w.own >= 0 ? dist_[w.own] : dist_[UNKNOWN];
    if (i < 0) return mineAndReturn(t + 1, nearest);
    const Event& v = w.ev[i];
    auto at = [](const Event& q) { return Rect{q.x, q.y, q.x, q.y}; };
    if (v.carry == 2 || (v.order >= 81 && v.order <= 84)) return INF;
    if (v.carry == 1) {
        while (i > 0 && w.ev[i - 1].carry == 1) --i;
        return max(t + 1, checkFrom(w.ev[i].f + 1, restLeg(gap(at(w.ev[i]), nexus_))));
    }
    if (v.order == 87) {
        while (i > 0 && w.ev[i - 1].order == 87 && w.ev[i - 1].carry == 0) --i;
        return max(t + 1, mineAndReturn(w.ev[i].f, gap(at(w.ev[i]), nexus_)));
    }
    // 캐는 도중에 다른 명령을 받으면 하던 채취를 마저 끝내고 간다. 마지막 반납이나 가스 뒤로 캐기 시작한 적이 있으면 그것이 이어진 것으로 본다
    int resumed = INF;
    for (int j = i; j >= 0 && w.ev[j].carry == 0; --j) if (w.ev[j].order == 87) resumed = max(t + 1, mineAndReturn(w.ev[j].f, gap(at(w.ev[j]), nexus_)));
    if (v.order == 86) return min(resumed, mineAndReturn(max(v.f, t) + 1, gap(at(v), nexus_)));
    if (v.order == 85) {
        bool fresh = i > 0 && w.ev[i - 1].carry == 1;   // 방금 내려놓고 돌아선 순간이면 9프레임 격자를 안다
        double d = w.own >= 0 ? gap(at(v), patch_[w.own]) : 0;
        if (v.target >= 0) d = min(d, gap(at(v), patch_[v.target]));
        int arrive = fresh ? checkFrom(v.f + 1, fastLeg(d)) : v.f + fastLeg(d);
        return min(resumed, roundTrip(fresh ? v.f : -1000, max(arrive, t), fresh ? own : nearest));
    }
    return min(resumed, mineAndReturn(t + 1, nearest));
}

// 판 g 의 앞 k 명령까지가 실행된 뒤, 다음 명령이 나가기 전인 시각 at 의 정확한 상태
State exactState(const Game& g, int k, int at) {
    State s;
    s.t = k ? g.t[k - 1] : -1;
    s.base = at;
    s.commands = k;
    s.loads = (int)(upper_bound(g.minerals.begin(), g.minerals.end(), at) - g.minerals.begin());
    s.gasLoads = (int)(upper_bound(g.gas.begin(), g.gas.end(), at) - g.gas.begin());
    map<int, int> nth;
    int born = 0;
    for (auto& w : g.workers) if (w.done <= at) {
        ++born;
        int e = nextFrom(w, at);
        if (e >= INF) ++s.gasWorkers; else addWorker(s, w.own >= 0 ? w.own : UNKNOWN, max(e, at + 1));
    }
    vector<int> due;
    vector<pair<int, int>> units;
    for (int i = 0; i < k; ++i) {
        const int a = g.seq[i] - '0', t = g.t[i];
        s.spent += COST[a];
        if (a == 0) { due.push_back(birth(s, t)); ++s.used; continue; }
        if (a == 3 || a == 7) { s.used += 2; if (a == 7) s.gasSpent += 50; units.push_back({t, a}); continue; }
        int n = nth[a]++, placed = -1;
        for (auto& b : g.built) if (b.first == a && n-- == 0) placed = b.second;
        const bool known = placed >= 0 && placed <= at;
        const int done = (known ? placed : max(placedAt(t), at + 1)) + buildTime[a];
        if (a == 1) s.pylon[s.np++] = done;
        if (a == 2) { s.busy[s.ng] = -INF; s.gate[s.ng++] = done; }
        if (a == 5) { s.ref = done; s.refExact = known && done <= at; }
        if (a == 6) s.core = done;
        if (!known) ++s.credit;
    }
    for (auto& u : units) train(s, u.first, u.second);
    const int total = 4 + (int)due.size();
    for (int i = born; i < total; ++i) if (i >= 4) addWorker(s, UNKNOWN, firstLoad[min(H, max(due[i - 4], at + 1))]);
    s.nexusFree = due.empty() ? -INF : due.back();
    s.nb = 0;
    for (int d : due) if (d > at) { if (s.nb == 8) break; s.births[s.nb++] = d; }
    return s;
}
int capAt(const State& s, int t) { int c = 9; for (int i = 0; i < s.np; ++i) if (s.pylon[i] <= t) c += 8; return c; }
// 자원 말고 필요한 것이 갖춰지는 시각. 영영 안 되면 INF
int readyAt(const State& s, int a) {
    int t = s.t + 1;
    const int sup = a == 0 ? 1 : a == 3 || a == 7 ? 2 : 0;
    if (sup && s.used + sup > 9) {
        const int need = (s.used + sup - 9 + 7) / 8;
        if (need > s.np) return INF;
        int p[6]; copy(s.pylon, s.pylon + s.np, p); sort(p, p + s.np);
        t = max(t, p[need - 1]);
    }
    if (a == 0 && s.nb >= 5) t = max(t, s.births[s.nb - 5]);
    if (a == 2 || a == 6) { if (!s.np) return INF; t = max(t, *min_element(s.pylon, s.pylon + s.np)); }
    if (a == 3 || a == 6 || a == 7) { if (!s.ng) return INF; t = max(t, *min_element(s.gate, s.gate + s.ng)); }
    if (a == 7) { if (s.core < 0 || s.ref < 0) return INF; t = max(t, s.core); }
    if ((a == 5 && s.ref >= 0) || (a == 6 && s.core >= 0)) return INF;
    return t;
}
bool apply(State& s, int a, int t) {
    s.spent += COST[a];
    if (a == 7) s.gasSpent += 50;
    if (a == 0) {
        while (s.nb && s.births[0] <= t) { memmove(s.births, s.births + 1, sizeof(int) * --s.nb); }
        int d = birth(s, t);
        if (s.nb < 8) s.births[s.nb++] = d;
        addWorker(s, UNKNOWN, firstLoad[min(H, d)]);
        ++s.used;
    } else if (a == 3 || a == 7) { s.used += 2; train(s, t, a); }
    else {
        const int done = placedAt(t) + buildTime[a];
        ++s.credit;                                 // 건설하고 돌아온 일꾼은 9프레임 격자가 어긋난다. 많아야 한 번 더 낸다
        if (a == 1) s.pylon[s.np++] = done;
        if (a == 2) { s.busy[s.ng] = -INF; s.gate[s.ng++] = done; }
        if (a == 5) { s.ref = done; s.refExact = false; }
        if (a == 6) s.core = done;
    }
    s.t = t;
    ++s.commands;
    s.g = nullptr;
    return true;
}
bool step(const State& s, int a, State& n) {
    if (!s.g) {
        int t = readyAt(s, a);
        if (t >= INF) return false;
        t = when(s, t, COST[a], a == 7 ? 50 : 0);
        if (t >= thr) return false;
        n = s;
        return apply(n, a, t);
    }
    // 기준점: 다음 명령이 나가기 전까지는 무엇을 기다리든 게임이 똑같이 흐른다. 그동안은 정확한 값으로 판단한다
    const Game& g = *s.g;
    const int until = g.t[s.k];
    for (int t = s.t + 1; t <= until; ++t) {
        State x = exactState(g, s.k, t);
        int r = readyAt(x, a);
        if (r >= INF) return false;
        if (r > t) { if (r > until) break; t = r - 1; continue; }
        if (50 + 8 * x.loads - x.spent < COST[a] || (a == 7 && 8 * x.gasLoads - x.gasSpent < 50)) continue;
        n = x;
        return apply(n, a, t);
    }
    State x = exactState(g, s.k, until);
    int t = readyAt(x, a);
    if (t >= INF) return false;
    t = when(x, max(t, until + 1), COST[a], a == 7 ? 50 : 0);
    if (t >= thr) return false;
    n = x;
    return apply(n, a, t);
}
bool complete(const State& s) { return s.z >= Z && s.d >= D; }

// 남은 목표를 가장 유리하게 끝냈을 때의 완성 시각
int bound(const State& s) {
    const int lz = Z - s.z, ld = D - s.d;
    if (lz <= 0 && ld <= 0) return s.end;
    const int t = max(s.t + 1, s.base), unit = lz && ld ? min(trainTime[3], trainTime[7]) : trainTime[lz ? 3 : 7];
    int must = lz * 100 + ld * 125, floor_ = s.end;
    int core = s.core, ref = s.ref, py = INF, g0 = INF;
    for (int i = 0; i < s.np; ++i) py = min(py, s.pylon[i]);
    for (int i = 0; i < s.ng; ++i) g0 = min(g0, s.gate[i]);
    const int newPylon = placedAt(t) + buildTime[1];
    py = min(py, newPylon);
    const int newGate = placedAt(max(t, py)) + buildTime[2];
    State m = s;
    if (ld) {
        if (core < 0) { core = placedAt(max(t, min(g0, newGate))) + buildTime[6]; must += 200; }
        if (ref < 0) { ref = placedAt(t) + buildTime[5]; must += 100; m.ref = ref; m.refExact = false; ++m.credit; }
        floor_ = max(floor_, core + LAT + trainTime[7]);
        floor_ = max(floor_, when(m, t, -1000000, 50 * ld) + LAT + trainTime[7]);
    }
    if (floor_ >= thr) return floor_;
    int best = INF;
    const int noGate = s.ng ? 0 : 1;
    int next = m.nexusFree;
    for (int x = 0; x <= maxWorkers - (s.used - 4 - 2 * (s.z + s.d)); ++x) {
        if (x) {
            next = max(t + LAT, next + 1) + trainTime[0];
            const int e = firstLoad[min(H, next)];
            if (e >= thr) break;
            addWorker(m, UNKNOWN, e);
        }
        const int need = s.used + 2 * (lz + ld) + x;
        const int kp = max(s.np ? 0 : 1, (max(0, need - 9) + 7) / 8 - s.np);
        if (s.np + kp > maxPylons) break;
        int f0 = floor_;
        if (kp > 0) f0 = max(f0, newPylon + LAT + unit);
        else if (need > 9) {
            int p[6]; copy(s.pylon, s.pylon + s.np, p); sort(p, p + s.np);
            f0 = max(f0, p[(need - 9 + 7) / 8 - 1] + LAT + unit);
        }
        if (f0 >= min(best, thr)) continue;
        for (int y = noGate; s.ng + y <= maxGates; ++y) {
            State& q = m;
            q.credit += kp + y;
            int f = max(f0, when(q, t, must + 50 * x + 100 * kp + 150 * y, 0) + LAT + unit);
            q.credit -= kp + y;
            int line[12], n = 0;
            for (int i = 0; i < s.ng; ++i) line[n++] = max({s.gate[i], s.busy[i] + 1, t + LAT});
            for (int i = 0; i < y; ++i) line[n++] = newGate;
            for (int i = 0; i < lz + ld; ++i) { int* b = min_element(line, line + n); f = max(f, *b + unit); *b += unit + 1; }
            best = min(best, f);
            if (best <= floor_) return best;
        }
    }
    return max(best, floor_);
}

long long nodes = 0, budget = 0;
const int ACTIONS[7] = {7, 3, 6, 2, 5, 1, 0};
bool allowed(const State& s, int a) {
    if (a == 0) return s.used - 4 - 2 * (s.z + s.d) < maxWorkers;
    if (a == 1) return s.np < maxPylons;
    if (a == 2) return s.ng < maxGates;
    if (a == 3) return s.z < Z;
    if (a == 7) return s.d < D;
    return D > 0;
}
bool findLeaf(const State& s, string& seq, int& b) {   // 최고 기록보다 빠를 수 있는 명령열 하나
    if (complete(s)) { b = s.end; return true; }
    struct Child { int b, a; };
    Child c[7];
    int n = 0;
    ++nodes; --budget;
    for (int a : ACTIONS) {
        State x;
        if (!allowed(s, a) || !step(s, a, x)) continue;
        int v = bound(x);
        if (v < thr) c[n++] = {v, a};
    }
    sort(c, c + n, [](const Child& p, const Child& q) { return p.b < q.b; });
    for (int i = 0; i < n; ++i) {
        State x;
        step(s, c[i].a, x);
        seq.push_back((char)('0' + c[i].a));
        if (findLeaf(x, seq, b) || budget < 0) return true;
        seq.pop_back();
    }
    return false;
}
State anchorState(const string& p) {
    auto& at = anchors[p];
    const Game& g = games[at.first];
    State s = exactState(g, at.second, max(0, at.second ? g.t[at.second - 1] : 0));
    s.g = &g;
    s.k = at.second;
    return s;
}
long long open_ = 0, closed_ = 0, stuck_ = 0;
void explore(const string& p) {
    State s = anchorState(p);
    if (bound(s) >= thr) { ++closed_; return; }
    ++open_;
    for (int a : ACTIONS) {
        if (!allowed(s, a)) continue;
        string q = p + (char)('0' + a);
        if (dead.count(q) || played.count(q)) continue;
        if (anchors.count(q)) { explore(q); continue; }
        State x;
        if (!step(s, a, x) || bound(x) >= thr) { ++closed_; continue; }
        string leaf = q;
        const int low = bound(x);                   // 이 앞부분으로 시작하면 아무리 빨라도 이때다
        int b = low;
        budget = 300000;
        if (!findLeaf(x, leaf, b)) { ++closed_; continue; }
        if (budget < 0) ++stuck_;
        printf("L %s %d %d\n", leaf.c_str(), b, low);
    }
}

int main(int, char** argv) {
    ios::sync_with_stdio(false);
    cin.tie(nullptr);
    string w, root;
    double top, acc, norm;
    auto rect = [] { Rect r; cin >> r.x0 >> r.y0 >> r.x1 >> r.y1; return r; };
    cin >> top >> acc >> norm >> resetPhase;
    V = top / 256 * norm; ACC = acc / 256 * norm;
    nexus_ = rect(); refinery_ = rect();
    for (auto& p : patch_) p = rect();
    cin >> trainTime[0] >> trainTime[3] >> trainTime[7] >> buildTime[1] >> buildTime[2] >> buildTime[5] >> buildTime[6];
    cin >> Z >> D >> thr >> maxWorkers >> maxPylons >> maxGates;
    thr = min(thr, H - 1500);
    buildTables();
    gasFirst_ = LAT + 2 + 37 + 1 + fastLeg(gap(refinery_, nexus_));
    while (cin >> w) {
        if (w == "P") { cin >> root; continue; }
        if (w == "X") { cin >> w; dead.insert(w); continue; }
        Game g;
        int n;
        g.seq = w;
        cin >> g.end >> n; g.t.resize(n); for (int& x : g.t) cin >> x;
        cin >> n; g.minerals.resize(n); for (int& x : g.minerals) cin >> x;
        cin >> n; g.gas.resize(n); for (int& x : g.gas) cin >> x;
        cin >> n; g.built.resize(n); for (auto& x : g.built) cin >> x.first >> x.second;
        cin >> n; g.workers.resize(n);
        for (auto& k : g.workers) {
            cin >> k.done >> k.own >> n; k.ev.resize(n);
            for (auto& e : k.ev) cin >> e.f >> e.order >> e.target >> e.carry >> e.x >> e.y;
        }
        games.push_back(g);
    }
    if (string(argv[1]) == "audit") {
        long long tests = 0, late = 0, ends = 0, endLate = 0, loads = 0, loadLate = 0;
        thr = H - 1500;
        long long trips = 0, tripLate = 0, slack = 0, steps = 0, stepLate = 0, stepSlack = 0;
        for (auto& g : games) for (auto& w : g.workers) {
            // 일꾼마다: 상태가 바뀐 모든 프레임에서 본 다음 반납의 하한과, 반납에서 다음 반납까지의 하한
            vector<int> drops;
            for (int i = 1; i < (int)w.ev.size(); ++i) if (w.ev[i - 1].carry == 1 && w.ev[i].carry == 0) drops.push_back(w.ev[i].f);
            for (auto& e : w.ev) {
                auto it = upper_bound(drops.begin(), drops.end(), e.f);
                if (it == drops.end() || *it >= thr) break;
                const int b = nextFrom(w, e.f);
                ++trips; if (b < INF) slack += *it - b;
                if (b > *it && ++tripLate < 6) printf("trip %s f %d order %d carry %d own %d got %d real %d\n", g.seq.c_str(), e.f, e.order, e.carry, w.own, b, *it);
            }
            for (int i = 1; i < (int)drops.size() && drops[i] < thr; ++i) {
                const int b = nextLoad[w.own >= 0 ? w.own : UNKNOWN][drops[i - 1]];
                ++steps; stepSlack += drops[i] - b;
                if (b > drops[i] && ++stepLate < 6) printf("step %s own %d from %d got %d real %d\n", g.seq.c_str(), w.own, drops[i - 1], b, drops[i]);
            }
        }
        printf("trips %lld late %lld slack %.1f steps %lld late %lld slack %.1f\n", trips, tripLate, (double)slack / max(1LL, trips), steps, stepLate, (double)stepSlack / max(1LL, steps));
        for (auto& g : games) {
            Z = (int)std::count(g.seq.begin(), g.seq.end(), '3'); D = (int)std::count(g.seq.begin(), g.seq.end(), '7');
            maxWorkers = 25; maxPylons = 6; maxGates = 7;
            int n = 0;
            while (n < (int)g.t.size() && g.t[n] < thr) ++n;      // 계산하는 범위 안만 본다
            const bool inside = g.end > 0 && g.end < thr;
            for (int k = 0; k < n; ++k) {
                State s = exactState(g, k, k ? g.t[k - 1] : 0);
                s.g = &g; s.k = k;
                if (inside) { ++ends; int b = bound(s); endLate += b > g.end; }
                // 기준점의 상태만으로 (뒤의 정확한 기록은 보지 않고) 끝까지 따라간다
                s.g = nullptr;
                for (int i = k; i < n; ++i) {
                    State x;
                    ++tests;
                    if (!step(s, g.seq[i] - '0', x) || x.t > g.t[i]) { ++late; if (late < 6) printf("late %s k %d i %d got %d real %d\n", g.seq.c_str(), k, i, x.t, g.t[i]); break; }
                    s = x;
                    if (inside) { ++ends; int b = bound(s); if (b > g.end) { if (++endLate < 6) printf("end %s k %d i %d bound %d real %d\n", g.seq.c_str(), k, i, b, g.end); } }
                }
                // 다음 100, 200, ... 프레임까지의 반납 수
                State y = exactState(g, k, k ? g.t[k - 1] : 0);
                const int stop = g.t[k];
                for (int t = y.base; t <= stop; t += 37) {
                    ++loads;
                    int real = (int)(upper_bound(g.minerals.begin(), g.minerals.end(), t) - g.minerals.begin());
                    if (loadsAt(y, t, 0) + y.credit < real) { if (++loadLate < 6) printf("loads %s k %d t %d base %d got %d real %d\n", g.seq.c_str(), k, t, y.base, loadsAt(y, t, 0) + y.credit, real); }
                }
            }
        }
        printf("games %zu commands %lld late %lld ends %lld late %lld loads %lld late %lld\n", games.size(), tests, late, ends, endLate, loads, loadLate);
        return late + endLate + loadLate + tripLate + stepLate ? 1 : 0;
    }
    for (int i = 0; i < (int)games.size(); ++i) {
        const Game& g = games[i];
        for (int k = 0; k < (int)g.t.size(); ++k) anchors.insert({g.seq.substr(0, k), {i, k}});
        if (g.end > 0) played.insert(g.seq);
    }
    if (!anchors.count(root)) { fprintf(stderr, "no game starts with %s\n", root.c_str()); return 2; }
    explore(root);
    printf("S open %lld closed %lld nodes %lld stuck %lld\n", open_, closed_, nodes, stuck_);
}
