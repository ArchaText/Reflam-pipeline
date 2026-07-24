# RefLAM

**Reference-Grounded Line Annotation for Historical Manuscripts**

[![License: CC BY-NC-SA 4.0](https://img.shields.io/badge/License-CC%20BY--NC--SA%204.0-lightgrey.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/)
[![Paper](https://img.shields.io/badge/paper-PDF-red.svg)](docs/RefLAM.pdf)

RefLAM turns manuscript page images and an existing clean reference
transcription into validated, line-level OCR training data — without
ever bypassing human review. It powers
[**AraMS-28k**](https://github.com/ArchaText/AraMS-28k-Dataset), a 14-book,
3,043-page dataset of genuine historical Arabic manuscripts with
explicit main/margin layout annotation.

📄 Full method, proofs, and evaluation: [`docs/RefLAM.pdf`](docs/RefLAM.pdf)

---

## Why this exists

Line-level HTR training data for historical Arabic manuscripts is
either hand-annotated (accurate, but ~40 lines/hour) or produced by
OCR-to-reference alignment methods that haven't been extended to
multi-script, two-zone (main + margin) manuscript layouts with any
correctness guarantee.

RefLAM combines:

- A vision-capable MLLM (Gemini) for zero-shot, layout-tagged OCR of a full page.
- A diacritic-agnostic fuzzy alignment engine that grounds every OCR
  line in a contiguous span of a pre-existing clean reference transcription.
- **The Confidence-100 rule**: a maximal alignment score is not a
  heuristic — it is a provable guarantee of character-for-character
  normalized-string identity (see `docs/confidence_100_proof.md`).
  This is what lets reviewers *triage* lines instead of transcribing
  them from scratch.

**Measured result:** a 75× throughput gain over manual annotation
(3,000 vs. 40 lines/hr) on fully page-validated books, with zero human
oversight sacrificed — every line, at every confidence level, is still
reviewed by a person before release.

---

## Pipeline overview

```
Manuscript image ─┬─► Line segmentation (Kraken, Muharaf-pretrained) ─► cropped line images
                   │
Clean reference ──┼─► Gemini OCR (full page, layout-tagged) ─► ordered OCR lines
   transcription   │
                   ▼
            ┌───────────────────────────────┐
            │   Fuzzy alignment core        │
            │   1. Page anchor search       │
            │   2. Per-line fuzzy alignment │
            │   3. Confidence scoring       │
            └───────────────────────────────┘
                   │
                   ▼
      Automatic pairing (GT text + image + score)
             │                      │
       score = 100%            score < 100%
             │                      │
     Fast human review      Detailed human review
     (~3,000 lines/hr)         (manual correction)
             │                      │
             └────────┬─────────────┘
                       ▼
              Dataset store (JSON + images)
```

Full stage-by-stage detail (page-anchor detection, greedy windowed
alignment, thresholds) is in `docs/RefLAM.pdf`, Section 3.

---

## Repository Structure

```
reflam/            — pipeline package (segmentation, OCR, normalize, align, confidence)
tools/review_tool/  — browser-based human review app
prompts/            — versioned Gemini OCR prompt(s)
configs/            — alignment thresholds and pipeline settings
docs/               — paper, pipeline overview, proof of the Confidence-100 rule
examples/           — end-to-end usage notebook
tests/              — unit + regression tests, including the Confidence-100 guarantee
```

---

## Installation

```bash
git clone https://github.com/ArchaText/reflam-pipeline.git
cd reflam-pipeline

python -m venv venv
source venv/bin/activate
pip install -r requirements.txt

cp .env.example .env    # add your GEMINI_API_KEYS
```

## Usage

```bash
python -m reflam.pipeline \
  --gt-file data/ground_truth/book_19.txt \
  --image-dir data/raw/book_19_pages \
  --output-dir data/output/book_19 \
  --config configs/default.yaml
```

Each page produces:

| File | Contents |
|---|---|
| `page_lines.txt` | raw Gemini OCR output |
| `page_gt_aligned.txt` | aligned reference text per line |
| `alignment.txt` | human-readable per-line match report with confidence scores |
| `line_XXX.gemini.txt` / `line_XXX.gt.txt` | per-line pairs |
| `ArMan_8K_dataset.json` | full structured dataset for the book |

A run-level summary (per-book and global averages, median confidence,
drift) is written to `alignment_report.txt`.

---

## The Confidence-100 Rule

Under the indel (LCS-based) similarity ratio used for line alignment,
a score of exactly 100 is **provably equivalent** to
character-for-character identity between the normalized OCR line and
the normalized reference span — not just "very similar." This is what
allows the review tool to treat a 100 score as *"verify segmentation
only"* rather than *"re-read the line."*

- Formal statement + proof: `docs/confidence_100_proof.md` (Proposition 1)
- Empirically audited across all books in a dedicated confirmation
  tool: zero observed errors (see paper Section 3.7)
- Regression test: `tests/test_confidence_rule.py`

**Important:** RefLAM does not auto-accept confidence-100 lines. The
rule lets a reviewer move fast — it never bypasses inspection.

---

## Throughput

| Method | Lines / person-hour |
|---|---|
| Manual baseline (full transcription + bbox) | ~40 |
| RefLAM, confidence-100 lines (fast review) | ~3,000 |
| **Speedup** | **75×** |

See `docs/RefLAM.pdf`, Section 6.1, for the full measurement
methodology and the comparison against prior-art throughput estimates.

---

## Dataset: AraMS-28k

RefLAM was used to construct **AraMS-28k**. See the
[dataset repository](https://github.com/your-org/arams-28k) for
download links, schema, and statistics.



| Property | Value |
|---|---|
| Books | 14 |
| Total pages | 3,043 |
| Main-text lines | 27,969 |
| Margin lines | 695 |
| Scripts | Naskh, Ruq'ah, Maghrebi |
| Margin anchor coverage | ~30% |
| Train / val / test split | 9 / 2 / 3 books |
| License | CC BY-NC-SA 4.0 |

---

## Limitations

- Requires a clean reference transcription to already exist for the target book.
- ~30% of margin lines could not be confidently anchored to a main-text insertion point.
- The line aligner is greedy, not globally optimal.
- Relies on a proprietary MLLM (Gemini); mitigated via response
  caching and a narrow I/O contract designed to accept an open-source
  substitute.

---

## Citation

```bibtex
@misc{reflam2026,
  title  = {RefLAM: A Reference-Grounded Line Annotation Pipeline for Historical Arabic Manuscripts},
  author = {TODO: Your Name},
  year   = {2026},
  note   = {arXiv preprint}
}
```

## License

Code: MIT. Dataset (AraMS-28k): CC BY-NC-SA 4.0.
