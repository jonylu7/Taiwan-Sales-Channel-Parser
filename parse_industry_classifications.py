#!/usr/bin/env python3
"""
Parser for Taiwan Tax Industry Standard Classification PDFs.
Converts all classification levels (大類/中類/小類/細類/子類) to CSV files,
split by applicable year period.

Usage:
    python3 parse_industry_classifications.py

Output: output/ directory with one CSV per revision period.
"""

import io
import os
import re
import csv
import glob
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pdfplumber
import fitz  # PyMuPDF
from PIL import Image
import pytesseract

# ---------------------------------------------------------------------------
# Code patterns
# ---------------------------------------------------------------------------
MAJOR_RE  = re.compile(r'^[A-S]$')              # 大類: single letter A-S
MEDIUM_RE = re.compile(r'^\d{2}$')              # 中類: 2 digits
SMALL_RE  = re.compile(r'^\d{3}$')              # 小類: 3 digits
DETAIL_RE = re.compile(r'^\d{4}$')              # 細類: 4 digits
SUB_RE    = re.compile(r'^\d{4}-\d{2}\*?$')     # 子類: XXXX-NN (optional *)
REF_RE    = re.compile(r'^\d{4}-\d{2}\*?$|^[A-S]\*?$|^\d{2,4}\*?$')
CJK_RE    = re.compile(r'[　-〿一-鿿＀-￯]')  # CJK ideographs + punctuation + fullwidth

# Junk patterns to skip (page numbers, header text)
JUNK_RE = re.compile(
    r'^[〔﹝\[]?\s*\d+\s*[〕﹞\]]?$'  # page numbers like 〔1〕﹝2﹞
    r'|^[一二三四五六七八九十百千萬]+[、。，,.]'  # Chinese list items
)

# ---------------------------------------------------------------------------
# Column x-coordinate boundaries (works for all revisions on A4 portrait)
# ---------------------------------------------------------------------------
# Measured empirically across all revisions:
#   5th/6th: sub~189-190, name~228, defn~335-336, ref~480
#   7th/8th: sub~195-199, name~243, defn~345, ref~481
#
#  Column     lo    hi    note
COL_BOUNDS_DEFAULT = {
    'major':  ( 70, 105),   # 大類 code (letter A-S)
    'medium': (103, 133),   # 中類 code (2 digits)
    'small':  (130, 163),   # 小類 code (3 digits)
    'detail': (158, 198),   # 細類 code (4 digits)
    'sub':    (185, 226),   # 子類 code (XXXX-NN); ends before name starts
    'name':   (226, 334),   # 行業名稱; 228 (5th/6th) to 243 (7th-9th); < 334 avoids def overlap
    'defn':   (334, 474),   # 定義; 335 (5th/6th) to 345 (7th-9th); capped before ref col
    'ref':    (474, 600),   # 對照前版編號; ~480-482 across revisions
}

# 9th revision uses a cross-reference table layout shifted ~25px left relative to
# the standard layout, and its main body (pages 20-285) uses a broken/scrambled
# font that requires OCR. Coordinates measured from OCR output at 300-400 DPI:
#   codes:  major~52, medium~80, small~108, detail~136, sub~164
#   name~207  defn~291  ref~451 (main body) / 483 (readable continuation pages)
# The ADJACENT validation tolerates the small extra right-shift on the readable
# continuation pages (286-302), so one set of bounds covers both font regions.
COL_BOUNDS_9TH = {
    'major':  ( 40,  72),
    'medium': ( 72, 100),
    'small':  (100, 128),
    'detail': (128, 155),
    'sub':    (155, 200),
    'name':   (200, 285),
    'defn':   (285, 445),
    'ref':    (445, 600),
}

# Active column boundaries; process_pdf() swaps this per revision.
COL_BOUNDS = COL_BOUNDS_DEFAULT


def classify_col(x0: float) -> str:
    """Map an x-coordinate to a column type using the active COL_BOUNDS."""
    for col, (lo, hi) in COL_BOUNDS.items():
        if lo <= x0 < hi:
            return col
    return 'other'


