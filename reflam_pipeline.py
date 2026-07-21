"""
RefLAM Pipeline — Reference-Grounded Line Annotation for Historical Arabic Manuscripts.

Implements the RefLAM pipeline described in the accompanying paper: MLLM (Gemini)
structured OCR of manuscript page images, diacritic-agnostic normalization, page-anchor
detection, and greedy fuzzy line alignment against a clean reference transcription,
producing a hybrid ground-truth JSON dataset with per-line confidence scores.

See docs/RefLAM.pdf for the full method and the Confidence-100 rule (Proposition 1).
"""

import os, re, json, time, base64, logging, statistics, argparse
from io import BytesIO
from pathlib import Path
from dataclasses import dataclass, asdict
from typing import List, Tuple, Optional, Dict

import requests
from PIL import Image
from rapidfuzz import fuzz
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("ArMan-8K")

# ── API KEY ROTATION ──────────────────────────────────────────────────────────
_raw_keys = os.environ.get("GEMINI_API_KEYS", "")
API_KEYS: List[str] = [k.strip() for k in _raw_keys.split(",") if k.strip()]

if not API_KEYS:
    single = os.environ.get("GEMINI_API_KEY", "")
    if single:
        API_KEYS = [single]

_key_index = 0
_key_failures: Dict[str, int] = {}
MAX_KEY_FAILURES = 3

def get_current_key() -> Optional[str]:
    global _key_index
    attempts = 0
    while attempts < len(API_KEYS):
        key = API_KEYS[_key_index]
        if _key_failures.get(key, 0) < MAX_KEY_FAILURES:
            return key
        _key_index = (_key_index + 1) % len(API_KEYS)
        attempts += 1
    return None

def rotate_key(failed_key: str, reason: str = ""):
    global _key_index
    _key_failures[failed_key] = _key_failures.get(failed_key, 0) + 1
    failures = _key_failures[failed_key]
    log.warning(
        f"  [KEY ROTATION] Key ...{failed_key[-6:]} failed "
        f"({failures}/{MAX_KEY_FAILURES}){': ' + reason if reason else ''}. "
        f"Rotating to next key."
    )
    _key_index = (_key_index + 1) % len(API_KEYS)

def reset_key_failure(key: str):
    if key in _key_failures:
        _key_failures[key] = 0
# ─────────────────────────────────────────────────────────────────────────────

GEMINI_MODEL   = "gemini-3-flash-preview"
GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

IMG_QUALITY   = 90
MAX_IMG_WIDTH = 1600
MAX_RETRIES   = 4
RETRY_DELAY   = 5

MIN_CONFIDENCE       = 72.0
GT_TRUST_THRESHOLD   = 80.0   # below this → use Gemini OCR as GT
LENGTH_MISMATCH_WORDS = 1     # word count differs by >= this → use Gemini OCR as GT
MIN_OCR_CHARS        = 4
DEBUG_ALIGNMENT      = False

WORD_SEARCH_WINDOW = 350
WINDOW_TOLERANCE   = 4
LOOKBACK_WORDS     = 20

ANCHOR_LINES       = 5
ANCHOR_WINDOW_SIZE = 30
ANCHOR_MIN_SCORE   = 50
ANCHOR_LOOKBACK    = 5
MAX_LINES_PER_PAGE = 80
ANCHOR_FULL_SCAN   = True

GEMINI_PROMPT = """You are performing OCR on a handwritten Arabic manuscript page.

The page has TWO types of text:
1. MAIN TEXT: the regular lines of text in the center/body of the page.
2. MARGIN TEXT: text written in the margins (sides, top, bottom), often sideways or squeezed in.

Rules:
1. Output EXACTLY the Arabic text as it appears — do NOT summarize or paraphrase.
2. Do NOT add commentary or explanation.
3. For MAIN TEXT: output each physical line as one line in order top to bottom. No numbering.
4. For MARGIN TEXT: prefix with [هامش] tag only.
   Example: [هامش] وقال ابن فارس في هذا الباب
5. Output all main lines first (top to bottom), then margin lines at the end.
6. If there is no margin text, just output the main lines.
7. Do not add any english writing or any explanation with the output

Return ONLY the Arabic text. No introduction. No numbering. No extra text."""

# Arabic normalisation
_TASHKEEL = re.compile(r'[\u064b-\u065f\u0670]')
_TATWEEL  = re.compile(r'\u0640')

