# RefLAM: Reference-Grounded Line Annotation for Historical Arabic Manuscripts

[![License: CC BY-NC-SA 4.0](https://img.shields.io/badge/License-CC%20BY--NC--SA%204.0-lightgrey.svg)](https://creativecommons.org/licenses/by-nc-sa/4.0/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![Paper](https://img.shields.io/badge/paper-PDF-red.svg)](docs/RefLAM.pdf)

**RefLAM** turns manuscript page images and an existing clean reference transcription into
validated, line-level OCR training data — without ever bypassing human review. It powers
**AraMS-28k**, a 14-book, 3,043-page, ~28k-line dataset of genuine historical Arabic
manuscripts with explicit main/margin layout annotation.

> 📄 Full method, proofs, and evaluation: [`docs/RefLAM.pdf`](docs/RefLAM.pdf)

---

## Why this exists

Line-level HTR training data for historical Arabic manuscripts is either hand-annotated
(accurate, ~40 lines/hour) or produced by unreliable OCR-to-reference alignment that hasn't
been extended to multi-script, two-zone (main + margin) manuscript layouts with any
correctness guarantee.

RefLAM combines:
- A vision-capable **MLLM** (Gemini) for zero-shot, layout-tagged OCR of a full page
- A **diacritic-agnostic fuzzy alignment engine** that grounds every OCR line in a
  contiguous span of a pre-existing clean reference transcription
- A proven **Confidence-100 rule**: a maximal alignment score is not a heuristic — it is a
  provable guarantee of character-for-character normalized-string identity. This is what
  lets reviewers triage lines instead of transcribing them from scratch.

**Result:** a measured **75× throughput gain** over manual annotation (3,000 vs. 40
lines/hour) on fully-validated books, with **zero human oversight sacrificed** — every line,
at every confidence level, is still reviewed by a person before release.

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

---

## Repository structure

```
reflam/
├── README.md
├── LICENSE
├── requirements.txt
├── .env.example              # GEMINI_API_KEYS=key1,key2,key3
├── .gitignore
├── reflam_pipeline.py        # the full pipeline: OCR call, normalization,
│                              #   page-anchor detection, fuzzy line alignment,
│                              #   hybrid GT decision, output writing
├── review_tool/               # browser-based human review app
├── docs/
│   ├── RefLAM.pdf             # paper
│   └── dataset_card.md        # AraMS-28k datasheet
└── data/                       # gitignored — books not redistributed raw
    ├── raw/
    ├── ground_truth/
    └── output/
```

## Installation

```bash
git clone https://github.com/<you>/reflam.git
cd reflam
pip install -r requirements.txt
cp .env.example .env   # add your GEMINI_API_KEYS
```

## Usage

```bash
python reflam_pipeline.py \
  --gt-file data/ground_truth/book_19.txt \
  --image-dir data/raw/book_19_pages \
  --output-dir data/output/book_19
```

Each page produces:
- `page_lines.txt` — raw Gemini OCR output
- `page_gt_aligned.txt` — aligned reference text per line
- `alignment.txt` — human-readable per-line match report with confidence scores
- `line_XXX.gemini.txt` / `line_XXX.gt.txt` — per-line pairs
- `ArMan_8K_dataset.json` — the full structured dataset for the book

A run-level summary table (per-book and global averages, median confidence, drift) is
written to `alignment_report.txt`.

---

## The Confidence-100 rule

Under the indel (LCS-based) similarity ratio used for line alignment, a score of exactly
100 is **provably equivalent** to character-for-character identity between the normalized
OCR line and the normalized reference span — not just "very similar." This was audited
manually across all 14 books: **zero errors found.** It's what allows the review tool to
treat a 100 score as "verify segmentation only" rather than "re-read the line."

## Dataset: AraMS-28k

| Property | Value |
|---|---|
| Books | 14 |
| Total pages | 3,043 |
| Main-text lines | 27,969 |
| Margin lines | 131 |
| Scripts | Naskh, Ruqʿah, Maghrebi |
| Margin anchor coverage | ≈70% |
| Train / val / test split | 9 / 2 / 3 books |
| License | CC BY-NC-SA |

Full per-book breakdown and layout schema (`line_type`, `insertion_anchor`, `rotation`,
`box`) are in [`docs/dataset_card.md`](docs/dataset_card.md).

## Baseline results

Kraken and HATFormer, both pretrained on Muharaf, finetuned on AraMS-28k:

| Model | Overall CER |
|---|---|
| Kraken | 13.08% |
| HATFormer | 26.74% |

## Limitations

- Requires a clean reference transcription to already exist for the target book.
- ~30% of margin lines could not be confidently anchored to a main-text insertion point.
- The line aligner is greedy, not globally optimal.
- Relies on a proprietary MLLM (Gemini); mitigated via response caching and a narrow I/O
  contract designed to accept an open-source substitute.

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

Code: MIT (TODO: confirm). Dataset (AraMS-28k): CC BY-NC-SA 4.0.