def identify_code_level(text: str) -> Optional[str]:
    """
    If text looks like a classification code, return its level name.
    Returns None if not a code.
    """
    t = text.strip().rstrip('*')
    if MAJOR_RE.match(t):
        return 'major'
    if MEDIUM_RE.match(t):
        return 'medium'
    if SMALL_RE.match(t):
        return 'small'
    if DETAIL_RE.match(t):
        return 'detail'
    if re.match(r'^\d{4}-\d{2}$', t):
        return 'sub'
    return None


def is_header_or_junk(text: str) -> bool:
    """Return True for text that should be ignored (headers, page numbers)."""
    t = text.strip()
    if not t:
        return True
    # Skip standalone column header words
    if t in ('大類', '中類', '小類', '細類', '子類', '大', '中', '小', '細',
             '行', '業', '名', '稱', '定', '義', '對', '照', '號', '列',
             '編', '分', '類', '第', '次', '修', '訂'):
        return True
    # Skip page numbers
    if re.match(r'^[〔﹝\[]\s*\d+\s*[〕﹞\]]$', t):
        return True
    if re.match(r'^附註.*$', t):
        return True
    return False


# ---------------------------------------------------------------------------
# Word extraction (text mode)
# ---------------------------------------------------------------------------

def extract_words_text(pdf_path: str, page_num: int) -> List[Dict]:
    """Extract words with coordinates using pdfplumber."""
    with pdfplumber.open(pdf_path) as pdf:
        page = pdf.pages[page_num]
        raw = page.extract_words(x_tolerance=3, y_tolerance=3)
    # Filter out CID-encoded words (shows as (cid:XXXXXX))
    words = [w for w in raw if not w['text'].startswith('(cid:')]
    return words


# ---------------------------------------------------------------------------
# Word extraction (OCR mode)
# ---------------------------------------------------------------------------

def extract_words_ocr(pdf_path: str, page_num: int, dpi: int = 300) -> List[Dict]:
    """
    Extract words with coordinates using OCR (for broken/CID-font PDFs).

    Used for the 9th revision, whose main body (pages 20-285) embeds a font with
    a scrambled ToUnicode map — the text layer extracts as garbage, so the page
    image must be OCR'd instead. 300 DPI with --psm 6 (assume a uniform block of
    text) gives high-confidence (90+) recognition of both Chinese names and the
    numeric classification codes.
    """
    doc = fitz.open(pdf_path)
    page = doc[page_num]
    zoom = dpi / 72.0
    mat = fitz.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=mat)
    img = Image.open(io.BytesIO(pix.tobytes("png")))
    doc.close()

    data = pytesseract.image_to_data(
        img,
        lang='chi_tra+eng',
        config='--psm 6',
        output_type=pytesseract.Output.DICT,
    )

    name_lo, defn_hi = COL_BOUNDS['name'][0], COL_BOUNDS['defn'][1]

    words = []
    for i in range(len(data['text'])):
        text = data['text'][i].strip()
        if not text or int(data['conf'][i]) < 30:
            continue
        x0  = data['left'][i] / zoom
        y0  = data['top'][i] / zoom
        x1  = (data['left'][i] + data['width'][i]) / zoom
        y1  = (data['top'][i] + data['height'][i]) / zoom

        # In the name/definition columns the legitimate content is Chinese.
        # Scrambled-font glyphs (in the repeating column-header band) are misread
        # by OCR as runs of Latin letters/symbols — drop those so they don't leak
        # into a category's name or definition. Keep CJK text and valid codes.
        if name_lo <= x0 < defn_hi:
            if not (CJK_RE.search(text)
                    or re.match(r'^[A-S]$', text)
                    or re.match(r'^\d{2,4}(-\d{2})?\*?$', text)):
                continue

        words.append({'x0': x0, 'x1': x1, 'top': y0, 'bottom': y1, 'text': text})
    return words


# ---------------------------------------------------------------------------
# Page-level word grouping into rows
# ---------------------------------------------------------------------------