def normalize_arabic(text: str) -> str:
    text = _TASHKEEL.sub('', text)
    text = _TATWEEL.sub('', text)
    text = re.sub(r'[أإآٱ]', 'ا', text)
    text = text.replace('ى', 'ي').replace('ة', 'ه')
    text = re.sub(r'[^\u0600-\u06ff\s\d]', '', text)
    return re.sub(r'\s+', ' ', text).strip()

# ── HYBRID GT DECISION ────────────────────────────────────────────────────────
def decide_gt(ocr_text: str, gt_candidate: str, score: float, matched: bool) -> Tuple[str, str]:
    """
    Returns (final_gt_text, gt_source) where gt_source is 'gt_file' or 'gemini'.

    Rules (in priority order):
      1. No match at all (miss)           → gemini
      2. Score < GT_TRUST_THRESHOLD       → gemini
      3. Word count mismatch > 30%        → gemini
      4. Otherwise                        → gt_file
    """
    if not matched or score <= 0:
        return ocr_text, "gemini"

    if score < GT_TRUST_THRESHOLD:
        return ocr_text, "gemini"

    ocr_words = ocr_text.split()
    gt_words  = gt_candidate.split()
    n_ocr, n_gt = len(ocr_words), len(gt_words)
    if abs(n_ocr - n_gt) >= LENGTH_MISMATCH_WORDS:
        log.debug(
            f"  [HYBRID] Length mismatch: ocr={n_ocr}w gt={n_gt}w → using gemini"
        )
        return ocr_text, "gemini"

    return gt_candidate, "gt_file"
# ─────────────────────────────────────────────────────────────────────────────

# FLAT WORD INDEX
def build_flat_index(gt_lines: List[str]) -> Tuple[List[str], List[str], List[int]]:
    flat_raw, flat_norm, word_to_line = [], [], []
    for line_idx, line in enumerate(gt_lines):
        raw_words  = line.split()
        norm_words = normalize_arabic(line).split()
        for i, rw in enumerate(raw_words):
            nw = norm_words[i] if i < len(norm_words) else normalize_arabic(rw)
            flat_raw.append(rw)
            flat_norm.append(nw)
            word_to_line.append(line_idx)
    return flat_raw, flat_norm, word_to_line


def line_idx_to_word_offset(word_to_line: List[int], gt_line_idx: int) -> int:
    for i, li in enumerate(word_to_line):
        if li >= gt_line_idx:
            return i
    return len(word_to_line)


def word_offset_to_line_range(word_to_line: List[int], start: int, end: int) -> str:
    if start >= len(word_to_line) or end > len(word_to_line):
        return "?"
    lines_used = sorted(set(word_to_line[start:end]))
    if not lines_used:
        return "?"
    if len(lines_used) == 1:
        return str(lines_used[0])
    return f"{lines_used[0]}-{lines_used[-1]}"

# SLIDING WORD WINDOW SEARCH
def find_best_word_window_margin(
    ocr_norm, flat_norm, flat_raw, word_to_line, ptr, page_start=0, page_end=-1
) -> Tuple[Optional[int], Optional[int], float]:
    ocr_words  = ocr_norm.split()
    n_ocr      = len(ocr_words)
    ocr_joined = " ".join(ocr_words)
    if n_ocr < 2:
        return None, None, 0.0
    search_start = page_start
    search_end   = page_end if page_end > 0 else min(len(flat_norm), ptr + WORD_SEARCH_WINDOW)
    min_win = max(2, n_ocr - 1)
    max_win = min(search_end - search_start, n_ocr + 4)
    best_score, best_start, best_end = 0.0, None, None
    for win_size in range(min_win, max_win + 1):
        for start in range(search_start, search_end - win_size + 1):
            end = start + win_size
            sc = fuzz.partial_ratio(ocr_joined, " ".join(flat_norm[start:end]))
            if sc > best_score:
                best_score, best_start, best_end = sc, start, end
            if best_score >= 98:
                return best_start, best_end, best_score
    return best_start, best_end, best_score


