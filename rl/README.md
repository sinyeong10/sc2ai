# 스타1 빌드 순서 강화학습

게임 시작부터 **질럿 z기와 드라군 d기가 모두 완성될 때까지 가장 빨리 가는 명령 순서**를 찾는다. 방법 9개를 같은 조건에서 돌려 비교한다.

- 학습은 경량 시뮬레이터(`sc1-python`), 확인은 OpenBW(`sc1-openbw`)에서 한다.
- 맵은 `(2)Astral Balance.scm`, 시작 자리는 P1이다.
- 결과: [docs/스타1-강화학습-결과.md](../docs/스타1-강화학습-결과.md)
- 학습 없이 수식으로 계산하기: [docs/스타1-생산시각-수식.md](../docs/스타1-생산시각-수식.md)
- 게임 시작부터의 가장 빠른 순서를 모아 둔 빌드 책: `rl/book.py` → `rl/results/book.json`. 라이브 계획기가 먼저 쓴다
- 라이브 계획기와 견주기: `rl/planner_check.py`(중간 상태), `rl/live_check.py`(제어 루프 전체, 실시간)
- 더 빠른 순서가 없음을 확인하기: [docs/스타1-최적증명.md](../docs/스타1-최적증명.md)
- 여러 종류를 함께 뽑는 큰 목표, 방법 13개의 비교, 전체 유닛의 결과: [docs/스타1-방법-비교.md](../docs/스타1-방법-비교.md)
- 멀티(기지 1~5개)와 자원 고갈까지 넣은 큰 목표: [docs/스타1-멀티-고갈.md](../docs/스타1-멀티-고갈.md)
- 게임 중간에서 시작하는 평가와 프로토스의 모든 유닛: [docs/스타1-모든유닛-평가.md](../docs/스타1-모든유닛-평가.md).
  증명은 질럿과 드라군만 다룬다

## 돌리기

```
python -m venv .venv
.venv/Scripts/python.exe -m pip install torch numpy matplotlib --extra-index-url https://download.pytorch.org/whl/cpu

.venv/Scripts/python.exe -X utf8 rl/train.py                       # 방법 9개 × 목표 9개 × 시드 5개
.venv/Scripts/python.exe -X utf8 rl/verify.py  --name main         # OpenBW 에서 확인하고 이웃 명령열까지 살핀다
.venv/Scripts/python.exe -X utf8 rl/dataset.py --name main         # 학습 데이터 파일
.venv/Scripts/python.exe -X utf8 rl/report.py  --name main         # 표와 그림 → rl/results/main/
.venv/Scripts/python.exe -X utf8 rl/test_rl.py                     # 시험 (30초)

.venv/Scripts/python.exe -X utf8 rl/formula.py --units carrier=1 zealot=2   # 아무 유닛이나 계획
.venv/Scripts/python.exe -X utf8 rl/small_check.py --states 48     # 중간 상태에서 증명된 최적과 견주기 (g++ 필요)
.venv/Scripts/python.exe -X utf8 rl/unit_check.py                  # 유닛 13종을 중간 상태에서 뽑아 보기
.venv/Scripts/python.exe -X utf8 rl/calibrate_units.py             # 테크 건물과 아콘의 상수를 다시 재기
```

일부만 고를 때:

```
.venv/Scripts/python.exe -X utf8 rl/train.py --algos ppo,mcts --goals z3,z2d2 --seeds 2 --budget 10000 --name try
```

목표는 `z3`(질럿 3기), `d1`(드라군 1기), `z2d2`(질럿 2기와 드라군 2기)처럼 적는다. 끊긴 학습은 같은 명령을 다시 치면 이어서 돈다.

## 문제 정의

| 항목 | 내용 |
|---|---|
| 한 걸음 | 명령 하나: 일꾼, 파일런, 게이트, 질럿, 가스, 코어, 드라군. 기다리기는 명령이 아니다. 조건이 되는 첫 프레임에 실행된다 |
| 고를 수 있는 명령 | 실행기가 알려 주는 가능한 명령(`extra.available`)과 같은 규칙. 거기서 목표에 쓸모없는 것을 뺀다 |
| 명령 수 제한 | 일꾼 20, 파일런 4, 게이트 5(목표 유닛 수를 넘지 않음), 한 판 45개. 파일런 둘레에 자리가 없으면 게이트와 코어를 뺀다 |
| 상태 | 자원, 일꾼, 인구, 건물마다 남은 시간, 남은 목표 등 34개 값. 게임 화면에서 알 수 있는 것만 쓴다 |
| 보상 | -(흐른 프레임) / 1000. 할인하지 않으므로 합이 곧 -(완성 시각)이다. 완성하지 못한 판은 12000프레임에 끝난 것으로 친다 |

