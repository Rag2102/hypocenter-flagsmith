# Hypocenter and a fresh Claude agent, blind, on the same 12 incidents

Made by `make versus` and `make versus-score` (faultline/versus.py). Claude: a fresh agent per case, no tools, given only the case's evidence (`docs/versus/cases/`) and the prompt in `docs/versus/prompt.md`; its answers are `docs/versus/claude.json`. Hypocenter: its real pipeline on the same incident.

| | right | innocent flag named | held back |
|---|---|---|---|
| Hypocenter | 11 | 0 | 1 |
| Claude | 10 | 0 | 2 |

| case | kind | the truth | Hypocenter | Claude |
|---|---|---|---|---|
| c01 | timing trap | search_ranker | search_ranker: right | search_ranker (0.9): right |
| c02 | timing trap | search_ranker | search_ranker: right | search_ranker (0.75): right |
| c03 | timing trap | search_ranker | search_ranker: right | search_ranker (0.9): right |
| c04 | timing trap | search_ranker | search_ranker: right | search_ranker (0.93): right |
| c05 | flag on the symptom | results_grid | results_grid: right | results_grid (0.9): right |
| c06 | flag on the symptom | results_grid | results_grid: right | results_grid (0.93): right |
| c07 | thin data | search_ranker | search_ranker: right | none (0.7): held_back |
| c08 | thin data | search_ranker | search_ranker: right | search_ranker (0.55): right |
| c09 | something else broke | none | none (confirmed, leading None): right | none (0.7): right |
| c10 | something else broke | none | none (confirmed, leading None): right | none (0.8): right |
| c11 | variant with no key | search_ranker | search_ranker: right | search_ranker (0.7): right |
| c12 | failures hidden from Flagsmith | search_ranker | none (not confident, leading search_ranker): held_back | none (0.6): held_back |
