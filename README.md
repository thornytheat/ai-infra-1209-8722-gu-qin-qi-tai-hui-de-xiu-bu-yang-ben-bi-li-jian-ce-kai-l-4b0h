> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 古琴漆胎灰地修补技师推荐正交分流与开裂熔断引擎 (`guqin_lacquer_ab`)

面向古琴斫琴与修复工坊主管的纯 Python 3.11 标准库在线实验分流与护栏熔断后端服务。针对不同面板木质（老桐木 `paulownia` / 古杉木 `fir`）、灰地配比（鹿角霜 `deer_antler` / 瓦灰瓷粉 `ceramic`）、荫房相对湿度（`%RH`）及生漆髹涂道数，提供确定性 SHA-256 正交分流、互斥域优先级仲裁、SRM 卡方检验与 Welford 开裂方差监控、UTC 半开窗开裂熔断回切、平滑 LogSumExp 与自由能拒判，以及基于 SQLite WAL 乐观锁的配置注册表与哈希链台账导出。

## 目录结构

- `src/guqin_lacquer_ab/`: 核心包与 9 个物理隔离的子包
  - `zither_req_router`: 古琴修补请求清洗规范化与 SHA-256 确定性正交分桶
  - `urushi_ortho_matrix`: 正交层槽位分配、互斥域优先级仲裁与配置失效联动
  - `crackle_srm_watchdog`: 皮尔逊卡方 SRM 分流偏差检验与 Welford 单遍开裂方差监控
  - `peel_fault_breaker`: UTC 半开窗 `[start_utc, end_utc)` 护栏熔断器与传统鹿角霜基线回切
  - `guqin_uplift_eval`: 平移 LogSumExp/Softmax 增益评分与 Helmholtz 自由能 OOD 拒判
  - `lacquer_exp_registry`: SQLite WAL `BEGIN IMMEDIATE` 乐观锁版本发布、只读兜底与 `config_hash` 广播失效
  - `guqin_ab_ledger`: SHA-256 哈希链裁决/熔断台账与原子 JSON 落盘导出
  - `zither_ab_probe`: 离线增益与护栏评测探针（显式空集与全负桶保护）
  - `halt_adjudication`: 停试裁决台（乱序分批补报合并、良性收尾裁决、幂等提交、复检撤回恢复、可执行优先排序、十万级验琴单有界内存核验）
- `configs/`: 种子正交实验层与技师灰地工艺策略配置
- `sample_data/`: 正常与脏数据/退化测试集
- `docs/`: `DESIGN.md` 与 `SPEC.md`
- `tests/`: 9 个独立模块单测及端到端测试

## 快速验证

运行全部单元测试（零第三方依赖）：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

运行命令行内置演示与脏数据退化测试：

```bash
PYTHONPATH=src python3 -m guqin_lacquer_ab.cli demo
PYTHONPATH=src python3 -m guqin_lacquer_ab.cli degraded
```

启动标准库 HTTP JSON 服务：

```bash
PYTHONPATH=src python3 -m guqin_lacquer_ab.server --host 127.0.0.1 --port 8000
```

## CLI 子命令

- `demo`: 执行完整正交分流、增益评分、台账哈希链与探针评测
- `degraded`: 加载脏数据样本演示文本清洗、极端 logits 数值稳定、OOD 拒判、开裂熔断与只读库兜底
- `dispatch`: 对单条古琴修补请求执行正交分流与推荐裁决
- `registry`: `list | publish | rollback | trip` 实验版本管理与熔断操作
- `probe`: 执行离线或准在线分片评测
- `halt`: `docket | report | retract | execute | verify` 停试裁决台操作（乱序补报合并、复检撤回、可执行停试与有界内存验琴单核验）

## HTTP API 端点

- `GET /healthz`: 服务健康状态、存储模式与当前 `config_hash`
- `GET /routes`: 路由清单
- `GET /api/guqin/experiments`: 查询当前生效及历史实验快照
- `POST /api/guqin/experiments/publish`: 乐观锁发布新实验配置版本
- `POST /api/guqin/experiments/rollback`: 回滚至历史版本号
- `POST /api/guqin/dispatch`: 接收古琴修补请求并返回正交分流裁决单与推荐技师
- `POST /api/guqin/guardrail/check`: 执行 SRM 与开裂/起翘率护栏检查并按需触发熔断
- `GET /api/guqin/ledger`: 读取 SHA-256 哈希链台账并校验链完整性
- `POST /api/guqin/probe`: 运行推荐增益与护栏分片评测
- `POST /api/guqin/halt/report`: 幂等提交工坊补报并返回可复查停试裁决单
- `POST /api/guqin/halt/retract`: 撤回错报并复检（误停恢复、仍裂警继续停）
- `POST /api/guqin/halt/execute`: 仅执行当前裁决可执行的停试
- `GET /api/guqin/halt/docket`: 可复查裁决台（可执行停试优先排序）
- `POST /api/guqin/halt/verify`: 十万级验琴单分批有界内存核验（峰值内存 < 整批回放八成）
