"""학습(train.py)과 OpenBW 확인(verify.py)의 결과를 표와 그림으로 만든다.

    .venv/Scripts/python.exe -X utf8 rl/report.py --name main     # → rl/results/<이름>/ (report.md, metrics.csv, best.json, 그림 3장)

격차 = (그 방법의 완성 프레임 - 알려진 최선) / 알려진 최선. 알려진 최선은 모든 방법과 긴 빔 탐색이 시뮬레이터에서 찾은 것 중 가장 빠른 것이다.
수학적으로 증명한 최적은 아니다.
"""
import argparse
import csv
import json
import statistics as st
import sys
from pathlib import Path

import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402

from buildenv import HERE_RUNS, ROOT, goal_name, goal_text, text  # noqa: E402

TITLES = {"random": "무작위 탐색*", "beam": "빔 탐색*", "qtable": "표 Q-learning", "dqn": "Double DQN", "reinforce": "REINFORCE", "a2c": "A2C", "ppo": "PPO",
          "risk": "위험 추구+자기 모방", "mcts": "AlphaZero식 MCTS"}
NO_POLICY = ("random", "beam")                 # 정책을 배우지 않는다
NEAR = 0.01                                    # 알려진 최선에서 1% 안이면 찾은 것으로 친다
INK, SOFT, GRID, AXIS, BLUE, GRAY = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#257de0", "#c2c2c2"
RAMP = LinearSegmentedColormap.from_list("blue", ["#ffffff", "#cce3fd", "#84b9f3", "#338ced", "#1b64be", "#0e3d7e"])
plt.rcParams.update({"font.family": "Malgun Gothic", "axes.unicode_minus": False, "text.color": INK, "axes.labelcolor": SOFT, "xtick.color": SOFT,
                     "ytick.color": SOFT, "axes.edgecolor": AXIS, "font.size": 10, "figure.facecolor": "white", "savefig.dpi": 150})
FPS = 23.81


def clock(f):
    return f"{int(f / FPS) // 60}:{int(f / FPS) % 60:02d}"


