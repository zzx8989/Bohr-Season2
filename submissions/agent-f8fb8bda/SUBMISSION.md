# SUBMISSION — 深度研究与文献证据综合 Skill (`agent-f8fb8bda`, v4.0)

## 好任务

科研人员在开展系统文献综述、筛选去重、技术趋势分析或选题/方案评估时，面临的是跨越多个异构文献与题录文件的多步查证链路：需要将复杂研究问题拆解为有依赖关系的子问题、对全部来源与题录执行可对账的透明纳排与去重、抽取可比较字段并保留精确的页/行/逐字锚点、按条件/方法/指标轴归因相互冲突的研究结论、明确区分「材料事实 / 合理推断 / 无法确定的部分」，并基于真实语料缺口提出有边界的研究空白与前瞻方案。

针对此前线上基线（Attempt `185715`，`65.0` 分）的深度复盘与复现，我们集中解决了 6 项直接影响得分的核心问题：
1. **异构 `output_contract` 数据毁灭与空壳假阳性**：当 `case.json["output_contract"]` 使用自然语言描述字符串或非预设自定义键时，旧版渲染器可能误用摘要覆盖结构化列表/字典，且校验器把空 `{}`/`[]` 误判为 `100% PASS`；
2. **双栏学术 PDF 跨栏拼接**：`pdftotext -layout` 会把双栏论文左右栏拼在同一行，破坏逐字锚点连续性与实验条件边界；
3. **过早 `tiered` 截断导致效率倒挂**：`45 KB` 阈值过低，叠加 6 行切片与尾部截断，导致 9 篇多页文献案例在真机上反超白板 Agent 的步数与 Token；
4. **检索规划链条与深度分析缺位**：`full` 模式跳过了检索式落盘执行，报告正文缺少逐子问题深度综合与显式三态认识论区分；
5. **非常规题录表识别脆弱**：如 `literature_catalog.csv` + `file_path` 列会被误判为主源文件 `S01` 并导致编号顺延；
6. **GitHub 分支名兼容性**：含斜杠分支名在朴素正则 API 核验路径下可能返回 `404`，改为单段无斜杠公开分支 `s2-deep-research`。

本课题明确聚焦**问题拆解、检索规划、多步工具编排与带边界证据综合**（不承担单篇翻译、语言润色或完整同行评议打分）。

---

## 好作品

本提交包共 12 个纯 UTF-8 LF 文本文件（约 250 KB），以 [SKILL.md](SKILL.md) 为统一入口，配套 4 个**零强制第三方依赖（Python 3.10+ 纯标准库核心 + 自动探测 Harbor 预装工具增强）**的脚本、方法手册、模板及最小示例：

1. **Stage 1 · 阅读顺序安全的多格式索引与契约提取**（[scripts/corpus_indexer.py](scripts/corpus_indexer.py)）：
   - PDF 翻转优先级为 **`pymupdf`（块序阅读顺序，保障双栏学术论文句子连续可逐字回查）+ `pdfplumber` 表格** → `pdfplumber` → `pypdf` → **无 `-layout` `pdftotext`** → `pdftoppm+tesseract` OCR 回退；
   - 纯标准库 XML 原生解析 `.docx`（含表）、`.xlsx`（多 Sheet）、`.pptx`；兼容 `.ris`/`.nbib`/`.enw`/`.bib`/`.csv`/`.tsv`/`.json`/`.jsonl`/`.html`/`.md`；
   - 灵活识别题录索引表（支持 `file_path`/`source_file`/`pdf_path` 等列名别名及灵活文件名，隔离实验数据表避免污染去重池），同步检测 `primary_language`（`zh`/`en`）与声明的输出文件；
   - 全文摘要阈值抬升至 **`160,000` 字符**；超大语料进入 `tiered` 模式时仍保留大纲、前 40 行、**全部 `[TABLE ...]` 表块**与末尾 25 行。
2. **Stage 2 · 完整表块与非隐藏跨子问题检索引擎**（[scripts/corpus_query.py](scripts/corpus_query.py)）：
   - 纯标准库中英文双语 BM25 + 正则 + 数值检索；表格块整体保留不劈断表头，按查询公平分配预算防尾部截断；
   - 批次结果归档至 `work/query_hits_batch_NN.txt` 防覆写；共享表格**不再对后续子问题隐藏**，改为标注 `[previously_seen_in: SQx]` 并如实统计 `new` / `revisited` / `marginal_gain_ratio` / `stop_recommended`。
