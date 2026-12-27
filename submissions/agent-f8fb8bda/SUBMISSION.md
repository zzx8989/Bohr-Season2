# SUBMISSION — 深度研究与文献证据综合 Skill (`agent-f8fb8bda`, v3.0)

## 好任务

科研人员在开展系统文献综述、筛选去重、技术趋势分析或选题/方案评估时，面临的是跨越多个异构文献与题录文件的多步查证链路：需要将复杂研究问题拆解为有依赖关系的子问题、对全部来源与题录执行可对账的透明纳排与去重、抽取可比较字段并保留精确的页/行/逐字锚点、按条件/方法/指标轴归因相互冲突的研究结论，并基于真实语料缺口提出有边界的研究空白与前瞻方案。

现有基础 Agent 在该链路中普遍存在六类高发问题：
1. **问题拆解停在表层**：仅改写关键词，缺少前置/并行/综合波次与无环依赖（DAG）；
2. **检索与读文低效重复**：逐个读文件消耗大量轮次与 Token，面对多页 PDF 大语料时易撑爆上下文，多个子问题重复检索同一批段落；
3. **异构格式与故障恢复脆弱**：缺少 PDF 表格/扫描件 OCR 回退或 `.docx`/`.xlsx`/`.ris` 解析，工具调用不留参数与返回账本，失败后不可定位恢复；
4. **证据表与正文脱节、数值漂移**：结论句缺少逐字原文锚点，存在双向引用断裂、数值抄写偏差或 PDF 页码越界；
5. **冲突与空白流于套话**：遇到分歧单边站队或笼统写“尚存争议”，研究空白脱离语料证据，甚至把前瞻方案误写为已完成实验或“全球首创”；
6. **契约与状态失配**：遗漏 Harbor 必需基础字段（`status`/`sources`/`uncertainty`/`change_records`）或自定义 `output_contract` 字段，或被过度严苛校验误降级为 `partial`。

本课题明确聚焦**问题拆解、检索规划、多步工具编排与带边界证据综合**（不越界承担单篇全文翻译、语言润色或完整同行评议方法学打分），将其沉淀为可复跑、强回链、防退化的 Harbor Skill。

---

## 好作品

本提交包共 12 个纯 UTF-8 LF 文本文件（约 215 KB），以 [SKILL.md](SKILL.md) 为统一入口，配套 4 个**零强制第三方依赖（Python 3.10+ 纯标准库核心 + 自动探测 Harbor 预装工具增强）**的脚本、方法与恢复手册、可复用 JSON 模板及最小示例：

1. **Stage 1 · 多格式单次索引与分级摘要**（[scripts/corpus_indexer.py](scripts/corpus_indexer.py)）：
   - 一次遍历 `/input/`，区分元数据（`case.json`/`task.md`）、题录索引表（`.csv`/`.tsv`/`.ris`/`.nbib`/`.enw`/`.bib`/`.json`）与正文主源文件（保留自然 `S01..Sn` 编号），自动检测 SHA-256 / DOI / 标题重复；
   - **全格式覆盖**：PDF 自动级联 `pdftotext -layout` → `pdfplumber` 表格抽取 → `pymupdf`/`fitz` → `pypdf` → `pdftoppm+tesseract` 扫描件 OCR 回退（输出精确 `--- PAGE P ---` 标记与真实总页数）；纯标准库 XML 原生解析 `.docx`（含表）、`.xlsx`（含多 Sheet）与 `.pptx`；
   - **自适应双模式摘要**：小语料（≤45 KB）直出全量行号摘要 `work/corpus_digest.txt`（保持 ≤8–10 步快路径）；大语料自动切换 `digest_mode="tiered"`（输出目录/首页摘要/表头索引），防止多页 PDF 撑爆上下文；
   - **状态分离**：独立记录 `ingestion_status`（即 `parse_status`: `ok / partial / failed`），绝不捏造不可读扫描 PDF 内容。
2. **Stage 2 · 纯标准库 BM25 定向检索与跨子问题去重**（[scripts/corpus_query.py](scripts/corpus_query.py)）：
   - 当 `digest_mode="tiered"` 时按 DAG 拓扑波次批量检索，支持中英文双语分词、正则与数值指标过滤；
   - 自动去重跨子问题已命中的段落，计算 top-K 边际信息增益（`marginal_gain_ratio`）与停止建议（`stop_recommended`），单调累计写入 `work/search_log.json` 与 `work/tool_ledger.jsonl`（纯相对路径，杜绝宿主机临时路径泄漏）。
