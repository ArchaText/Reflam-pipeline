
# RefLAM Review Tools

Two browser-based, single-page review apps used for the human-review
stage of the RefLAM pipeline (Section 3.8 of the paper). Both run
entirely client-side — no server, no build step — open the `.html`
file directly in a browser.

| Tool | Use for |
|---|---|
| [`validate.html`](validate.html) | Full review — every line, every confidence level |
| [`validate_100.html`](validate_100.html) | Fast-path review — Confidence-100 lines/pages only |

They share the same UI, data format, and keyboard shortcuts.
`validate_100.html` is `validate.html` plus two extra filters built
specifically around the Confidence-100 rule (paper Section 3.7); it
does not do anything the general tool can't already do via manual
filtering — it just makes the common fast-review workflow a
one-click toggle instead of scanning the full line list by eye.

---

## `validate.html` — General Reviewer

Use this for full-corpus review, or any page/book where lines span a
range of confidence scores and need individual judgment calls
(the "detailed review" path — paper Section 3.8).

**Layout:**
- **Left panel** — scrollable line list for the current page. Each
  card shows line number, `main`/`margin` badge, OCR text, matched
  reference text, and confidence score (color-coded: red = miss,
  yellow = low, dim = mid, green = high).
- **Center panel** — reference (GT) context: the book's reference
  text scrolled to the region the selected line matched against, with
  the matched span highlighted. Useful for checking whether a match
  is contextually sane, not just string-similar.
- **Right panel, top** — edit box: OCR text (read-only) above an
  editable GT field. Corrections here become the released `gt_raw`.
- **Right panel, bottom** — the page image, zoomable, with a
  segmentation overlay when Seg mode is active (see below).

**Filters:** "⚡ Unreviewed only" — hide lines already marked
`_validated`, so repeated passes over a page only show what's left.

**Keyboard shortcuts:**

| Key | Action |
|---|---|
| `↑` / `↓` | Navigate line list |
| `Tab` | Jump to next problem line (no `gt_raw`, or confidence < 80 and not yet validated) |
| `A` | Approve current line |
| `D` | Delete current line (excluded from release; kept but flagged, not removed from the file) |
| `F` | Toggle "Unreviewed only" filter |
| `E` | Focus the GT edit box |
| `Ctrl+S` | Save / export |

**Segmentation editor ("📐 Seg" mode):** load a page's segmentation
JSON (from `line_segmentation.py`) alongside the dataset JSON to
correct line boxes directly on the image — drag corners to resize,
add new boxes, or delete misdetected ones. This is the same
correction path referenced in the paper's ~2% manual segmentation
fix rate (Section 3.2).

**Data in / out:** load a book's dataset JSON (from `reflam_pipeline.py`)
plus its page images (drag-and-drop or file picker). `Ctrl+S` /
"Export" either saves in place (if the browser granted file-system
write access) or downloads a corrected JSON.

---

## `validate_100.html` — Confidence-100 Fast Reviewer

Use this for the fast-confirmation path described in the paper:
reviewing lines whose alignment score is exactly 100 — which, under
Proposition 1 (the Confidence-100 rule), is a provable guarantee of
character-for-character normalized-string identity between OCR and
reference. The reviewer isn't re-reading the transcription; they're
confirming segmentation and glancing at the page for anything the
alignment metric couldn't see (hallucinated-but-coincidentally-matching
spans, wrong-book contamination, etc.).

Everything from `validate.html` is present — same panels, same
keyboard shortcuts, same segmentation editor — **plus two additional
filters**:

| Button | Effect |
|---|---|
| **💯 100% lines only** | Show only lines with `confidence === 100` in the current page's line list |
| **📄 Pages with 100%** | Hide pages from the page selector that contain zero confidence-100 lines |

Turning both on gets you a queue of exactly the lines the
Confidence-100 rule certifies — the ≈3,000 lines/hr path from the
paper's throughput measurement (Section 6.1). Turn them off (or just
use `validate.html`) to drop back into full review of everything else.

**Important:** this tool does not auto-accept anything. It only
changes what's *visible* — every line, at every confidence level,
including the ones filtered out of view, still requires an explicit
`A` (approve) before being marked reviewed. The filters exist to make
review *faster*, not to skip it — matching the paper's repeated point
that no annotation enters the dataset without human sign-off, even at
Confidence-100 (Section 3.7, "Important distinction").

---

## Which one should I use?

- **Page-validated (PV) books** (paper Section 6, Phase 1): use
  `validate.html` with filters off, or `validate_100.html` with
  filters off — every line on every page gets inspected regardless of
  confidence, so the extra filters aren't useful here.
- **Line-validated (LV) books** (paper Section 6, Phase 2): use
  `validate_100.html` with both filters on. This phase only retains
  confidence-100 main-text lines by construction — the fast-review
  filters are exactly the right lens for that policy, and reviewing
  sub-100 lines here is wasted effort since they're discarded either way.

---

## Data format

Both tools expect the same JSON structure produced by
`reflam_pipeline.py` — a flat array of line records:

```json
{
  "page_id": "book_19_page_037",
  "line_idx": 4,
  "line_type": "main",
  "gemini_raw": "...",
  "gt_raw": "...",
  "gt_lines_used": "112-113",
  "confidence": 100.0
}
```

Corrections made in either tool write back to `gt_raw` and set an
internal `_validated` flag on the record before export — this is what
`filter-btn`'s "Unreviewed only" and the review-progress counters in
the bottom bar track.

## Known gap

Neither tool currently persists a `gt_source` field distinguishing
reference-grounded lines from any OCR-fallback text (see the pipeline
README for why this matters, if `reflam_pipeline.py`'s `decide_gt`
path is in use for a given run). If you're using the pipeline version
*with* the hybrid GT fallback, consider adding that field to both
tools' line-card display so reviewers can see at a glance which lines
they're actually verifying against an independent reference versus
just confirming OCR output against itself.