def find_best_word_window(
    ocr_norm, flat_norm, flat_raw, word_to_line, ptr
) -> Tuple[Optional[int], Optional[int], float]:
    ocr_words  = ocr_norm.split()
    n_ocr      = len(ocr_words)
    ocr_joined = " ".join(ocr_words)
    if n_ocr < 2:
        return None, None, 0.0
    search_start = max(0, ptr - LOOKBACK_WORDS)
    search_end   = min(len(flat_norm), ptr + WORD_SEARCH_WINDOW)
    min_win = max(2, n_ocr - WINDOW_TOLERANCE)
    max_win = min(search_end - search_start, n_ocr + WINDOW_TOLERANCE)
    best_score, best_start, best_end = 0.0, None, None
    for win_size in range(min_win, max_win + 1):
        for start in range(search_start, search_end - win_size + 1):
            end = start + win_size
            sc = fuzz.ratio(ocr_joined, " ".join(flat_norm[start:end]))
            if sc > best_score:
                best_score, best_start, best_end = sc, start, end
            if best_score >= 98:
                return best_start, best_end, best_score
    return best_start, best_end, best_score

# Data record — gt_source tells you which GT was used per line
@dataclass
class LineRecord:
    page_id:       str
    line_idx:      int
    line_type:     str
    gemini_raw:    str   = ""
    gt_raw:        str   = ""
    gt_lines_used: str   = ""
    confidence:    float = 0.0

# Image → base64
def image_to_base64(img_path: Path) -> Tuple[str, str]:
    img = Image.open(img_path).convert("RGB")
    if img.width > MAX_IMG_WIDTH:
        ratio = MAX_IMG_WIDTH / img.width
        img   = img.resize((MAX_IMG_WIDTH, int(img.height * ratio)), Image.LANCZOS)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=IMG_QUALITY)
    return base64.standard_b64encode(buf.getvalue()).decode(), "image/jpeg"


def call_gemini_ocr(img_path: Path) -> Optional[str]:
    b64, _ = image_to_base64(img_path)
    payload = {
        "contents": [{
            "parts": [
                {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                {"text": GEMINI_PROMPT},
            ]
        }],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 26000},
    }
    url = GEMINI_API_URL.format(model=GEMINI_MODEL)

    for attempt in range(1, MAX_RETRIES + 1):
        api_key = get_current_key()
        if api_key is None:
            log.error("  All API keys exhausted! Cannot continue OCR.")
            return None
        try:
            log.info(f"  Gemini OCR attempt {attempt}/{MAX_RETRIES} (key ...{api_key[-6:]})...")
            resp = requests.post(
                url,
                params={"key": api_key},
                headers={"Content-Type": "application/json"},
                json=payload,
                timeout=120,
            )
            if resp.status_code == 200:
                data = resp.json()
                try:
                    text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                except (KeyError, IndexError) as e:
                    log.error(f"  Unexpected response structure: {e} | {str(data)[:200]}")
                    return None
                log.info(f"  Gemini -> {len(text.splitlines())} lines, {len(text)} chars.")
                reset_key_failure(api_key)
                return text
            elif resp.status_code == 429:
                try:
                    err_msg = resp.json().get("error", {}).get("message", "quota exceeded")
                except Exception:
                    err_msg = "quota exceeded"
                rotate_key(api_key, reason=f"429 {err_msg}")
                time.sleep(1)
            elif resp.status_code in (500, 502, 503):
                wait = RETRY_DELAY * attempt
                log.warning(f"  Server error {resp.status_code}, retrying in {wait}s...")
                time.sleep(wait)
                # No rotate_key() here — server overload is not a key problem
            elif resp.status_code == 400:
                log.error(f"  Bad request: {resp.text[:300]}")
                return None
            elif resp.status_code == 403:
                rotate_key(api_key, reason="403 Forbidden / invalid key")
                time.sleep(1)
            else:
                log.error(f"  API {resp.status_code}: {resp.text[:200]}")
                rotate_key(api_key, reason=f"HTTP {resp.status_code}")
                time.sleep(RETRY_DELAY)
        except requests.Timeout:
            log.warning(f"  Timeout on attempt {attempt}.")
            time.sleep(RETRY_DELAY)
        except Exception as e:
            log.error(f"  Unexpected error: {e}")
            return None

    log.error(f"  All retries failed for {img_path.name}")
    return None

# Parse Gemini response
def parse_gemini_lines(raw: str) -> Tuple[List[str], List[str], List[int]]:
    main, margin, margin_refs = [], [], []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        if '[هامش' in line:
            text = re.sub(r'\[[^\]]*\]', '', line).strip()
            if text:
                margin.append(text)
                margin_refs.append(-1)
        else:
            main.append(line)
    return main, margin, margin_refs