def group_into_rows(words: List[Dict], y_tol: float = 4.0) -> List[List[Dict]]:
    """Group words into rows based on similar y (top) coordinates."""
    if not words:
        return []
    sorted_words = sorted(words, key=lambda w: (w['top'], w['x0']))
    rows: List[List[Dict]] = []
    cur_row: List[Dict] = [sorted_words[0]]
    cur_top = sorted_words[0]['top']

    for w in sorted_words[1:]:
        if abs(w['top'] - cur_top) <= y_tol:
            cur_row.append(w)
        else:
            rows.append(cur_row)
            cur_row = [w]
            cur_top = w['top']
    if cur_row:
        rows.append(cur_row)
    return rows


# ---------------------------------------------------------------------------
# Adjacency map: which column(s) a code of a given level can legitimately appear in
# (allows for small PDF layout variations, but rejects clearly out-of-place codes
#  such as a page-number "101" in the sub column of a foreword page)
# ---------------------------------------------------------------------------
CODE_COLS = ('major', 'medium', 'small', 'detail', 'sub')

ADJACENT: Dict[str, set] = {
    'major':  {'major', 'medium'},
    'medium': {'major', 'medium', 'small'},
    'small':  {'medium', 'small', 'detail'},
    'detail': {'small', 'detail', 'sub'},
    'sub':    {'detail', 'sub'},
}


# ---------------------------------------------------------------------------
# Row → classification entry parsing
# ---------------------------------------------------------------------------

def parse_row(row: List[Dict]) -> List[Dict]:
    """
    Parse a single PDF row into one or more entry dicts.

    Some rows contain multiple classification codes at different x-positions
    (e.g. 中類 + 小類 + 細類 collapsed onto one line when the hierarchy is 1:1:1).
    Each code becomes its own entry dict; they all share the same name/defn/ref text.

    Returns a list of dicts; each dict has keys:
        code, code_level, name_parts, defn_parts, ref_parts.
    When there are no codes the list has one element with code=None (continuation row).
    """
    codes: List[Tuple[str, str]] = []   # [(code_text, level), ...]
    name_parts: List[str] = []
    defn_parts: List[str] = []
    ref_parts:  List[str] = []

    for w in sorted(row, key=lambda x: x['x0']):
        text = w['text'].strip()
        if not text or is_header_or_junk(text):
            continue
        col = classify_col(w['x0'])
        level = identify_code_level(text)

        # --- Code columns ---
        if col in CODE_COLS and level is not None:
            # Accept only if the column is adjacent to the code's expected level.
            # This prevents page-number fragments (e.g. "101" in foreword) from
            # being parsed as codes when they appear far from their expected column.
            if col in ADJACENT.get(level, set()):
                codes.append((text.rstrip('*'), level))
            else:
                # Out-of-place: treat as name text if in name region, else ignore
                if col == 'name':
                    name_parts.append(text)
        # --- Name column ---
        elif col == 'name':
            name_parts.append(text)
        # --- Definition column ---
        elif col == 'defn':
            defn_parts.append(text)
        # --- Reference column ---
        elif col == 'ref':
            if REF_RE.match(text.rstrip('*')) or re.match(r'^\d{4}-\d{2}', text):
                ref_parts.append(text)

    if not codes:
        # Continuation row — no codes found
        return [{'code': None, 'code_level': None,
                 'name_parts': name_parts, 'defn_parts': defn_parts,
                 'ref_parts': ref_parts}]

    # One entry per code; all share the name/defn/ref on this row.
    return [
        {'code': c, 'code_level': lv,
         'name_parts': name_parts, 'defn_parts': defn_parts,
         'ref_parts': ref_parts}
        for c, lv in codes
    ]


# ---------------------------------------------------------------------------
# Page-level parsing (produces flat list of raw entries)
# ---------------------------------------------------------------------------

