# Deep Research & Literature Evidence Synthesis Skill (`agent-f8fb8bda`)

A reusable Harbor-compatible Agent Skill for structured multi-step deep research, systematic screening, exact-source evidence backtracking, conflict attribution, and bounded literature synthesis.

---

## 1. Purpose & Design Highlights

Standard LLM agents attempting multi-source literature synthesis frequently suffer from:
1. High tool-call and token overhead from inspecting files one by one;
2. Prose conclusions disconnected from verifiable file/line locators or broken claim-to-evidence reverse links;
3. Duplicate bibliographic records distorting screening counts or overwriting primary source inclusion status;
4. Hand-waving conflicting findings ("remains controversial") or over-claiming global novelty/unexecuted experiments;
5. Dropping or truncating fields required by `case.json["output_contract"]`.

This Skill resolves all five failure modes through a **three-stage fast pipeline backed by three zero-dependency pure-stdlib Python scripts**:

| Component | Path | Role |
|---|---|---|
| **Skill Playbook** | [SKILL.md](SKILL.md) | 3-stage fast pipeline (`<=8` target steps), dynamic `<SKILL_DIR>` resolution, anti-overclaim & anti-over-strictness rules |
| **Corpus & Digest Indexer** | [scripts/corpus_indexer.py](scripts/corpus_indexer.py) | Single-pass file discovery separating metadata, record indexes (`records.csv`), and primary sources; generates consolidated line-numbered `work/corpus_digest.txt`, detects SHA-256/DOI/title duplicates, parses `case.json` contract, and logs relative-path ledger entries |
| **SSOT Renderer & Finalizer** | [scripts/report_renderer.py](scripts/report_renderer.py) | Single-shot `--finalize-result`: auto-syncs bidirectional `claims <-> evidence_matrix` links, preserves primary source inclusion precedence over duplicates, escapes Markdown pipes, renders `deep_research_report.md` / `evidence_matrix.csv` / `screening_log.csv`, assembles contract-complete `output/result.json`, and invokes `evidence_verifier` in-process |
| **Grounding & Contract Verifier** | [scripts/evidence_verifier.py](scripts/evidence_verifier.py) | Non-blocking automated verification of verbatim anchors against extracted source text, 100% primary source screening coverage, bidirectional symmetry, overclaim/temp-path leak checks, and `output_contract` key coverage |
| **References, Templates & Example** | [references/pipeline-schemas.md](references/pipeline-schemas.md), [references/conflict-and-gap-rubric.md](references/conflict-and-gap-rubric.md), [references/error-recovery.md](references/error-recovery.md), [templates/research_plan_template.json](templates/research_plan_template.json), [templates/evidence_bundle_template.json](templates/evidence_bundle_template.json), [examples/minimal_example.md](examples/minimal_example.md) | Reusable schemas, conflict/gap rubric, failure recovery playbook, JSON templates, and clearly labeled illustrative walkthrough |

---

## 2. Requirements & Installation

- **Mandatory dependencies**: Python 3.10+ standard library only (`pip install` is **not** required).
- **Optional PDF tools** (auto-detected if PDF inputs are provided): `pdftotext` (Poppler), `pypdf`, `PyPDF2`, or `fitz` (PyMuPDF); `pdftoppm` + `tesseract` for scanned PDF OCR fallback.
- **No external network calls or API keys** are required by the scripts.

---

## 3. Quick Invocation

```bash
# Stage 1: Single-pass index + consolidated line-numbered corpus_digest.txt
python scripts/corpus_indexer.py --input-dir /input --work-dir /app/work

# Stage 2: Read /app/work/corpus_digest.txt and write /app/work/evidence_bundle.json per SKILL.md

# Stage 3: Single-shot sync, render Markdown/CSV, assemble output/result.json, and verify
python scripts/report_renderer.py \
  --bundle /app/work/evidence_bundle.json \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output \
  --finalize-result
```

---

## 4. Scope & Limitations

- Grounded strictly in the provided input corpus; never claims global literature completeness, global novelty, or completed unexecuted experiments.
- Does not replace full-text translation, copyediting, or domain-specific wet-lab/clinical validation.
- Scanned image-only PDFs without an installed OCR tool are explicitly logged as unreadable in `uncertainty` rather than guessed.
