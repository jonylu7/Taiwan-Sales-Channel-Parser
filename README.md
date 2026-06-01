# Taiwan Sales Channel Parser

Parses five revisions of Taiwan's Tax Industry Standard Classification (中華民國稅務行業標準分類) PDFs into structured CSV files, split by the period each revision was in effect.

## Output

One CSV per revision in `output/`, covering ROC years 91–116 (2002–2027):

| File | Period | Total entries |
|------|--------|--------------|
| `industry_classification_ROC91-96.csv`   | 5th revision | ~2,671 |
| `industry_classification_ROC97-101.csv`  | 6th revision | ~3,022 |
| `industry_classification_ROC102-106.csv` | 7th revision | ~2,529 |
| `industry_classification_ROC107-111.csv` | 8th revision | ~2,472 |
| `industry_classification_ROC112-116.csv` | 9th revision | ~2,464 |

### CSV columns

| Column | Description |
|--------|-------------|
| `修訂版本` | Revision label |
| `通行年度起` | ROC year the revision took effect |
| `通行年度迄` | ROC year the revision expired |
| `層級` | Hierarchy level (大類/中類/小類/細類/子類) |
| `大類碼` | Major sector code (A–S) |
| `中類碼` | Medium group code (2 digits) |
| `小類碼` | Small group code (3 digits) |
| `細類碼` | Detail code (4 digits) |
| `子類碼` | Sub-code (`XXXX-NN`) |
| `行業名稱` | Industry name |
| `定義` | Definition |
| `對照前版編號` | Cross-reference to previous revision |

## Hierarchy

The classification uses a 5-level hierarchy:

```
大類  A              Agriculture, Forestry, Fishing & Animal Husbandry
  中類  01           Farming & Animal Husbandry
    小類  011        Crop Cultivation
      細類  0111     Rice Cultivation
        子類  0111-00  Rice Cultivation
```

## Usage

### Requirements

```bash
pip install pdfplumber pymupdf pillow pytesseract
```

### Run

```bash
python3 parse_industry_classifications.py
```

Place the PDF source files in `raw_data/` before running (see [Data Sources](#data-sources)).

## Data Sources

Source PDFs are the official publications by 財政部統計處 (Ministry of Finance, Statistics Department):

- 5th revision (ROC 91–96): 16 sector PDFs in `raw_data/稅務行業標準分類第5次修訂pdf全書/`
- 6th revision (ROC 97–101): `中華民國稅務行業標準分類-第6次修訂-97-101.pdf`
- 7th revision (ROC 102–106): `中華民國稅務行業標準分類-第7次修訂-102_106.pdf`
- 8th revision (ROC 107–111): `中華民國稅務行業標準分類-第8次修訂-107_111.pdf`
- 9th revision (ROC 112–116): `中華民國稅務行業標準分類-第9次修訂-112-116.pdf`

> **Note**: The 9th revision PDF uses CID-encoded fonts in its main body — approximately 117 entries will have empty `行業名稱`. Industry names for sectors R and S are recovered from the cross-reference appendix (pages 286–302).
