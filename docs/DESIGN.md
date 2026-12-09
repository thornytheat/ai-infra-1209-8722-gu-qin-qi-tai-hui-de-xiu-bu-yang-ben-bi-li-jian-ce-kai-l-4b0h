# 古琴漆胎灰地修补技师推荐正交分流与开裂熔断设计文档

## 1. 背景与业务目标

古琴面板修复中，老桐木与古杉木对灰地颗粒度、生漆配比以及荫房湿度极其敏感。如果同一张琴同时命中互相冲突的工艺实验（例如既改动鹿角霜粗细配比，又同时改变荫房加湿斜率），会导致漆胎内外收缩率失配，进而引发琴面细裂或灰地起翘。

本系统为工坊主管提供确定性正交分流、互斥优先级仲裁、分流均衡性（SRM）与开裂率在线监控、UTC 半开窗熔断回切、平滑增益评分与异常样本拒判，以及不可篡改的哈希链台账。

## 2. 模块边界与依赖有向无环图

系统由 9 个物理隔离的子包和顶层调度与存储入口组成：

1. `zither_req_router`：请求字符串清洗（去除 BOM、零宽字符、Emoji、全角数字归一）、工艺参数校验与 SHA-256 确定性取模分桶。
2. `urushi_ortho_matrix`：正交实验层映射、互斥域优先级仲裁（高优先级实验抢占冲突互斥域并记录被抑制实验）以及 `config_hash` 缓存失效响应。
3. `crackle_srm_watchdog`：皮尔逊卡方 SRM 检验（含不完全伽马函数求 p 值）与 Welford 单遍在线均值/方差统计（防大数相消与零方差除零）。
4. `peel_fault_breaker`：UTC 半开观察窗 `[start_utc, end_utc)` 校验、开裂/起翘/SRM 阈值熔断及传统鹿角霜工艺基线回切。
5. `guqin_uplift_eval`：平移 LogSumExp 与 Softmax（支持 `±500` 极端对数几率）以及 Helmholtz 自由能分布外（OOD）拒判。
6. `lacquer_exp_registry`：基于 `lacquer_wal_db` 的 SQLite WAL `BEGIN IMMEDIATE` 乐观锁版本发布、回滚、手动/自动熔断与只读路径降级，并在变更时向 `urushi_ortho_matrix`、`peel_fault_breaker`、`guqin_ab_ledger` 广播 `config_hash` 失效通知。
7. `guqin_ab_ledger`：SHA-256 链式防篡改裁决台账与 `NamedTemporaryFile + fsync + os.replace` 原子 JSON 导出。
8. `zither_ab_probe`：离线推荐增益与护栏评测探针，针对空相关集、空预测列表、全负分片返回明确状态码，避免静默零值或除零异常。
9. `halt_adjudication`：停试裁决台。合并乱序分批的工坊补报为整批口径样本，按良性收尾判定是否可提前停试，幂等提交、复检撤回恢复、可复查裁决单排序，以及十万级验琴单的有界内存流式核验。

`halt_adjudication` 仅复用 `crackle_srm_watchdog` 的 SRM/Welford 与 `peel_fault_breaker` 的 UTC 时间解析等公共门面，不穿透私有实现；它作为注册表订阅者随 `config_hash` 广播刷新队列政策。

顶层编排器 `dispatcher.py` 串联上述子包门面，各子包之间严禁跨层穿透私有实现，依赖图严格无环。

## 3. 核心数据流与并发一致性

1. **分流请求链路**：原始请求经 `zither_req_router` 规范化后，由 `urushi_ortho_matrix` 在当前生效的 `config_hash` 快照下完成正交层与互斥域仲裁；随后 `guqin_uplift_eval` 计算候选技师分布与自由能，若检测到分布外工况则拒绝实验加权并回落基线技师；同时询问 `peel_fault_breaker` 确认在当前 UTC 时刻未处于熔断状态；最终结果写入 `guqin_ab_ledger` 并签发带有前序哈希的裁决单。
2. **版本变更与跨模块失效传播**：`lacquer_exp_registry` 每次执行 `publish`、`rollback` 或 `trip` 时，均在 SQLite `BEGIN IMMEDIATE` 事务内校验 `expected_version == current_version`（冲突时抛出版本冲突并回滚）。提交成功后生成新 `config_hash`，向已注册的三个下游服务同步广播 `invalidate_cache(config_hash, version, snapshot)`，保证所有分流器、熔断器与台账视图在单次调用内完成一致切换。
3. **停试裁决链路**：工坊补报经 `halt_adjudication` 幂等入账并合并为整批口径；当存在未报工坊时，按"未报只补健康琴"的良性收尾估算裂警是否仍成立，仅留下不可逆的成片开裂立即停试，其余暂缓等待；复检撤回错报后重新裁决，误停恢复、仍告警继续停；执行决定写入哈希链台账并抑制对应实验层槽位。
4. **只读磁盘降级**：当数据库父路径被常规文件阻断或目录不可写导致 SQLite 打开失败时，`lacquer_wal_db` 自动切换至内存种子只读模式（`readonly_fallback`），保障只读分流查询不中断，同时对写操作返回显式只读拒绝错误。

## 4. 数值稳定与护栏数学策略

- **极端 Logits 稳定性**：所有指数运算先减去最大缩放对数几率 `m = max(z_i / T)`，再做 `exp(z_i / T - m)`，彻底消除 `exp(500)` 上溢与 `exp(-500)` 全零下溢。
- **单遍方差稳健性**：采用 Welford 递推更新 `mean` 与 `m2`，并支持 Chan 并行方差合并，避免大基数偏移下的灾难性精度丢失及 `n < 2` 或恒定序列引发的除零。
- **UTC 半开区间语义**：观察窗口与工艺维护窗口一律强制转换至 UTC 并使用 `start_utc <= ts < end_utc` 判定，边界右端点排除，杜绝跨时区或正点重叠误判。

## 5. 运行、部署与观测

服务通过 Python 3.11 标准库 `ThreadingHTTPServer` 暴露 JSON API（含 `/healthz` 与 `/routes`），容器镜像仅依赖 `python:3.11-slim` 与标准库，支持 `arm64` 与 `x86_64` 无差异直接运行。
