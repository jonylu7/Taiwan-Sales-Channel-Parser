# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Running the parser

```bash
python3 parse_industry_classifications.py
```

Outputs one CSV per revision to `output/`. Takes ~5 minutes total (PDF text extraction).

## Project overview

Parses five revisions of Taiwan's Tax Industry Standard Classification (中華民國稅務行業標準分類) PDFs into structured CSVs split by the period each revision was in effect (ROC calendar years).

**Output files** (in `output/`):
| File | Period | Total entries |
|------|--------|--------------|
| `industry_classification_ROC91-96.csv` | 5th revision | ~2671 |
| `industry_classification_ROC97-101.csv` | 6th revision | ~3022 |
| `industry_classification_ROC102-106.csv` | 7th revision | ~2529 |
| `industry_classification_ROC107-111.csv` | 8th revision | ~2472 |
| `industry_classification_ROC112-116.csv` | 9th revision | ~2464 |

**CSV columns**: `修訂版本`, `通行年度起`, `通行年度迄`, `層級`, `大類碼`, `中類碼`, `小類碼`, `細類碼`, `子類碼`, `行業名稱`, `定義`, `對照前版編號`

## 5-level hierarchy

| Level | 層級 | Code format | Example |
|-------|------|-------------|---------|
| 大類  | major  | Single letter A–S | `A` |
| 中類  | medium | 2 digits | `01` |
| 小類  | small  | 3 digits | `011` |
| 細類  | detail | 4 digits | `0111` |
| 子類  | sub    | `XXXX-NN` | `0111-00` |

## PDF source files (`raw_data/`)

- 5th revision: `稅務行業標準分類第5次修訂pdf全書/` — 16 sector PDFs named `A§j√˛.pdf` … `P§j√˛.pdf`
- 6th–9th revisions: single multi-sector PDFs

## Architecture

All logic is in `parse_industry_classifications.py`:

1. **Column mapping** (`COL_BOUNDS`): x-coordinates map words to columns (大類/中類/小類/細類/子類/行業名稱/定義/對照). Values are empirically measured and consistent across all revisions on A4 portrait.

2. **ADJACENT validation**: each code level is only accepted if its x-column is in the expected adjacent set — prevents foreword/header fragments from being misread as codes.

3. **`parse_row()` → `List[Dict]`**: returns one entry per code found on a PDF row. Some rows have multiple levels collapsed onto a single line (e.g. 中類+小類+細類 in 1:1:1 hierarchies); each gets its own entry.

4. **`HierarchyContext`**: carries forward ancestor codes across pages. Emits a fully-qualified row dict (`大類碼`, `中類碼`, `小類碼`, `細類碼`, `子類碼`) for every entry.

5. **`process_pdf()`**: drives page iteration with `start_page`/`stop_page` bounds, applies two appendix-detection patterns (bracket-style `﹝A-1﹞` and text-pattern `修訂前後對照號列`), filters entries lacking a 大類 anchor.

## Known PDF quirks

- **5th revision**: sector filenames use mangled encoding (`§j√˛`); glob pattern in `REVISIONS` handles it.
- **6th revision**: sector G has no explicit 中類 rows — jumps directly from 大類 G to 小類 codes. The loose ancestry filter (only requires 大類碼 present) handles this.
- **7th revision**: appendix "修訂前後對照號列" cross-reference pages start at page 281 (0-indexed 280); text detection stops processing there.
- **8th revision**: appendix uses `﹝A-1﹞`–`﹝A-16﹞` page numbers on pages 307–322; bracket detection stops there.
- **9th revision**: main body (pages 20–285) uses CID-encoded fonts → Chinese names are empty. Pages 286–302 are a cross-reference appendix in readable fonts that contains the sector R and S classification data not covered in the main body. `stop_page=302` captures both sections cleanly while excluding back matter (303–305) and annual amendment tables (306–319). ~117 entries will have empty `行業名稱`.