def parse_page(words: List[Dict], min_y: float = 160.0) -> List[Dict]:
    """
    Parse all words on a page into a list of raw entries.
    Each entry has: code, code_level, name, defn, ref, page_top (y of first row).
    Continuation rows (no code) are merged into the previous (innermost) entry's defn.
    min_y: skip rows above this y-position (header area).
    """
    rows = group_into_rows(words)
    entries: List[Dict] = []
    current: Optional[Dict] = None

    for row in rows:
        if not row:
            continue
        row_top = row[0]['top']
        if row_top < min_y:
            continue  # skip header/title area

        parsed_list = parse_row(row)

        for parsed in parsed_list:
            if parsed['code']:
                # Start a new entry
                current = {
                    'code':       parsed['code'],
                    'code_level': parsed['code_level'],
                    'name':       ''.join(parsed['name_parts']),
                    'defn':       ''.join(parsed['defn_parts']),
                    'ref':        ''.join(parsed['ref_parts']),
                    'page_top':   row_top,
                }
                entries.append(current)
            elif current is not None:
                # Continuation row: append to the most-recently-started entry
                if parsed['name_parts']:
                    current['name'] += ''.join(parsed['name_parts'])
                if parsed['defn_parts']:
                    sep = '' if current['defn'].endswith(
                        ('、', '，', '。', '：', '；', '）', '」')) else ''
                    current['defn'] += sep + ''.join(parsed['defn_parts'])
                if parsed['ref_parts'] and not current['ref']:
                    current['ref'] = ''.join(parsed['ref_parts'])

    return entries


# ---------------------------------------------------------------------------
# Context tracker: carries forward ancestor codes across pages
# ---------------------------------------------------------------------------

class HierarchyContext:
    """Tracks the current 大類/中類/小類/細類 codes as entries are processed."""

    def __init__(self):
        self.major  = ''
        self.medium = ''
        self.small  = ''
        self.detail = ''

    def update(self, level: str, code: str):
        if level == 'major':
            self.major  = code
            self.medium = ''
            self.small  = ''
            self.detail = ''
        elif level == 'medium':
            self.medium = code
            self.small  = ''
            self.detail = ''
        elif level == 'small':
            self.small  = code
            self.detail = ''
        elif level == 'detail':
            self.detail = code
        # 'sub' doesn't change the hierarchical codes

    def build_row(self, entry: Dict, revision: str, year_start: int, year_end: int) -> Dict:
        """Build a CSV-ready row dict for a raw entry."""
        level = entry['code_level']
        code  = entry['code']

        self.update(level, code)

        row = {
            '修訂版本':      revision,
            '通行年度起':    year_start,
            '通行年度迄':    year_end,
            '層級':          {'major': '大類', 'medium': '中類', 'small': '小類',
                              'detail': '細類', 'sub': '子類'}.get(level, ''),
            '大類碼':        self.major  if level in ('major', 'medium', 'small', 'detail', 'sub') else '',
            '中類碼':        self.medium if level in ('medium', 'small', 'detail', 'sub') else '',
            '小類碼':        self.small  if level in ('small', 'detail', 'sub') else '',
            '細類碼':        self.detail if level in ('detail', 'sub') else '',
            '子類碼':        code        if level == 'sub' else '',
            '行業名稱':      entry['name'].strip(),
            '定義':          entry['defn'].strip(),
            '對照前版編號':  entry['ref'].strip(),
        }
        return row


# ---------------------------------------------------------------------------
# PDF-level processing
# ---------------------------------------------------------------------------

def is_data_page(words: List[Dict]) -> bool:
    """
    Return True if this page looks like a data page
    (has a classification code in an appropriate left column).
    Uses adjacency check to reject foreword pages with numeric fragments.
    """
    name_start = COL_BOUNDS['name'][0]
    for w in words:
        if w['x0'] >= name_start:  # all code columns end before the name column
            continue
        level = identify_code_level(w['text'].strip())
        if level is None:
            continue
        col = classify_col(w['x0'])
        if col in ADJACENT.get(level, set()):
            return True
    return False


