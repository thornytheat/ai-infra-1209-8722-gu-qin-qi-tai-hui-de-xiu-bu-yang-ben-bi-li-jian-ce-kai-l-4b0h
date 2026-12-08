# 数据契约、数学规范与接口规格 (`SPEC.md`)

## 1. 核心数据契约与单位

| 字段 | 类型 | 单位 / 枚举 | 合法范围与清洗规则 |
|---|---|---|---|
| `zither_id` | `str` | 琴器唯一编号 | NFKC 规范化，去除 BOM(`\ufeff`)、零宽字符及表情符号 |
| `soundboard_wood` | `str` | `paulownia` \| `fir` | 别名映射：`桐木`/`老桐`/`paulownia` -> `paulownia`；`杉木`/`古杉`/`fir` -> `fir` |
| `ash_ground` | `str` | `deer_antler` \| `ceramic` | 别名映射：`鹿角霜`/`鹿角`/`deer_antler` -> `deer_antler`；`瓷粉`/`瓦灰`/`ceramic` -> `ceramic` |
| `curing_humidity_rh` | `float` | `%RH` | 合法有效域 `[20.0, 98.0]`；推荐工艺域 `[35.0, 90.0]`（越界触发 OOD 标志） |
| `urushi_coats` | `int` | 道数（`coats`） | 合法整型 `[1, 24]`；推荐工艺域 `[1, 16]` |
| `routing_key` | `str` | 分流键 | 非空去噪字符串，用于 SHA-256 哈希分桶 |
| `bucket` | `int` | 千分位整数 | `int.from_bytes(sha256(f"{layer_salt}:{routing_key}").digest()[:8], "big") % 1000`，范围 `[0, 999]` |
| `config_hash` | `str` | 16 位十六进制 | 生效实验快照规范化 JSON（`sort_keys=True`）的 SHA-256 前 16 字符 |

## 2. 数学公式与数值容差

### 2.1 平移 LogSumExp 与 Softmax

给定对数几率向量 $z = [z_1, \dots, z_k]$ 与温度 $T > 0$：

$$s_i = \frac{z_i}{T}, \quad m = \max_j s_j$$

$$\mathrm{LogSumExp}(z / T) = m + \ln \sum_{i=1}^{k} \exp(s_i - m)$$

$$p_i = \frac{\exp(s_i - m)}{\sum_{j=1}^{k} \exp(s_j - m)}$$

容差要求：在 $z_i \in [-500, +500]$ 范围内不允许出现 `OverflowError` 或 `NaN`，且 $|\sum_i p_i - 1.0| \le 10^{-9}$。

### 2.2 Helmholtz 自由能 OOD 判定

$$F(z; T) = -T \cdot \mathrm{LogSumExp}(z / T)$$

若 $F(z; T) > F_{\max}$（默认 `-2.0`）或环境参数超出 `[35.0, 90.0] %RH` / `[1, 16]` 道数范围，则判定为 `ood_rejected = True`，强制退回基线技师 `TRAD_DEER_ANTLER_BASELINE`。

### 2.3 Welford 单遍方差与 Pearson 卡方 SRM

对于观测序列 $x_1, \dots, x_n$：

$$\delta_n = x_n - \bar{x}_{n-1}, \quad \bar{x}_n = \bar{x}_{n-1} + \frac{\delta_n}{n}, \quad M_{2,n} = M_{2,n-1} + \delta_n (x_n - \bar{x}_n)$$

样本方差 $s^2 = M_{2,n} / (n - 1)$（当 $n < 2$ 时置 `0.0` 并标注 `INSUFFICIENT_SAMPLES`；当 $s < 10^{-12}$ 时 `z_score = 0.0` 并标注 `ZERO_VARIANCE`）。

SRM 卡方统计量（自由度 $df = k - 1$）：

$$\chi^2 = \sum_{i=1}^{k} \frac{(O_i - E_i)^2}{E_i}, \quad E_i = N \cdot r_i$$

通过正则化上不完全伽马函数 $p = Q(df / 2, \chi^2 / 2)$ 计算精确双侧/上尾概率；当 $p < \alpha$（默认 `0.001`）时标记 `srm_detected = True`。

### 2.4 UTC 半开观察窗口

所有窗口时间戳必须包含明确时区（`Z` 或 `±HH:MM`），统一折算至 UTC 后按 `start_utc <= ts_utc < end_utc` 判定，`ts_utc == end_utc` 严格排除在外；若 `start_utc >= end_utc` 则拒绝加载。

## 3. 持久化与哈希链契约

- **SQLite WAL 乐观锁**：写事务使用 `BEGIN IMMEDIATE`，对比 `expected_version` 与当前 `version`，不一致则立即 `ROLLBACK` 并返回 HTTP `409 Conflict`。
- **只读路径降级**：数据库初始化遭遇 `OSError` / `sqlite3.OperationalError` 时切换至 `readonly_fallback` 模式，允许查询与分流，拒绝写操作。
- **台账哈希链**：第 $k$ 条记录哈希为 `sha256(f"{prev_hash}|{seq}|{event_type}|{config_hash}|{payload_digest}")`，创世前序哈希为 `64 * "0"`。导出 JSON 采用同目录临时文件 + `flush()` + `os.fsync()` + `os.replace()` 原子替换。

## 4. 离线探针空集状态码

- `OK`：正常非退化分片，计算 `recall_at_k`、`ndcg_at_k` 与 `uplift_delta`。
- `EMPTY_RELEVANT_SET`：真实合格修补样本集合为空，`recall_at_k` 与 `ndcg_at_k` 返回 `None`。
- `EMPTY_PREDICTIONS`：候选预测列表为空，`recall_at_k` 与 `ndcg_at_k` 返回 `None`。
- `ALL_NEGATIVE_BUCKET`：预测与样本均非空但全桶正向标签数为 0 或全负增益，明确标记保护态而不发生除零。

## 5. HTTP API 列表

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/healthz` | 健康检查、存储模式与当前 `config_hash` |
| `GET` | `/routes` | 列出所有可用 HTTP 端点 |
| `GET` | `/api/guqin/experiments` | 查询当前与历史实验版本及各下游模块缓存摘要 |
| `POST` | `/api/guqin/experiments/publish` | 乐观锁发布新版本（需提供 `expected_version`） |
| `POST` | `/api/guqin/experiments/rollback` | 乐观锁回滚至指定历史版本 |
| `POST` | `/api/guqin/dispatch` | 古琴修补技师推荐正交分流裁决 |
| `POST` | `/api/guqin/guardrail/check` | 执行 SRM 与开裂/起翘率护栏检查并按需自动熔断 |
| `GET` | `/api/guqin/ledger` | 读取台账记录并校验哈希链完整性 |
| `POST` | `/api/guqin/probe` | 执行分片评测探针 |