일꾼이 캘 미네랄 덩이, 가스 일꾼, 건설 일꾼, 건물 자리는 배우지 않는다. 실행기가 늘 같은 규칙으로 처리한다(`bridge/cpp/README.md`).

지금은 게임 시작에서만 출발한다. 중간 시점에서 출발하려면 `BuildOrderEnv.reset`이 그 상태의 시뮬레이터를 받게 하면 된다. 관측과 방법은 바꾸지 않아도 된다.

## 방법론

문제의 특징은 셋이다. 난수가 없고, 끝까지 가야 결과를 알고, 평균이 아니라 **가장 좋은 한 판**이 답이다.

| 이름 | 방법 | 고른 이유 |
|---|---|---|
| `random` | 가능한 명령을 무작위로 | 기준선. 배우는 방법은 적어도 이보다 나아야 한다 |
| `beam` | 빔 탐색. 예산이 다할 때까지 폭을 두 배씩 늘린다 | 기준선. 빌드 순서 문제의 전통적인 해법은 탐색이다 [1] |
| `qtable` | 표 Q-learning | 가장 단순한 강화학습. 상태는 개수와 300프레임 단위 시각으로 묶는다 |
| `dqn` | Double DQN, 5걸음 되돌림 | 신경망으로 가치를 배우는 대표 방법 |
| `reinforce` | REINFORCE, 같이 돌린 판들의 평균이 기준 | 정책을 바로 배우는 가장 단순한 방법. 같은 문제를 여러 번 풀어 기준으로 삼는 생각은 POMO [4]와 같다 |
| `a2c` | 어드밴티지 액터-크리틱 | REINFORCE에 가치망을 더한 것 |
| `ppo` | PPO | 정책 학습의 표준. 불가능한 명령을 가리는 방식은 [3]을 따른다 |
| `risk` | 상위 15% 판만 보고 배우고, 지금까지의 최고 판을 흉내 낸다 | 평균이 아니라 최고를 노린다. 위험 추구 정책경사 [5], Leader Reward [6]의 생각을 옮겼다 |
| `mcts` | AlphaZero식 트리 탐색 + 정책·가치망 | 탐색과 학습을 합친 것. 스타2 빌드 순서 [2], 혼자 푸는 문제 [7], 작업 일정 문제 [8]에 쓰인 적이 있다 |

이 방법들을 한 문제에서 직접 견준 자료는 찾지 못해서 여기서 재 본다.

1. Churchill, Buro. Build Order Optimization in StarCraft. https://ojs.aaai.org/index.php/AIIDE/article/view/12435
2. MCTS로 스타2 빌드 순서 만들기. https://arxiv.org/abs/2006.10525v1
3. Invalid Action Masking. https://arxiv.org/abs/2006.14171
4. POMO. https://arxiv.org/abs/2010.16011v1
5. 위험 추구 정책경사 (Deep Symbolic Optimization). https://arxiv.org/pdf/2406.09740
6. Leader Reward. https://arxiv.org/html/2405.13947v1
7. 자기 자신과 겨루는 단일 에이전트 Gumbel AlphaZero. https://iclr.cc/virtual/2023/poster/11255
8. 작업 일정 문제의 신경망 MCTS. https://www.scitepress.org/Papers/2024/123117/123117.pdf

### 비교를 공평하게

- 예산은 **시뮬레이터에 내린 명령 수**로 똑같이 준다(기본 4만). 학습에 든 시간은 따로 적는다.
- 학습 하나를 새 프로세스 하나에서 돌린다. 같은 시드면 결과가 같다.
- 환경, 가능한 명령, 상태, 신경망 크기(128 × 2층)는 모두 같다.
- 설정은 거의 맞추지 않았다. 본 실행 전에 바꾼 것은 둘이다. 정책경사 계열의 엔트로피 가중치는 세 값을 z3와 d1에서(시드 하나, 예산 2만),
  MCTS의 판 수와 탐색 횟수는 네 조합을 z3와 d3에서(시드 하나) 비교해 골랐다. 나머지 방법은 처음 정한 값 그대로다.
  더 다듬으면 순위가 바뀔 수 있다.