# Page-level anchor
def find_page_anchor(
    main_ocr_lines, gt_lines, gt_norm_cache, last_ptr
) -> Optional[int]:
    if not main_ocr_lines:
        return last_ptr
    sig_lines = [
        normalize_arabic(l) for l in main_ocr_lines[:ANCHOR_LINES]
        if len(normalize_arabic(l)) >= MIN_OCR_CHARS
    ]
    if not sig_lines:
        return last_ptr
    page_sig = " ".join(sig_lines)
    n_gt     = len(gt_lines)
    safe_ptr = min(last_ptr, max(0, n_gt - 1))
    best_score, best_start = 0.0, safe_ptr
    scan_from = 0 if ANCHOR_FULL_SCAN else safe_ptr
    for win_start in range(scan_from, n_gt):
        win_end = min(win_start + ANCHOR_WINDOW_SIZE, n_gt)
        parts = []
        for i in range(win_start, win_end):
            if i not in gt_norm_cache:
                gt_norm_cache[i] = normalize_arabic(gt_lines[i])
            parts.append(gt_norm_cache[i])
        score = fuzz.partial_ratio(page_sig, " ".join(parts))
        if score > best_score:
            best_score, best_start = score, win_start
        if best_score >= 95:
            break
    if best_score >= ANCHOR_MIN_SCORE:
        anchor = max(0, best_start - ANCHOR_LOOKBACK)
        log.info(f"  [ANCHOR] score={best_score:.1f} -> GT line {anchor} (win={best_start})")
        return anchor
    log.warning(f"  [ANCHOR] No confident anchor (best={best_score:.1f}). Page will be skipped.")
    return None

# Line-level alignment
def run_alignment(
    ocr_lines, line_types, flat_raw, flat_norm, word_to_line,
    start_word_ptr, margin_refs=None,
) -> Tuple[List[Tuple[Optional[int], Optional[int], float]], int]:
    matches, word_ptr = [], start_word_ptr
    margin_idx = 0
    main_line_word_ends: List[int] = []
    for ocr_text, line_type in zip(ocr_lines, line_types):
        ocr_norm = normalize_arabic(ocr_text)
        if len(ocr_norm) < MIN_OCR_CHARS:
            matches.append((None, None, 0.0))
            continue
        if line_type == "margin":
            page_end_ptr = max(main_line_word_ends) if main_line_word_ends else word_ptr + WORD_SEARCH_WINDOW
            ref_main_idx = -1
            if margin_refs and margin_idx < len(margin_refs):
                ref_main_idx = margin_refs[margin_idx]
            if ref_main_idx >= 0 and ref_main_idx < len(main_line_word_ends):
                ref_ptr = main_line_word_ends[ref_main_idx]
                search_lo = max(start_word_ptr, ref_ptr - 30)
                search_hi = min(page_end_ptr + 30, len(flat_norm))
            else:
                search_lo = start_word_ptr
                search_hi = min(page_end_ptr + 30, len(flat_norm))
            w_start, w_end, score = find_best_word_window_margin(
                ocr_norm, flat_norm, flat_raw, word_to_line, word_ptr,
                page_start=search_lo, page_end=search_hi,
            )
            accept_threshold = 55.0
        else:
            w_start, w_end, score = find_best_word_window(
                ocr_norm, flat_norm, flat_raw, word_to_line, word_ptr
            )
            accept_threshold = MIN_CONFIDENCE
        if score >= accept_threshold and w_start is not None:
            matches.append((w_start, w_end, score))
            if line_type != "margin":
                word_ptr = w_end
                main_line_word_ends.append(w_end)
            else:
                margin_idx += 1
            if DEBUG_ALIGNMENT:
                lines_used = word_offset_to_line_range(word_to_line, w_start, w_end)
                log.debug(f"  MATCH GT[{lines_used}] score={score:.1f} ptr->{word_ptr}")
        else:
            matches.append((None, None, 0.0))
            if line_type != "margin":
                main_line_word_ends.append(word_ptr)
            else:
                margin_idx += 1
            if DEBUG_ALIGNMENT:
                log.debug(f"  MISS  best={score:.1f} ptr={word_ptr}")
    return matches, word_ptr

