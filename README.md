# 环线计时成绩核对 API

FastAPI 服务，用于成绩入库前核对单名跑者的计时毯读数。输入起跑时刻、总圈数、单圈耗时闭区间、芯片读数以及可选的裁判实测时刻，输出：

- 所有可行完整过线序列的末圈时刻一致：给出唯一净用时；
- 末圈时刻有多个：给出最早、最晚末圈时刻及各自对应的一条完整过线序列；
- 不存在完整可行序列：返回 `pending_review` / `待核`。

在单跑者核对之上，另提供**单场比赛的分圈统计 API**：用原核对请求登记跑者，按圈返回样本人数、待核人数与平均耗时（毫秒），并支持裁判整体替换/撤回一名跑者的实测。详见下文[「单场比赛分圈统计 API」](#单场比赛分圈统计-api新增)。

## 口径说明

设起跑时刻为 \(t_0\)，第 \(i\) 圈过线时刻为 \(t_i\)。序列必须满足：

1. \(t_1 < t_2 < \cdots < t_N\)，且与 \(t_0\) 也严格递增；
2. `min_lap_ms <= t_i - t_{i-1} <= max_lap_ms`，区间为闭区间；
3. 若裁判给了第 \(i\) 圈实测时刻，则 \(t_i\) 固定为该值，可补上电子毯漏读的圈；
4. 其他圈从 `readings_ms` 中选择一个读数作为候选过线时刻。

同一次过线可能产生多条芯片读数，因此未被选中的读数不会被当作额外圈数；完全相同的毫秒时间戳会去重。当前把读数视为“候选过线时刻”，不把若干邻近读数强制聚合为一次过线——如果业务要求按时间窗或首/末读数聚合，还需要额外的聚合规则（见文末“待补事项”）。

## 单场比赛分圈统计 API（新增）

### 统计口径

- 用**原来的 `/verify` 请求体**向比赛登记跑者；建议提供唯一 `runner_id`，同一场比赛内重复编号返回 `409 RUNNER_ID_EXISTS`。若沿用没有编号的 `/verify` 请求，服务会自动生成 `runner-xxxxxxxxxxxx` 并在响应中回显（`runner_id_generated:true`），随后可用该编号查询/更正。
- 同一场比赛所有跑者的 `total_laps` 必须一致；第一个登记者确定全场圈数，后续不一致返回 `422 LAP_COUNT_MISMATCH`。
- 跑者**计入第 k 圈**，当且仅当：
  1. 存在至少一条完整可行过线序列；并且
  2. 第 k 圈耗时 \(t_k-t_{k-1}\) 在**所有**完整可行序列中都相同。
- 即使该圈的起点时刻、终点时刻各有多种可能，只要差值唯一，仍照计。例如两条序列 `[10,28]`、`[19,37]`（单位千毫秒）下，第 2 圈起止都不同，但耗时恒为 `18000`，该跑者计入第 2 圈。
- 每一圈独立判定：不计入该圈的跑者（无完整序列，或该圈耗时随序列变化）计入该圈的 `pending_count`（待核人数）。因此每圈都有 `sample_count + pending_count = 该场登记人数`。
- `average_duration_ms` 为样本身耗时的算术平均（毫秒）；整数值返回整数，否则返回浮点；没有样本时为 `null`。另给 `average_duration_ms_exact = {numerator, denominator}` 精确分数。
- 判定沿用 `app/reconcile.py` 的分层 DP，并新增一次反向可达 DP：只考察属于某条完整序列的“边”，再用正向 DP 的前驱窗口极值判断同一终点是否存在多个可达前驱。复杂度 \(O(NM\log M)\)，**不枚举全部序列**；输入上限不变（`total_laps <= 50`、`readings_ms <= 3000`）。3000 读数 × 50 圈最大形状实测约 0.2 秒。

每次 `/verify` 与登记响应都带 `lap_contributions`，给出每名跑者每圈的 `counted/pending/duration_ms/reason_code`，其中 `reason_code` 为 `NO_FEASIBLE_COMPLETE_SEQUENCE` 或 `LAP_DURATION_NOT_UNIQUE`。

### 最快试跑

```bash
docker compose up --build
# 另一个终端：
./examples/try_lap_stats.sh
# 或指定端口：
BASE_URL=http://localhost:18080 ./examples/try_lap_stats.sh
```

脚本会创建独立比赛、登记 4 名跑者、打印更正前统计、更正 runner-c、打印更正后统计、撤回 runner-d 实测并再次打印。IDE 可直接打开 [`examples/requests_lap_stats.http`](examples/requests_lap_stats.http) 逐条发送；登记 JSON 在 [`examples/lap_stats/`](examples/lap_stats/)。

### 更正前后的统计（可直接复制的 curl）

使用默认单场比赛（内存存储，服务重启清空）：

```bash
# 1) 登记四名跑者（请求体就是原 /verify 格式）
for f in examples/lap_stats/register_*.json; do
  curl -fsS -X POST http://localhost:8000/runners \
    -H 'Content-Type: application/json' --data @"$f"
done

# 2) 更正前：lap1 样本2/待核2/均值10000；lap2 样本3/待核1/均值15000
curl -fsS http://localhost:8000/stats | python3 -m json.tool --no-ensure-ascii

# 3) 裁判整体替换 runner-c 的实测（芯片读数照旧，只重核这一名跑者）
curl -fsS -X PUT http://localhost:8000/runners/runner-c/manual-times \
  -H 'Content-Type: application/json' \
  -d '{"manual_times":[{"lap":2,"time_ms":25000}]}'

# 4) 更正后：lap1 样本3/待核1/均值10000；lap2 样本4/待核0/均值15000
curl -fsS http://localhost:8000/stats | python3 -m json.tool --no-ensure-ascii

# 5) 传空即撤回 runner-d 的整份实测（{}、空请求体、null、[] 或 DELETE 均可）
curl -fsS -X PUT http://localhost:8000/runners/runner-d/manual-times \
  -H 'Content-Type: application/json' -d '{}'

# 6) 撤回后：lap1 样本2/待核2；lap2 样本3/待核1/均值16000
curl -fsS http://localhost:8000/stats | python3 -m json.tool --no-ensure-ascii
```

`GET /stats` 的每圈结构：

```json
{
  "lap": 1,
  "sample_count": 2,
  "pending_count": 2,
  "average_duration_ms": 10000,
  "total_duration_ms": 20000,
  "average_duration_ms_exact": {"numerator": 20000, "denominator": 2},
  "样本人数": 2,
  "待核人数": 2,
  "平均耗时_ms": 10000
}
```

### 更正接口与“旧结果兜底”语义

- `PUT /runners/{runner_id}/manual-times`：请求体即该跑者的**整份**裁判实测，支持原核对接口的全部写法：
  - `{"manual_times": {"2": 25000}}`（或 `judge_times` / `manual_measurements` / `裁判实测` 等包装键）；
  - 裸映射 `{"1": 10000, "2": 12000}`；
  - 列表 `[{"lap":1,"time_ms":10000}]`、`[[1,10000]]`、单对象 `{"lap":1,"time_ms":10000}`；
  - `{}`、`[]`、`null`、空请求体、空字符串或 `DELETE .../manual-times` 均表示撤回全部实测。
- 更正只重算该跑者（起跑/圈数/区间/芯片读数均沿用登记内容）。成功后新实测、新 `lap_contributions` 与统计聚合在同一把记录锁内原子换入，PUT 响应直接带最新 `stats`。
- 更正后若无完整可行序列，HTTP 仍为 `200`、更正状态 `applied`，但他每圈都是 `pending`。
- `POST /runners/{runner_id}/corrections` 默认异步，返回 `202` 和 `job_id`；可用 `GET /corrections/{job_id}` 或 `GET /runners/{runner_id}/correction` 轮询。也可传 `?wait=true`（或体里 `"wait": true`）同步等待。
- 任务处于 `queued/processing` 时，跑者与任务都标 `processing`，但统计仍读取上一份已生效结果；重算抛错时任务为 `error`、跑者为 `correction_status:"error"` 并保留 `last_error`，旧实测与旧统计继续有效，可再次提交更正。请求体本身不合法（如时刻不是整数、圈号越界）同步返回 `422`，同样不动旧结果。

### 路径一览（同时提供多种别名）

| 操作 | 主要路径 | 兼容别名 |
| --- | --- | --- |
| 登记跑者 | `POST /runners` | `/runners/register`、`/register`、`/race/runners`、`/api/runners` |
| 跑者列表/详情 | `GET /runners`、`GET /runners/{id}` | `/race/runners...`、`/api/runners...` |
| 默认比赛统计 | `GET /stats` | `/stats/laps`、`/lap-stats`、`/lap_statistics`、`/lap-statistics`、`/laps/stats`、`/race/stats`、`/race/statistics`、`/api/stats` 等 |
| 单圈统计 | `GET /stats/laps/{lap}` 或 `GET /stats?lap=2` | `/lap-stats/{lap}` |
| 整体替换实测 | `PUT /runners/{id}/manual-times` | `manual_times`、`/manual`、`/measurements`、`/judge-times`、`/judge-data`；同名 `POST`、`PATCH /runners/{id}`、`DELETE` 撤回 |
| 异步更正/轮询 | `POST /runners/{id}/corrections`、`GET /corrections/{job_id}` | `GET /runners/{id}/correction` |
| 显式比赛 | `POST /races`、`GET /races/{race_id}/stats`、`POST /races/{race_id}/runners`、`PUT /races/{race_id}/runners/{id}/manual-times` | `/events/...`、`/race/{race_id}/...`、`/api/races/...` |

未登记任何跑者时 `GET /stats` 返回 `runner_count:0`、`laps:[]`；先 `POST /races {"race_id":"x","total_laps":N}` 建场后，空比赛也会返回 N 圈、每圈 0 样本且均值 `null`。

## 启动

```bash
docker compose up --build
```

服务默认监听：

- API：<http://localhost:8000>
- 交互式文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/health>

如本机 `8000` 端口被占用：

```bash
HOST_PORT=18080 docker compose up --build
```

非 Docker 的本地开发方式：

```bash
python -m pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```

## 可直接试的请求

仓库在 `examples/` 下提供了 JSON 请求和 [`requests.http`](examples/requests.http)。服务启动后可直接执行：

```bash
curl -sS -X POST http://localhost:8000/verify \
  -H 'Content-Type: application/json' \
  --data @examples/01_unique_finish.json | python3 -m json.tool --no-ensure-ascii
```

或一次试完四个关键情形：

```bash
./examples/try_examples.sh
```

### 1. 末圈时刻唯一

```bash
curl -sS -X POST http://localhost:8000/verify \
  -H 'Content-Type: application/json' \
  -d '{
    "runner_id": "runner-001",
    "start_time_ms": 0,
    "total_laps": 2,
    "min_lap_ms": 10000,
    "max_lap_ms": 20000,
    "readings_ms": [10000, 10000, 15000, 25000]
  }'
```

虽然第一圈可取 `10000` 或 `15000`，末圈都只能是 `25000`，因此返回：

```json
{
  "status": "finish_time_unique",
  "finish_time_unique": true,
  "finish_time_ms": 25000,
  "net_time_ms": 25000,
  "crossing_times_ms": [10000, 25000]
}
```

### 2. 末圈时刻有多个

```bash
curl -sS -X POST http://localhost:8000/verify \
  -H 'Content-Type: application/json' \
  -d '{
    "start_time_ms": 0,
    "total_laps": 2,
    "min_lap_ms": 10000,
    "max_lap_ms": 20000,
    "readings_ms": [10000, 15000, 25000, 30000]
  }'
```

关键响应字段：

```json
{
  "status": "multiple_finish_times",
  "feasible_finish_time_count": 2,
  "earliest_finish_time_ms": 25000,
  "latest_finish_time_ms": 30000,
  "earliest_sequence": [10000, 25000],
  "latest_sequence": [15000, 30000],
  "earliest_sequences": [[10000, 25000]],
  "latest_sequences": [[15000, 30000]]
}
```

`earliest` / `latest` 对象还包含净用时、每圈耗时、来源和校验结果。最早端点返回该端点下字典序最小的路径，最晚端点返回字典序最大的路径；`sequence_count_at_this_finish` 给出同一末圈时刻下的序列数，但不展开可能指数级增长的全部路径。

### 3. 裁判时刻补漏读

```bash
curl -sS -X POST http://localhost:8000/verify \
  -H 'Content-Type: application/json' \
  -d @examples/03_manual_fill.json
```

也支持单条写法：

```json
{
  "start_time_ms": 0,
  "total_laps": 2,
  "lap_duration_interval_ms": [10000, 20000],
  "readings_ms": [20000],
  "judge_lap": 1,
  "judge_time_ms": 10000
}
```

### 4. 无解，报待核

```bash
curl -i -sS -X POST http://localhost:8000/verify \
  -H 'Content-Type: application/json' \
  --data @examples/04_no_solution.json
```

业务无解仍返回 HTTP `200`，响应中：

```json
{
  "status": "pending_review",
  "status_zh": "待核",
  "can_store_net_time": false,
  "feasible_finish_time_count": 0,
  "diagnostics": {
    "first_unreachable_lap": 3
  }
}
```

请求格式错误或超过 `3000` 条读数、`50` 圈时返回 HTTP `422`。

## 请求字段

规范字段：

| 字段 | 说明 |
| --- | --- |
| `runner_id` | 可选跑者编号，原样回显 |
| `start_time_ms` | 起跑时刻，整数毫秒 |
| `total_laps` | 总圈数，`1..50` |
| `min_lap_ms` / `max_lap_ms` | 单圈耗时闭区间上下界 |
| `lap_duration_interval_ms` | 可替代两个字段，写成 `[min, max]` |
| `readings_ms` | 读数时刻数组，最多 `3000` 条；也支持 `{ "time_ms": ... }` 对象 |
| `manual_times` | 可选裁判时刻；支持 `{"2": 123}`、`[{"lap": 2, "time_ms": 123}]`、`[[2, 123]]` |
| `judge_lap` + `judge_time_ms` | 只填一个裁判时刻时的简写 |

接口同时接受常见别名和中文键，例如 `start_time`、`laps`、`readings`、`起跑时刻`、`总圈数`、`单圈耗时闭区间`、`读数时刻`、`裁判实测`。

路径别名：

- `POST /`
- `POST /verify`
- `POST /reconcile`
- `POST /api/reconcile`
- `POST /api/v1/reconcile`

## 实现与复杂度

核心是 `app/reconcile.py` 中的分层动态规划：

1. 第 `0` 层只有起跑时刻；
2. 第 \(i\) 层：裁判圈只有固定时刻，否则使用排序去重后的全部读数；
3. 对候选时刻 \(x\)，合法前驱 \(p\) 位于  
   \([x-\text{max\_lap}, \min(x-\text{min\_lap}, x-1)]\)；
4. 由于候选时刻已排序，使用滑动窗口和双端队列维护可达前驱，同时计算路径数和最小/最大前驱；
5. 在末层找到所有可达末圈时刻，并沿前驱指针重建最早、最晚 witness。

时间复杂度为 \(O(NM)\)，空间复杂度为 \(O(NM)\)，其中 \(N \le 50\)、\(M \le 3000\)。没有枚举全部序列；随机小样本测试会与 `itertools.product` 暴力结果对照。

分圈统计在同一 DP 分层结果上额外做一次反向可达扫描（二分前驱/后继窗口，\(O(NM\log M)\)），并利用正向 DP 保存的每状态最小/最大可达前驱判断该圈耗时是否唯一，同样不枚举序列。

## 自测结果

已执行（本机为 Python 3.11.2，用 `python3 -m pip --user` 安装了 `requirements-dev.txt` 后运行）：

```bash
python3 -m pytest tests/ -q
python3 -m unittest tests.test_reconcile tests.test_api \
  tests.test_lap_statistics tests.test_race_api
```

（HTTP 测试每个用例前后会调用 `app.race_store.store.reset()` 清空内存态；自行编写隔离测试时也可调用该方法。）

实测结果：

- `pytest`：**47 个测试全部通过**（约 1.4 秒）；
- `unittest`：同样 **47 个测试全部通过**；
- 原有 21 个测试（核心算法 13 + FastAPI 8）无回归；
- 新增 `tests/test_lap_statistics.py` 11 个：400 组随机小样本与暴力枚举的“每圈耗时集合”逐圈对照、“两端变化但差值恒定”样例、无解全待核、统计聚合数字、空样本均值为 `null`、非整除均值、更正后生效、撤回、处理报错保留旧结果、用线程门确定性复现“计算中查询仍按旧结果”、编号唯一与总圈数一致；开发期另用 2000 组随机样本（6040 个圈次）的临时脚本做过相同对照，零偏差；
- 新增 `tests/test_race_api.py` 15 个：登记/统计主流程、全部统计别名、单圈查询、409/422、多种更正请求体、空体/`null`/`DELETE` 撤回、缺省编号自动生成、非法更正不动旧结果、更正后无解全待核、异步任务轮询、显式比赛路由、中文键、`/verify` 新字段；
- `3000` 读数 × `50` 圈最大形状：完整核对 + 分圈分析实测约 **0.21 秒**（测试阈值 2 秒）；
- 已实际启动 Uvicorn（`127.0.0.1:18080`）并运行：
  - `examples/try_examples.sh`：原 4 个核对情形全部符合预期；
  - `BASE_URL=http://127.0.0.1:18080 examples/try_lap_stats.sh`：真实 HTTP 下得到
    - 更正前 `lap1 samples=2 pending=2 avg=10000`、`lap2 samples=3 pending=1 avg=15000`；
    - 更正 runner-c 后 `lap1 3/1/10000`、`lap2 4/0/15000`；
    - 撤回 runner-d 后 `lap1 2/2/10000`、`lap2 3/1/16000`；
  - 真实 HTTP 上另测了异步更正 `202 → job applied → /stats/laps/2` 数字更新、`/openapi.json` 200。

## 待补事项

1. 当前沙箱没有 `docker` / Compose / Podman 可执行文件，`docker compose up --build` **未在此环境实际构建运行**；已用 PyYAML 校验 `docker-compose.yml` 语法、确认 `Dockerfile` 只需 `requirements.txt` 且新代码均在 `app/` 内，并在等价的本地 Uvicorn 环境完成上述真实 HTTP 试跑。需在有 Docker Compose 的环境执行一次 `docker compose up --build` 做最终确认。
2. 比赛/登记/更正状态是**单进程内存存储**，与 Compose 中单 Uvicorn worker 的部署匹配；未接数据库、未做多 worker/多副本共享、未做持久化与重启恢复。若需要水平扩展或重启不丢数据，应换用数据库/Redis 并把更正任务队列外置。
3. 与计时裁判确认“多条读数”的业务口径：当前作为候选时刻；若需要先按毫秒间隔聚类、取首条/末条/均值作为过线时刻，需要补充聚类阈值和规则。
4. 若入库系统需要鉴权、跑者存在性校验、幂等键或审计字段，应在本接口外或中间件中补充；当前更正历史只保留每名跑者最近一次任务。
5. 若业务要求返回同一极端末圈时刻下的全部路径，需要再约定数量上限或改以前驱 DAG/分页方式返回，避免指数级 JSON。
6. 可按部署平台要求补充 HTTPS、限流、请求体大小限制和集中日志。