def process_pdf(
    pdf_path: str,
    revision: str,
    year_start: int,
    year_end: int,
    use_ocr: bool = False,
    start_page: int = 0,
    stop_page: Optional[int] = None,
    col_bounds: Optional[Dict] = None,
) -> List[Dict]:
    """
    Process a single PDF and return a list of CSV-ready row dicts.

    stop_page:  if set, processing stops BEFORE this page index (0-based).
                Used for revisions where the appendix starts at a known page.
    col_bounds: if set, overrides the module-level COL_BOUNDS for this PDF
                (the 9th revision uses a left-shifted layout). Restored afterwards.
    """
    global COL_BOUNDS
    saved_bounds = COL_BOUNDS
    if col_bounds is not None:
        COL_BOUNDS = col_bounds

    print(f"  Processing {Path(pdf_path).name} ({'OCR' if use_ocr else 'text'})…", flush=True)

    with pdfplumber.open(pdf_path) as pdf:
        total_pages = len(pdf.pages)

    end_page = stop_page if stop_page is not None else total_pages

    context = HierarchyContext()
    rows: List[Dict] = []

    # Pattern 1: appendix page numbers like ﹝A-1﹞ 〔A-2〕 [A-3]  (8th revision style)
    APPENDIX_PAGE_RE = re.compile(r'[﹝〔\[]\s*A-\d+\s*[﹞〕\]]')
    # Pattern 2: cross-reference table header unique to 7th-revision appendix.
    #   Data pages say "... 對照 第6次 分 類 編 號 修訂 ..."  (with 號 separately)
    #   Appendix pages say "修訂前後對照號列" (號列 merged with 對照)
    # Pattern 3: amendment table header in 9th revision (pages 306+)
    APPENDIX_XREF_RE = re.compile(r'修訂前後對照號列|子類增刪修訂')

    # Name/definition x-range used to decide whether a page's text layer is readable.
    name_lo, defn_hi = COL_BOUNDS['name'][0], COL_BOUNDS['defn'][1]
    ocr_pages = 0

    for page_num in range(start_page, end_page):
        # Always read the text layer first — codes are ASCII and extract reliably
        # even on pages whose Chinese font is scrambled.
        words = extract_words_text(pdf_path, page_num)

        # Detect appendix / back-matter pages via text patterns and stop there.
        page_text = ' '.join(w['text'] for w in words)
        if APPENDIX_PAGE_RE.search(page_text) or APPENDIX_XREF_RE.search(page_text):
            print(f"    … stopping at appendix page {page_num + 1}", flush=True)
            break

        if not is_data_page(words):
            continue

        # use_ocr=True enables per-page OCR fallback: if this data page's text layer
        # has too few readable Chinese characters in the name/definition columns, the
        # embedded font is broken — re-extract the page image via OCR instead.
        if use_ocr:
            readable_cjk = sum(
                1 for w in words
                if w['top'] >= 160 and name_lo <= w['x0'] < defn_hi
                and re.search(r'[一-鿿]', w['text'])
            )
            if readable_cjk < 5:
                words = extract_words_ocr(pdf_path, page_num)
                ocr_pages += 1
                # OCR 'top' coordinates run ~55px smaller than pdfplumber's (a
                # mediabox/cropbox origin difference), so the major-category row on
                # sector-start pages sits at top~128 instead of ~173. Use a lower
                # min_y for OCR pages to capture it while still skipping the title
                # (top~53) and the column-header band (top~98-101).
                entries = parse_page(words, min_y=115.0)
                for entry in entries:
                    rows.append(context.build_row(entry, revision, year_start, year_end))
                if page_num % 20 == 0:
                    print(f"    … page {page_num + 1}/{total_pages}, {len(rows)} entries so far", flush=True)
                continue

        entries = parse_page(words)
        for entry in entries:
            row = context.build_row(entry, revision, year_start, year_end)
            rows.append(row)

        if page_num % 20 == 0:
            print(f"    … page {page_num + 1}/{total_pages}, {len(rows)} entries so far", flush=True)

    if ocr_pages:
        print(f"    … {ocr_pages} scrambled-font pages re-extracted via OCR", flush=True)

    # Remove entries that appeared before any 大類 was seen (foreword / table pages).
    # Some revisions omit intermediate levels (e.g. 6th revision sector G has no
    # explicit 中類 row), so we only enforce the top-level anchor (大類碼 present),
    # not the full ancestor chain.
    before = len(rows)
    rows = [
        r for r in rows
        if r['層級'] == '大類' or r.get('大類碼', '')
    ]
    if len(rows) < before:
        print(f"    … removed {before - len(rows)} entries with no 大類碼 (foreword)", flush=True)

    print(f"    → {len(rows)} entries extracted from {Path(pdf_path).name}", flush=True)

    COL_BOUNDS = saved_bounds
    return rows