# Output writers
def save_page_outputs(page_id, records, gemini_raw, page_stat, output_dir: Path):
    page_dir = output_dir / page_id
    page_dir.mkdir(parents=True, exist_ok=True)
    (page_dir / "page_lines.txt").write_text(gemini_raw, encoding="utf-8")
    (page_dir / "page_gt_aligned.txt").write_text(
        "\n".join(r.gt_raw for r in records), encoding="utf-8"
    )
    for rec in records:
        stem = f"line_{rec.line_idx:03d}"
        (page_dir / f"{stem}.gemini.txt").write_text(rec.gemini_raw, encoding="utf-8")
        if rec.gt_raw:
            (page_dir / f"{stem}.gt.txt").write_text(rec.gt_raw, encoding="utf-8")

    rows = [
        "=" * 120,
        f"  PAGE : {page_stat.get('page','?')}",
        f"  Stats: matched={page_stat['matched']}/{page_stat['total']}  "
        f"avg={page_stat['avg']:.1f}  median={page_stat['median']:.1f}  drift={page_stat['drift']}",
        "=" * 120,
    ]
    for rec in records:
        if rec.confidence > 0:
            status = f"MATCH {rec.confidence:.1f}  GT[{rec.gt_lines_used}]"
        else:
            status = "MISS"
        rows.append(f"\nL{rec.line_idx:03d} [{rec.line_type:<6}] [{status}]")
        rows.append(f"  GEMINI : {rec.gemini_raw}")
        rows.append(f"  GT     : {rec.gt_raw or '(no match)'}")
        rows.append("-" * 120)

    (page_dir / "alignment.txt").write_text("\n".join(rows), encoding="utf-8")
    log.info(f"  Saved -> {page_dir}")

# Statistics
def _build_page_stat(page_name, total, confidences, drift):
    matched = len(confidences)
    if confidences:
        avg  = sum(confidences) / matched
        med  = statistics.median(confidences)
        gt70 = 100.0 * sum(1 for c in confidences if c > 70) / total
        gt80 = 100.0 * sum(1 for c in confidences if c > 80) / total
    else:
        avg = med = gt70 = gt80 = 0.0
    return dict(
        page=page_name, total=total, matched=matched,
        rejected=total - matched, avg=avg, median=med,
        gt70=gt70, gt80=gt80, drift=drift,
    )

def _log_page_stats(s):
    log.info(
        f"[STATS] {s['page']}: avg={s['avg']:.1f}  median={s['median']:.1f}  "
        f">70%={s['gt70']:.1f}%  >80%={s['gt80']:.1f}%  "
        f"matched={s['matched']}/{s['total']}  drift={s['drift']}"
    )

def _print_summary_table(page_stats, all_records, output_dir: Path):
    SEP = "+" + "-"*34 + "+" + "-"*8 + "+" + "-"*7 + "+" + "-"*7 + "+" + "-"*7 + "+" + "-"*7 + "+" + "-"*7 + "+"
    HDR = f"| {'Page':<32} | {'Match':>6} | {'Avg':>5} | {'Med':>5} | {'>70%':>5} | {'>80%':>5} | {'Drift':>5} |"
    rows = ["", "="*88, "  ArMan-8K  GEMINI + HYBRID GT SUMMARY", "="*88, SEP, HDR, SEP]
    for s in page_stats:
        rows.append(f"| {s['page']:<32} | {s['matched']}/{s['total']:>3} | {s['avg']:>5.1f} | {s['median']:>5.1f} | {s['gt70']:>5.1f} | {s['gt80']:>5.1f} | {s['drift']:>5} |")
    rows.append(SEP)
    confs   = [r['confidence'] for r in all_records if r['confidence'] > 0]
    total   = len(all_records)
    matched = len(confs)
    avg  = statistics.mean(confs)   if confs else 0.0
    med  = statistics.median(confs) if confs else 0.0
    gt70 = 100.0 * sum(1 for c in confs if c > 70) / total if total else 0.0
    gt80 = 100.0 * sum(1 for c in confs if c > 80) / total if total else 0.0
    rows.append(f"| {'GLOBAL TOTAL':<32} | {matched}/{total:>3} | {avg:>5.1f} | {med:>5.1f} | {gt70:>5.1f} | {gt80:>5.1f} | {sum(s['drift'] for s in page_stats):>5} |")
    rows.append(SEP)
    rows += ["",
        f"  Total  : {total}",
        f"  Matched: {matched} ({100*matched/total:.1f}%)" if total else "",
        f"  Avg    : {avg:.1f}", f"  Median : {med:.1f}",
        f"  > 70%  : {gt70:.1f}%", f"  > 80%  : {gt80:.1f}%",
        f"  Output : {output_dir.resolve()}", "="*88, ""]
    report = "\n".join(rows)
    print(report)
    (output_dir / "alignment_report.txt").write_text(report, encoding="utf-8")
    log.info(f"Report -> {output_dir / 'alignment_report.txt'}")

