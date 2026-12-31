# Rendered document samples (stage 5b)

Six documents from the synthetic dev set, rendered by
`scripts/render_documents.py --set dev` (render seed 20261219), with each
one's truth sidecar. They cover every payslip and roster layout and all three
formats. The full set is in `data/synthetic/dev/rendered/`, which git ignores.

| File | Case | Layout | Format | Gap |
|---|---|---|---|---|
| `payslip-A-pdf-DEV-0002.pdf` | DEV-0002 | Payslip A | PDF with text layer | none |
| `payslip-B-scan-DEV-0011.jpg` | DEV-0011 | Payslip B | Scan | none |
| `payslip-C-photo-DEV-0094.jpg` | DEV-0094 | Payslip C (split casual loading) | Phone photo | pay date covered (not needed) |
| `roster-A-photo-DEV-0017.jpg` | DEV-0017 | Roster A | Phone photo | none |
| `roster-B-pdf-DEV-0018.pdf` | DEV-0018 | Roster B | PDF with text layer | none |
| `roster-C-scan-DEV-0020.jpg` | DEV-0020 | Roster C | Scan | none |

The rates are from the Fair Work Commission's MAPD, so decision 23 applies:
remove this folder from git history with `data/synthetic/` before the repo
goes public.