3. **Stage 3 & 4 · 单一真值渲染、PRISMA 对账与 10 项自证校验**（[scripts/report_renderer.py](scripts/report_renderer.py) `--finalize-result` + [scripts/evidence_verifier.py](scripts/evidence_verifier.py)）：
   - 自动同步 `claims <-> evidence_matrix` 双向引用（`link_asymmetry_count == 0`），按 `included > uncertain > excluded` 优先级保护主源状态不被重复记录覆盖；
   - 在 `deep_research_report.md` 中内嵌同源计算的 **PRISMA 计数对账表 + Mermaid 筛选流程图 + 子问题 DAG 图 + 可复跑工具与检索审计附录**；同步输出无 BOM UTF-8 `evidence_matrix.csv` / `screening_log.csv`；
   - **动态契约与成对图表预览**：自动同步 `case.json` 要求的自定义文件名；仅当契约要求图表或显式启用 `--emit-diagram` 时生成矢量 `.svg` 并**强制成对渲染真实 `.png` 预览**（杜绝孤立 `.svg` 扣分）；
   - **10 项非阻塞确定性校验并内嵌 `result.json["verification"]`**：覆盖合同覆盖（`C01`）、PRISMA 计数对账（`C02`）、逐字原文锚点（`C03`）、**科学数值溯源（`C04`）**、**PDF 页码边界与对齐（`C05`）**、主张回链对称与排除源隔离（`C06`）、**子问题 DAG 无环与覆盖（`C07`）**、**反套话冲突归因（`C08`）**、空白来源与反越界声明（`C09`）、占位符/路径卫生与成对预览（`C10`）；分离 `parse_status` 与 `case_status`，软警告仅输出修复提示、永不以 `exit 2` 阻断或误降级 `partial`。

适用条件：Python 3.10+ 标准库即可零依赖运行（Harbor 容器预装 `pdftotext`/`pdfplumber`/`pymupdf`/`tesseract`/`matplotlib` 时自动增强）；无需外网或 API Key；自动适配 `/input` 与 `./input` 路径。

---

## 好效果

我们在本地基于真实多格式自备隔离测试集（均不进入提交包，不代表官方测试集成绩），完成了**双环境对抗单测**（满血 `.dsh/.venv + poppler` 与裸系统标准库双环境 7/7 全绿，含强制阻断所有第三方库回归测试）、**静态预检**（`preflight_check.py`: 12 文件，0 blocker / 0 warning / 0 CRLF）以及本机独立 DeepSeek Harness（`dsh`）**真机 A/B 对照与零上下文独立裁判盲评**：

| 真机测试场景 | 对照组 | 耗时 / 步数 / Token | 确定性核验与契约覆盖 | 零上下文独立盲评（5 分制） |
|---|---|---|---|---|
| **Trial A · 标准 9 源 / 10 记录固态电解质语料** | `v2.1` 基线 vs **`v3.0`** | `111.39 s` / 8 步 / 236k vs **`92.28 s`** / 11 步 / 379k（墙钟提速 **17%**） | `v3.0`：**10/10 校验全过、0 warning**，28/28 精确锚点；`C04` 实战拦截 1 处未在原文出现的约束数值混入并单步自修复；`v2.1` 漏出排除源与未校数值 | **`v3.0` `4.35` vs `v2.1` `3.40`**（**+0.95 胜出**，0 退化标记） |
| **Trial B · 多页含表 PDF + DOCX + XLSX + RIS 分级大语料（>45 KB）** | `Bare Agent` vs **`v3.0`** | `192.91 s` / 14 步 / 610k vs **`139.62 s`** / 16 步 / 613k（提速 **27.6%**，工具调用 `-12.5%`） | `v3.0`：自动触发 `tiered` 模式 + `corpus_query.py` 检索去重，**43/43 精确锚点、0 数值失配、0 PDF 页码越界、10/10 全过**；`Bare` 缺失 4/5 Harbor 必需顶层键且无逐字锚点 | **`v3.0` `4.45` vs `Bare` `3.20`**（**+1.25 胜出**，0 退化标记；Bare 触发 `CONTRACT_MISSING_KEY`） |
| **Trial C · 扫描不可读 PDF + 动态成对图表契约（`prisma_flow.svg`）** | **`v3.0` 故障注入** | **`52.88 s` / 7 步 / 142k** | 如实识别无文字层扫描件（零捏造，`parse_status=partial`），自动产出全部 8 个文件含 `synthesis_report.md`、`evidence_table.csv` 与成对 `prisma_flow.svg`+`prisma_flow.png`，**10/10 全过** | 故障降级与动态契约 100% 达标 |

针对两份独立盲评指出的 3 处细微日志/展示瑕疵（PRISMA 非重复排除明细口径、`result.json["change_records"]` 追加最终 `T-VERIFY` 记录、`corpus_query.py --reset-log` 仅清去重缓存而保留单调 `runs[]` 与 `T-QUERY-NN` 编号），已完成根因定向修复并通过双环境回归单测验证。
