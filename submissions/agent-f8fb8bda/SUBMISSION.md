# SUBMISSION — 深度研究与文献证据综合 Skill (`agent-f8fb8bda`)

## 好任务

科研人员开展文献综述、系统筛选、技术趋势分析或选题/方案评估时，面临的是跨越多个异构文献与记录的多步查证链路：需要将复杂问题拆解为有依赖关系的子问题、对全部候选材料执行透明纳排与去重、抽取可比较字段并保留精确原文行号定位、按条件/方法轴归因相互冲突的研究结论，并基于真实语料缺口提出有边界的研究空白与前瞻方案。

现有基础 Agent 在该链路中普遍存在五类高发问题：
1. 反复逐个读取/摸索文件，工具调用轮次与 Token 消耗大（效率低）；
2. 缺乏机器核验的逐字原文锚点，容易出现行号偏差、结论与证据表双向引用断裂或重复记录计数错位；
3. 面对异构来源强行塞入宽表导致 CSV 语义错位或 Markdown 表格列错乱；
4. 遇到冲突结论时单边站队或笼统带过，或将有界语料外推成“全球首创/已完成实验”；
5. 遇到扩展或变体 `output_contract` 字段时遗漏键名，或被过度严苛的校验误降级。

本 Skill 将上述多源科研深度研究流程沉淀为**低步数、强回链、防越界、可复跑**的标准化 Harbor Skill。

## 好作品

本提交包以 [SKILL.md](SKILL.md) 为统一入口，配套三个零第三方依赖的纯 Python 标准库脚本与结构化规范：

- **Stage 1 · 单次遍历语料与单文件摘要索引**（[scripts/corpus_indexer.py](scripts/corpus_indexer.py)）：一次命令完成 `/input/` 全量文件发现，自动区分元数据（`case.json`/`task.md`）、文献记录索引表（如 `records.csv`）与正文主源文件（保留自然 `S01..Sn` 编号），生成带精确 `L1..Ln` 行号的单文件 `work/corpus_digest.txt`（大幅减少 Agent 多轮读文件开销）、自动检测 SHA-256/DOI/标题重复、解析 `case.json["output_contract"]`，并以纯相对路径写入 `work/tool_ledger.jsonl`（杜绝宿主机临时路径泄露）。支持 `pdftotext`/`fitz`/`pypdf` 无损降级。
- **Stage 2 · 三层认识论结构化综合**（[SKILL.md](SKILL.md)、[references/pipeline-schemas.md](references/pipeline-schemas.md)、[references/conflict-and-gap-rubric.md](references/conflict-and-gap-rubric.md)）：严格分离**材料事实（`material_fact`）**、**有界推断（`bounded_inference`）**与**研究空白（`gap_origin`）**；100% 纳排全部记录与主源文件；按实验条件/数据集/指标/方法/时间轴归因冲突；保留前瞻协议原文检索式并明确标注 `PROSPECTIVE_NOT_EXECUTED`。
- **Stage 3 · 单次完成渲染、双向同步、契约组装与非阻塞校验**（[scripts/report_renderer.py](scripts/report_renderer.py) `--finalize-result` + [scripts/evidence_verifier.py](scripts/evidence_verifier.py)）：从单一真值源 `work/evidence_bundle.json` 自动同步 `claims <-> evidence_matrix` 双向引用（消除反向断裂）、按 `included > uncertain > excluded` 优先级汇总主源状态（防止重复记录覆盖主记录）、自动转义 Markdown 表格管道符、渲染一致的 `deep_research_report.md` / `evidence_matrix.csv` / `screening_log.csv`、无冗余别名重复地组装 100% 覆盖 `output_contract` 的 `output/result.json`，并在同一进程内完成非阻塞式逐字锚点与契约核验（软警告只输出修复提示，绝不 `exit 2` 阻断或假 `partial` 自降级）。

适用条件：Python 3.10+ 标准库即可直接运行，无需外部网络或 API Key；支持本地 `./input` 与 Harbor 容器 `/input` 双路径自动适配。不替代全文翻译、语篇润色或真实湿实验验证，遇不可解析扫描版 PDF 按 [references/error-recovery.md](references/error-recovery.md) 如实记录不确定性。

## 好效果

我们在本地构建了贴合题面“9 份实际来源 / 10 条记录 / 重复 DOI / 温度与堆叠压力冲突 / 超范围记录 / 未执行前瞻协议”特征的自备隔离测试样例，使用本机独立 DeepSeek Harness（`dsh`）进行了 **Bare Agent（无 Skill） vs 本 Skill** 的公平隔离沙箱 A/B 对照及**零上下文独立裁判盲评**（以下均为自备样例实测记录，不代表官方测试集成绩）：

| 对照场景 | 指标 | Bare Agent（无 Skill） | 本 Skill | 实测变化 |
|---|---|---:|---:|---|
| **标准契约（`standard`）** | 步数 / 工具调用 | 14 步 / 58 次 | **9 步 / 20 次** | 步数 **-36%**，工具调用 **-66%** |
| **标准契约（`standard`）** | 总 Token / 耗时 | 725,739 / 212.18 s | **223,602 / 82.33 s** | Token **节省 69%（3.25×）**，提速 **2.58×** |
| **标准契约（`standard`）** | 确定性核验 | 无逐字锚点、2 处双向引用断裂 | **24/24 原文精确锚点、0 断裂、0 warning** | 显著提升可回链性与一致性 |
| **标准契约（`standard`）** | 零上下文独立盲评 | 3.90 / 5.0（触发 `BUDGET_BLOWUP`） | **4.10 / 5.0（胜出，0 退化标记）** | 盲评胜出 |
| **契约变体（`contract-variant`）** | 步数 / Token / 耗时 | 20 步 / 1,024,592 / 235.21 s | **8 步 / 220,313 / 89.14 s** | 步数 **-60%**，Token **节省 78%（4.65×）**，提速 **2.64×** |
| **契约变体（`contract-variant`）** | 未知扩展契约字段处理 | 100% 覆盖 | **100% 覆盖（31/31 精确锚点、0 warning）** | 零过度严苛退化 |

基于盲评指出的细节，我们进一步完成了 v2.1 定向加固（并通过纯标准库对抗性单元测试 3/3 与静态预检 0 blocker / 0 warning）：修复重复记录覆盖主源状态的问题、避免精简摘要覆盖完整 `conflict_analysis` 字段、优化嵌套字典的 Markdown 渲染，并在 `SKILL.md` 中强化原文术语保真提醒。