def heatmap(ax, table, rows, cols, title):
    ax.imshow(np.minimum(np.nan_to_num(table, nan=0), 20), cmap=RAMP, vmin=0, vmax=20, aspect="auto")
    for i in range(len(rows)):
        for j in range(len(cols)):
            v = table[i, j]
            label = "-" if np.isnan(v) else "실패" if v > 100 else f"{v:.1f}"
            ax.text(j, i, label, ha="center", va="center", fontsize=9, color="white" if v > 8 else INK)
    ax.set_xticks(range(len(cols)), cols)
    ax.set_yticks(range(len(rows)), rows)
    ax.set_xticks(np.arange(-.5, len(cols)), minor=True)
    ax.set_yticks(np.arange(-.5, len(rows)), minor=True)
    ax.grid(which="minor", color="white", linewidth=2)
    ax.tick_params(which="both", length=0)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_title(title, loc="left", fontsize=11, color=INK)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", default="main")
    a = ap.parse_args()
    base, out = HERE_RUNS / a.name, ROOT / "rl" / "results" / a.name
    out.mkdir(parents=True, exist_ok=True)
    runs, refs = {}, {}
    for p in sorted((base / "jobs").glob("*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        g = tuple(r["goal"])
        if p.stem.startswith("reference_"):
            refs[g] = r
        else:
            runs.setdefault((r["algo"], g), []).append(r)
    algos = [k for k in TITLES if any(x == k for x, _ in runs)]
    goals = sorted({g for _, g in runs}, key=lambda g: (g[1] > 0, g[0] > 0, g[1], g[0]))
    known = {g: min([r["best"] for (_, h), rs in runs.items() if h == g for r in rs if r["best"]] + ([refs[g]["best"]] if g in refs else [])) for g in goals}
    vf = base / "verify.json"
    bw = json.loads(vf.read_text(encoding="utf-8")) if vf.exists() else {}
    real = {g: {tuple(map(int, s)): e for s, _, e in bw.get(goal_name(*g), {}).get("table", [])} for g in goals}
    gap = lambda e, g: 1000.0 if e is None else 100 * (e / known[g] - 1)  # noqa: E731

    rows = []
    for g in goals:
        for m in algos:
            rs = runs.get((m, g), [])
            if not rs:
                continue
            hit = [next((c for c in r["curve"] if c[2] is not None and gap(c[2], g) <= 100 * NEAR), None) for r in rs]
            own = [st.mean(e) for r in rs if r["best_seq"] and (e := real[g].get(tuple(r["best_seq"]))) and None not in e]
            pol = [None if m in NO_POLICY else r["greedy"] for r in rs]
            rows.append({
                "goal": goal_name(*g), "method": m, "seeds": len(rs), "best_mean": round(st.mean(r["best"] for r in rs), 1), "best_min": min(r["best"] for r in rs),
                "best_max": max(r["best"] for r in rs), "gap_best_pct": round(st.mean(gap(r["best"], g) for r in rs), 2),
                "found_seeds": sum(gap(r["best"], g) <= 100 * NEAR for r in rs),
                "policy_mean": "" if m in NO_POLICY or None in pol else round(st.mean(pol), 1), "policy_failed": "" if m in NO_POLICY else pol.count(None),
                "gap_policy_pct": "" if m in NO_POLICY or None in pol else round(st.mean(gap(p, g) for p in pol), 2),
                "steps_to_1pct": round(st.median(c[0] for c in hit)) if all(hit) else "", "games": round(st.mean(r["games"] for r in rs)),
                "failed_games_pct": round(100 * st.mean(r["failed"] / max(r["games"], 1) for r in rs), 1), "seconds": round(st.mean(r["seconds"] for r in rs), 1),
                "openbw_best_seq_mean": round(st.mean(own), 1) if own else "", "openbw_best_seq_min": round(min(own), 1) if own else ""})
    with open(out / "metrics.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, rows[0])
        w.writeheader()
        w.writerows(rows)
    at = {(r["method"], r["goal"]): r for r in rows}
    names = [goal_name(*g) for g in goals]
    budget = next(iter(runs.values()))[0]["budget"]

    # 그림 1: 격차 표
    best = np.array([[at[m, n]["gap_best_pct"] if (m, n) in at else np.nan for n in names] for m in algos], float)
    learn = [m for m in algos if m not in NO_POLICY]
    pol = np.array([[(1000 if at[m, n]["policy_failed"] else at[m, n]["gap_policy_pct"]) if (m, n) in at else np.nan for n in names] for m in learn], float)
    fig, ax = plt.subplots(2, 1, figsize=(9, 8), height_ratios=[len(algos), len(learn)], layout="constrained")
    heatmap(ax[0], best, [TITLES[m] for m in algos], names, "학습 중 찾은 가장 빠른 판: 알려진 최선보다 몇 % 늦은가 (시드 평균)")
    heatmap(ax[1], pol, [TITLES[m] for m in learn], names, "학습이 끝난 정책이 혼자 두는 판: 몇 % 늦은가 (시드 하나라도 완성하지 못하면 실패)")
    fig.text(0.01, -0.03, "z = 질럿 수, d = 드라군 수. * 는 강화학습이 아닌 기준선. 진할수록 늦다", color=SOFT, fontsize=9)
    fig.savefig(out / "gap.png", bbox_inches="tight")

    # 그림 2: 방법마다 하나씩, 예산에 따른 격차 (목표와 시드의 평균)
    def curve(m, col):
        lines = []
        for g in goals:
            for r in runs.get((m, g), []):
                c = np.array([[p[0], np.nan if p[col] is None else gap(p[col], g)] for p in r["curve"]], float)
                lines.append(c[:, 1])
        n = min(map(len, lines))
        return c[:n, 0], np.mean([line[:n] for line in lines], axis=0)   # 아직 완성한 판이 없는 학습이 하나라도 있으면 그리지 않는다

    curves = {m: curve(m, 2) for m in algos}
    fig, axes = plt.subplots(3, 3, figsize=(10, 7.5), sharex=True, sharey=True, layout="constrained")
    for ax, m in zip(axes.flat, algos):
        for k in algos:
            ax.plot(*curves[k], color=GRID if k != m else BLUE, lw=1.2 if k != m else 2, zorder=2 + (k == m), solid_capstyle="round")
        x, y = curves[m]
        ax.plot(x[-1], y[-1], "o", ms=7, color=BLUE, mec="white", mew=1.5, zorder=4, clip_on=False)
        ax.annotate(f"{y[-1]:.1f}%", (x[-1], y[-1]), xytext=(-4, 9), textcoords="offset points", ha="right", color=INK, fontsize=10)
        ax.set_title(TITLES[m], loc="left", fontsize=11, color=INK)
        ax.set_ylim(0, 15)
        ax.set_xlim(0, budget)
        ax.set_yticks([0, 5, 10, 15])
        ax.set_xticks(range(0, budget + 1, 10000))
        ax.xaxis.set_major_formatter(lambda v, _: f"{v / 10000:.0f}만" if v else "0")
        ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0f}%")
        ax.grid(axis="y", color=GRID, lw=0.8)
        ax.tick_params(length=0)
        for s in ("top", "right", "left"):
            ax.spines[s].set_visible(False)
    fig.suptitle("찾은 최선의 격차가 줄어드는 속도 (모든 목표·시드의 평균, 회색은 다른 방법)", x=0.01, ha="left", fontsize=12)
    fig.supxlabel("시뮬레이터에 내린 명령 수", fontsize=10, color=SOFT)
    fig.savefig(out / "curves.png", bbox_inches="tight")

    # 그림 3: 시뮬레이터와 OpenBW
    if all(real[g] for g in goals):
        fig, axes = plt.subplots(3, 3, figsize=(10, 9), layout="constrained")
        for ax, g in zip(axes.flat, goals):
            sim = {tuple(map(int, s)): e for s, e, _ in bw[goal_name(*g)]["table"]}
            pts = np.array([[sim[s], st.mean(e)] for s, e in real[g].items() if sim[s] and None not in e], float)
            pts = pts[pts[:, 0] <= pts[:, 0].min() * 1.05]
            lo, hi = pts.min() - 20, pts.max() + 20
            ax.plot([lo, hi], [lo, hi], color=SOFT, lw=1.2, ls=(0, (6, 4)), zorder=2)
            ax.scatter(pts[:, 0], pts[:, 1], s=16, color=BLUE, alpha=0.35, lw=0, zorder=3)
            ax.set_title(f"{goal_text(*g)}: 평균 차이 {np.abs(pts[:, 0] - pts[:, 1]).mean():.0f}", loc="left", fontsize=11, color=INK)
            ax.set_xlim(lo, hi)
            ax.set_ylim(lo, hi)
            ax.locator_params(nbins=4)
            ax.grid(color=GRID, lw=0.8)
            ax.tick_params(length=0)
            for s in ax.spines.values():
                s.set_visible(False)
        fig.suptitle("같은 명령열의 완성 프레임: 경량 시뮬레이터(가로)와 OpenBW(세로). 점선은 같은 값", x=0.01, ha="left", fontsize=12)
        fig.savefig(out / "openbw.png", bbox_inches="tight")

    # 표
    L = [f"# 결과 표 ({a.name})\n", f"예산: 학습마다 명령 {budget:,}개. 시드 {max(r['seeds'] for r in rows)}개(빔 탐색은 난수가 없어 1번). `rl/report.py`가 만든 파일이다.\n"]
    finals = {}
    if bw:
        L += ["## 목표마다 가장 빠른 명령열 (OpenBW 확인)\n", "| 목표 | 완성 프레임 | 게임 시각 | 시드 16개의 범위 | 시뮬레이터 예측 | 명령열 |", "|---|---|---|---|---|---|"]
        for g in goals:
            v = bw.get(goal_name(*g))
            if v:
                ok = [e for e in v["openbw"] if e is not None]
                span = f"{min(ok)}~{max(ok)}" + (f" (실패 {len(v['openbw']) - len(ok)})" if len(ok) < len(v["openbw"]) else "")
                L.append(f"| {goal_text(*g)} | {st.mean(ok):.0f} | {clock(st.mean(ok))} | {span} | {v['sim']} | {text(v['best'])} |")
                finals[goal_name(*g)] = {"goal": v["goal"], "seq": v["best"], "text": text(v["best"]), "openbw": v["openbw"], "sim": v["sim"], "trail": v["trail"]}
        L.append("")
    L += ["## 방법별 요약 (모든 목표의 평균)\n",
          "| 방법 | 찾은 최선의 격차 | 1% 안에 든 학습 | 학습된 정책의 격차 | 정책이 완성 못 한 학습 | 실패한 판 | 학습 하나의 시간 |", "|---|---|---|---|---|---|---|"]
    for m in algos:
        R = [r for r in rows if r["method"] == m]
        ok = [gap(r["greedy"], g) for (k, g), rs in runs.items() if k == m for r in rs if r["greedy"] is not None]
        L.append(f"| {TITLES[m]} | {st.mean(r['gap_best_pct'] for r in R):.1f}% | {sum(r['found_seeds'] for r in R)}/{sum(r['seeds'] for r in R)} | "
                 + ("- | - | " if m in NO_POLICY else f"{st.mean(ok):.1f}% | {sum(r['policy_failed'] for r in R)}/{sum(r['seeds'] for r in R)} | ")
                 + f"{st.mean(r['failed_games_pct'] for r in R):.0f}% | {st.mean(r['seconds'] for r in R):.0f}초 |")
    L += ["\n## 목표별: 찾은 가장 빠른 판의 완성 프레임 (시뮬레이터, 시드 평균과 범위)\n", "| 목표 | 알려진 최선 | " + " | ".join(TITLES[m] for m in algos) + " |",
          "|" + "---|" * (len(algos) + 2)]
    for g, n in zip(goals, names):
        cell = lambda r: f"{r['best_mean']:.0f}" + (f" ({r['best_min']}~{r['best_max']})" if r["best_min"] != r["best_max"] else "")  # noqa: E731
        L.append(f"| {goal_text(*g)} | {known[g]} | " + " | ".join(cell(at[m, n]) if (m, n) in at else "-" for m in algos) + " |")
    L += ["\n## 목표별: 그 명령열을 OpenBW에서 돌린 완성 프레임 (게임 시드 3개, 학습 시드 평균)\n", "| 목표 | " + " | ".join(TITLES[m] for m in algos) + " |",
          "|" + "---|" * (len(algos) + 1)] if bw else []
    for g, n in zip(goals, names) if bw else ():
        L.append(f"| {goal_text(*g)} | " + " | ".join(f"{at[m, n]['openbw_best_seq_mean']:.0f}" if (m, n) in at and at[m, n]["openbw_best_seq_mean"] != "" else "-" for m in algos) + " |")
    (out / "report.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    (out / "best.json").write_text(json.dumps(finals, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    sys.exit(main())