# ---------------------------------------------------------------------------
# Revision configurations
# ---------------------------------------------------------------------------

BASE = Path(__file__).parent / 'raw_data'

REVISIONS = [
    {
        'label':      '第5次修訂',
        'year_start': 91,
        'year_end':   96,
        'output':     'industry_classification_ROC91-96.csv',
        'pdfs':       sorted(glob.glob(str(BASE / '稅務行業標準分類第5次修訂pdf全書' / '[A-P]§j√˛.pdf'))),
        'use_ocr':    False,
        'start_page': 0,   # All pages are data pages in section files
    },
    {
        'label':      '第6次修訂',
        'year_start': 97,
        'year_end':   101,
        'output':     'industry_classification_ROC97-101.csv',
        'pdfs':       [str(BASE / '中華民國稅務行業標準分類-第6次修訂-97-101.pdf')],
        'use_ocr':    False,
        'start_page': 0,
    },
    {
        'label':      '第7次修訂',
        'year_start': 102,
        'year_end':   106,
        'output':     'industry_classification_ROC102-106.csv',
        'pdfs':       [str(BASE / '中華民國稅務行業標準分類-第7次修訂-102_106.pdf')],
        'use_ocr':    False,
        'start_page': 0,
    },
    {
        'label':      '第8次修訂',
        'year_start': 107,
        'year_end':   111,
        'output':     'industry_classification_ROC107-111.csv',
        'pdfs':       [str(BASE / '中華民國稅務行業標準分類-第8次修訂-107_111.pdf')],
        'use_ocr':    False,
        'start_page': 0,
    },
    {
        'label':      '第9次修訂',
        'year_start': 112,
        'year_end':   116,
        'output':     'industry_classification_ROC112-116.csv',
        'pdfs':       [str(BASE / '中華民國稅務行業標準分類-第9次修訂-112-116.pdf')],
        'use_ocr':    True,   # Main body (pages 20-285) has a broken/scrambled font;
                              # the text layer is unusable, so OCR the page images.
        'start_page': 19,     # Pages 1-19 are front matter / TOC; data starts page 20 (index 19)
        'stop_page':  302,    # Pages 303+ are back matter and amendment tables (306-319).
                              # Pages 286-302 are the readable-font continuation (rest of R + S).
        'col_bounds': COL_BOUNDS_9TH,
    },
]

CSV_FIELDS = [
    '修訂版本', '通行年度起', '通行年度迄', '層級',
    '大類碼', '中類碼', '小類碼', '細類碼', '子類碼',
    '行業名稱', '定義', '對照前版編號',
]


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    out_dir = Path(__file__).parent / 'output'
    out_dir.mkdir(exist_ok=True)

    for rev in REVISIONS:
        print(f"\n{'='*60}")
        print(f"Revision: {rev['label']}  (ROC {rev['year_start']}-{rev['year_end']})")
        print(f"{'='*60}", flush=True)

        all_rows: List[Dict] = []

        for pdf_path in rev['pdfs']:
            if not Path(pdf_path).exists():
                print(f"  WARNING: file not found: {pdf_path}")
                continue
            rows = process_pdf(
                pdf_path=pdf_path,
                revision=rev['label'],
                year_start=rev['year_start'],
                year_end=rev['year_end'],
                use_ocr=rev['use_ocr'],
                start_page=rev['start_page'],
                stop_page=rev.get('stop_page'),
                col_bounds=rev.get('col_bounds'),
            )
            all_rows.extend(rows)

        # Write CSV
        out_path = out_dir / rev['output']
        with open(out_path, 'w', newline='', encoding='utf-8-sig') as f:
            writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
            writer.writeheader()
            writer.writerows(all_rows)

        print(f"\n  ✓ Written {len(all_rows)} rows → {out_path}")


if __name__ == '__main__':
    main()