# Per-page processor
def process_page(
    img_path, gt_lines, flat_raw, flat_norm, word_to_line, last_gt_line, output_dir: Path
) -> Tuple[List[LineRecord], int, dict]:
    page_id = img_path.stem
    log.info(f"Processing {img_path.name}...")

    raw_response = call_gemini_ocr(img_path)
    if not raw_response:
        log.error(f"  OCR failed - skipping {img_path.name}.")
        return [], last_gt_line, {}

    main_lines, margin_lines, margin_refs = parse_gemini_lines(raw_response)
    log.info(f"  Parsed: {len(main_lines)} main, {len(margin_lines)} margin lines.")

    if len(main_lines) > MAX_LINES_PER_PAGE:
        log.error(f"  {len(main_lines)} lines - likely hallucination. Skipping.")
        return [], last_gt_line, {}

    if not main_lines and not margin_lines:
        log.warning(f"  No lines parsed - skipping.")
        return [], last_gt_line, {}

    all_lines  = main_lines + margin_lines
    line_types = ["main"] * len(main_lines) + ["margin"] * len(margin_lines)

    gt_norm_cache: Dict[int, str] = {}
    anchor_gt_line = find_page_anchor(main_lines, gt_lines, gt_norm_cache, last_gt_line)

    if anchor_gt_line is None:
        log.error(f"  Anchor failed — skipping {img_path.name}.")
        return [], last_gt_line, {}

    anchor_word_ptr = line_idx_to_word_offset(word_to_line, anchor_gt_line)
    log.info(f"  Anchor word ptr: {anchor_word_ptr} (GT line {anchor_gt_line})")

    matches, new_word_ptr = run_alignment(
        all_lines, line_types, flat_raw, flat_norm, word_to_line,
        anchor_word_ptr, margin_refs=margin_refs,
    )

    matched_ends = [w_end for (w_start, w_end, sc) in matches if w_start is not None and sc > 0]
    if matched_ends:
        best_end_ptr = min(max(matched_ends), len(word_to_line) - 1)
        new_gt_line  = word_to_line[best_end_ptr]
    else:
        new_word_ptr = min(new_word_ptr, len(word_to_line) - 1)
        new_gt_line  = word_to_line[new_word_ptr] if new_word_ptr < len(word_to_line) else last_gt_line

    records, confidences = [], []
    for idx, (ocr_text, ltype, (w_start, w_end, score)) in enumerate(
        zip(all_lines, line_types, matches)
    ):
        # Raw GT candidate from alignment
        if w_start is not None and score > 0:
            gt_candidate  = " ".join(flat_raw[w_start:w_end])
            gt_lines_used = word_offset_to_line_range(word_to_line, w_start, w_end)
            matched       = True
        else:
            gt_candidate  = ""
            gt_lines_used = ""
            matched       = False

        # ── HYBRID GT DECISION ────────────────────────────────────────────
        final_gt, _ = decide_gt(ocr_text, gt_candidate, score, matched)
        # ──────────────────────────────────────────────────────────────────

        rec = LineRecord(
            page_id       = page_id,
            line_idx      = idx,
            line_type     = ltype,
            gemini_raw    = ocr_text,
            gt_raw        = final_gt,
            gt_lines_used = gt_lines_used,
            confidence    = score,
        )
        records.append(rec)
        if score > 0:
            confidences.append(score)

    drift     = new_gt_line - last_gt_line
    page_stat = _build_page_stat(img_path.name, len(records), confidences, drift)
    _log_page_stats(page_stat)
    save_page_outputs(page_id, records, raw_response, page_stat, output_dir)
    return records, new_gt_line, page_stat