## 학습 데이터

`rl/runs/`는 커서 git에 넣지 않는다. 위의 명령으로 다시 만든다.

| 파일 | 내용 |
|---|---|
| `rl/runs/<이름>/dataset/<목표>.jsonl.gz` | 학습에 나온 모든 명령열. 경량 시뮬레이터 |
| `rl/runs/<이름>/openbw.jsonl` | OpenBW로 확인한 판 전부 |
| `rl/runs/<이름>/jobs/*.json` | 학습마다의 결과와 진행 곡선 |

앞의 두 파일은 형식이 같다. 한 줄이 한 판이다.

```json
{"env": "sc1-openbw", "goal": [2, 0], "seed": 12345, "seq": [1, 2, 3, 3], "end": 3441, "error": null,
 "obs": [[0, [50, 0, 4, 9, 4, 1, 0, 0, 0, 0], [0, 1, 4, 5]], "..."]}
```

- `goal`: [질럿, 드라군]. `seq`: 명령 번호(`bridge/protocol.md`). `end`: 모두 완성된 프레임. 완성하지 못하면 `null`이고 `error`에 이유가 있다.
- `obs[0]`은 시작, `obs[k]`는 k번째 명령이 실제로 내려진 순간이다. 각각 [프레임, 상태 10칸, 그때 고를 수 있는 명령]이다.
  마지막 유닛 명령의 관측은 그 유닛이 완성된 순간이다. **k번째 명령을 고를 때 본 상태는 `obs[k-1]`이다.**
- 상태 10칸: 미네랄, 가스, 쓴 인구, 최대 인구, 일꾼, 넥서스, 코어, 게이트, 질럿, 프레임.
- 학습 중에 쓸모없는 명령을 뺐으므로 데이터의 명령은 고를 수 있는 명령 전체에서 고르게 뽑은 것이 아니다.

## 파일

| 파일 | 하는 일 |
|---|---|
| `buildenv.py` | 문제 정의: 상태, 가능한 명령, 보상 |
| `algos.py` | 방법 9개 |
| `train.py` / `verify.py` / `dataset.py` / `report.py` | 학습 / OpenBW 확인 / 데이터 / 표와 그림 |
| `formula.py` / `formula_check.py` | 수식 T(z, d)와 모든 유닛의 `solve` / 상수 재기와 OpenBW 점검. 상수는 `formula.json` |
| `macro.py` | 멀티(기지 1~5곳)를 포함한 큰 목표의 계획. 수입은 덩이마다의 남은 양으로 계산한다(`bridge/sc1_field.py`). 결과는 `results/macro.jsonl` |
| `macro_check.py` | 덩이가 마르는 중간 상태에서 이어 가는 계획을 OpenBW에서 확인한다. 시험용 상태 `test_macro_states.json` 도 만든다 |
| `mix.py` / `mix_rl.py` | 여러 종류를 섞은 목표를 탐색으로 풀고 OpenBW에서 고른다 / 같은 문제의 강화학습 환경과 PPO |
| `gate_methods.py` | 게이트 유닛의 큰 목표로 방법 13개를 견준다 |
| `climb.py` | 찾아 둔 순서를 조금씩 바꿔 OpenBW로 재며 고친다. 시드 셋의 평균으로 고르고 다른 시드 여섯으로 확인한다 |
| `small_check.py` | 중간 상태에서 질럿과 드라군의 최적을 증명하고 계획기, 시뮬레이터를 견준다 |
| `unit_check.py` / `unit_states.json` | 유닛 13종의 계획을 OpenBW에서 확인한다 / 견주는 데 쓰는 고정된 상태 |
| `calibrate_units.py` | 테크 건물까지 가는 시간, 아콘을 합치는 시간, 파일런 둘레의 자리 수를 잰다 |
| `book.py` | 강화학습·증명·수식의 후보를 OpenBW에서 겨뤄 빌드 책을 만들고, 지금 책의 어디쯤인지 찾는다 |
| `games.py` | 한 판을 돌려 기록하는 함수 |
| `test_rl.py` | 시험 |