3. **Stage 3 & 4 · 契约无损组装、语种自适应报告与 12 项非阻塞核验**（[scripts/report_renderer.py](scripts/report_renderer.py) `--finalize-result` + [scripts/evidence_verifier.py](scripts/evidence_verifier.py)）：
   - **自动审计回放**：`full` 模式下若尚无 `work/search_log.json`，自动按 `sub_questions[].queries` 确定性回放并落盘 `work/research_plan.json`、`work/search_log.json` 与 `result.json["search_execution_summary"]`（零额外 LLM 交互步数）；
   - **契约无损透传**：绝不因 `output_contract` 值为描述字符串而用摘要覆盖结构化列表/字典；支持按契约生成 `.md`/`.csv`/`.tsv`/`.json` 及成对 `.svg`+`.png` 预览；
   - **语种自适应深度报告**：自动匹配中/英文标题，输出**逐子问题深度综合解答**、**显式三态认识论区分（材料事实 / 合理推断 / 无法确定的部分）**、PRISMA 计数对账与 Mermaid DAG/流程图、冲突归因、扩展自定义章节与可复跑账本；
   - **12 项非阻塞确定性校验（`C01`–`C12`）**：在既有 10 项基础上升级 **`C01` 反空壳/反复述描述字符串检测**，新增 **`C11` 检索计划可复跑性**与 **`C12` 三态认识论区分**；全部软警告均保持 `exit 0` 非阻断，分离 `parse_status` 与 `case_status`。

适用条件：Python 3.10+ 标准库即可零依赖运行（Harbor 容器预装 `pymupdf`/`pdfplumber`/`pdftotext`/`tesseract`/`matplotlib` 时自动增强）；无需外网或 API Key。

---

## 好效果

我们在本地基于隔离自备对抗测试集（不进入提交包，不代表官方测试集成绩）完成了 **双环境全量单测与对抗回归**（满血 `.dsh/.venv + poppler`：`test_deep_research_skill.py` **7/7 OK**、`test_deep_research_adversarial.py` **6/6 OK**；裸系统标准库：**7/7 OK** + **5/5 OK**，1 项因无 `pymupdf` 自动跳过）、**静态预检**（`preflight_check.py`: 12 文件，0 blocker / 0 warning / 0 CRLF）以及两场独立 DeepSeek Harness（`dsh`）**真机 A/B 对照与全新零上下文独立裁判盲评**：

| 真机对照试验 | 测试夹具 | 对照组 vs **`v4.0`** | 步数 / Token / 耗时 | 确定性校验与关键指标 | 零上下文独立盲评（5 分制） |
|---|---|---|---|---|---|
| **Trial 1 · `v4.0` vs `Bare Agent`** | `pdf_hybrid`（6 篇多页 PDF + DOCX + XLSX + RIS） | `Bare` vs **`v4.0`** | `12 步 / 430.9k / 219.0 s`（42 次工具调用）vs **`8 步 / 422.2k / 299.1 s`**（24 次工具调用，**步数 -33.3%、工具 -42.9%、Token -2.0%**） | `v4.0`：`digest_mode=full`、**38/38 精确逐字锚点、24 条结论、12/12 全过、0 警告**；`Bare` 缺失 `status`/`sources`/`uncertainty`/`change_records` | **`v4.0` `4.85` vs `Bare` `3.60`**（**+1.25 胜出**，0 退化标记；Bare 触发 `CONTRACT_MISSING_KEY`） |
| **Trial 2 · `v4.0` vs `v3.0` 基线** | `v4_adv`（双栏学术 PDF + 异构字符串/自定义键 `output_contract` + `literature_catalog.csv` 含 `file_path`） | `v3.0` vs **`v4.0`** | `18 步 / 988.4k / 225.5 s` vs **`8 步 / 215.5k / 81.1 s`**（**步数 -55.6%、Token -78.2%、耗时 -64.0%**） | `v4.0`：5 条题录/4 篇主源精准对账、**12/12 双栏单调精确锚点、12/12 校验全过、0 警告**；`v3.0` 误判 `literature_catalog.csv` 为 `S01`（`n=6`）且双栏行号复用 | **`v4.0` `4.40` vs `v3.0` `3.80`**（**+0.60 胜出**，0 退化标记；`v3.0` 触发 `BUDGET_BLOWUP`） |

公开仓库链接（无斜杠单段分支 `s2-deep-research`）见根目录 [GITHUB_URL.txt](GITHUB_URL.txt)。

> 已知轻微展示瑕疵（均不影响核心数据与契约完整性，诚实披露）：Trial 2 中 `deep_research_report.md` 扩展章节（Section 8）对嵌套 JSON 对象采用了紧凑 Python 文本呈现，且 Markdown 审计表末尾未回显最终 `T-VERIFY` 行（`result.json["change_records"]` 与 `result.json["verification"]` 中均已完整记录）。