def resume_gt_pointer(page_output_dir: Path, flat_norm, flat_raw, word_to_line, current_gt_line: int) -> int:
    gt_aligned_path = page_output_dir / "page_gt_aligned.txt"
    if not gt_aligned_path.exists():
        return current_gt_line
    saved_lines = [l.strip() for l in gt_aligned_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    if not saved_lines:
        return current_gt_line
    for line in reversed(saved_lines):
        norm = normalize_arabic(line)
        if len(norm) < MIN_OCR_CHARS:
            continue
        _, w_end, score = find_best_word_window(norm, flat_norm, flat_raw, word_to_line, current_gt_line)
        if w_end is not None and score >= MIN_CONFIDENCE:
            new_gt_line = word_to_line[min(w_end, len(word_to_line) - 1)]
            log.info(f"  Resumed GT pointer to line {new_gt_line} (score={score:.1f})")
            return new_gt_line
    return current_gt_line


# ── CLI ARGS ───────────────────────────────────────────────────────────────
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="RefLAM: reference-grounded line annotation for a single manuscript book."
    )
    parser.add_argument(
        "--gt-file", required=True,
        help="Path to the clean ground-truth transcription (.txt, one line per row)."
    )
    parser.add_argument(
        "--image-dir", required=True,
        help="Directory containing the manuscript page images (.jpg/.jpeg/.png)."
    )
    parser.add_argument(
        "--output-dir", required=True,
        help="Directory to write per-page outputs and the final dataset JSON."
    )
    return parser.parse_args()


# MAIN
def main():
    args = parse_args()

    gt_path    = Path(args.gt_file)
    image_dir  = Path(args.image_dir)
    output_dir = Path(args.output_dir)

    if not API_KEYS:
        log.error(
            "No API keys found!\n"
            "  Option 1: Set GEMINI_API_KEYS=key1,key2,key3 in your .env file\n"
            "  Option 2: Set GEMINI_API_KEY=key in your .env file"
        )
        return

    log.info(f"Loaded {len(API_KEYS)} API key(s). Starting with key ...{API_KEYS[0][-6:]}")
    output_dir.mkdir(parents=True, exist_ok=True)

    if not gt_path.exists():
        log.error(f"GT file not found: {gt_path}")
        return
    with open(gt_path, encoding="utf-8") as f:
        gt_lines = [l.strip() for l in f if l.strip()]
    log.info(f"Loaded {len(gt_lines)} GT lines from {gt_path}")

    log.info("Building flat word index...")
    flat_raw, flat_norm, word_to_line = build_flat_index(gt_lines)
    log.info(f"Flat index: {len(flat_raw)} words across {len(gt_lines)} GT lines")

    image_paths = sorted(
        list(image_dir.glob("*.jpg")) +
        list(image_dir.glob("*.jpeg")) +
        list(image_dir.glob("*.png"))
    )
    if not image_paths:
        log.error(f"No images found in {image_dir}")
        return
    log.info(f"Found {len(image_paths)} images -> {output_dir.resolve()}")

    all_records, page_stats = [], []
    current_gt_line = 0

    for img_p in image_paths:
        page_output_dir = output_dir / img_p.stem

        # ── RESUME: skip pages already fully processed ───────────────────────
        if (page_output_dir / "alignment.txt").exists() and (page_output_dir / "page_lines.txt").exists():
            log.info(f"Skipping {img_p.name} (already done). Advancing GT pointer...")
            current_gt_line = resume_gt_pointer(
                page_output_dir, flat_norm, flat_raw, word_to_line, current_gt_line
            )
            continue
        # ────────────────────────────────────────────────────────────────────

        if get_current_key() is None:
            log.error("All API keys exhausted. Stopping pipeline.")
            break

        try:
            records, current_gt_line, page_stat = process_page(
                img_p, gt_lines, flat_raw, flat_norm, word_to_line, current_gt_line, output_dir
            )
            all_records.extend([asdict(r) for r in records])
            if page_stat:
                page_stats.append(page_stat)
        except Exception as e:
            log.error(f"Failed {img_p.name}: {e}", exc_info=True)
        time.sleep(1)

    json_path = output_dir / "ArMan_8K_dataset.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(all_records, f, ensure_ascii=False, indent=2)
    log.info(f"Dataset -> {json_path}")

    _print_summary_table(page_stats, all_records, output_dir)

    log.info("=== API KEY USAGE ===")
    for key, failures in _key_failures.items():
        status = "EXHAUSTED" if failures >= MAX_KEY_FAILURES else "OK"
        log.info(f"  Key ...{key[-6:]}: {failures} failure(s) [{status}]")

    log.info("DONE!")


if __name__ == "__main__":
    main()