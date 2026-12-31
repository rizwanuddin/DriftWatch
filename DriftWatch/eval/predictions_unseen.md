# Unseen-company test: predictions (written before any data was fetched)

Method: `eval/theme_score.py` with the v8 label prompt, locked in the commit
just before the one that adds this file (see `git log`). No changes after this file.

Settings for every company (same as Meta, Nvidia, Costco):
- Topic: "<Company> business strategy"
- Dates: 2021-10-01 to 2024-12-31
- Model: qwen3.5-9b-mlx, thinking off, temperature 0

Pass mark (unchanged): "changed" if at least 40% of the news moved theme
and luck explains it less than 5% of the time. Fewer than 20 articles in the
first or last year means "not enough articles" (no answer).

| Company | Prediction | Reason |
|---|---|---|
| WeWork | changed | went public in Oct 2021, filed for bankruptcy in Nov 2023 |
| Coca-Cola | steady | same drinks-and-brands business throughout |
| Procter & Gamble | steady | same household-goods business throughout |

After the run, I hand-label a fresh blind sheet of 30 articles per new company
and report that agreement number as the real labelling accuracy.

## Practice results (seen data, not proof)

Label prompt versions, agreement with my 90 hand labels (Meta, Nvidia, Costco):
v6 61%, v7 59%, v8 64%. Rule fixed before seeing v8: lock the best of the
three and stop tuning, so v8 is locked.

With v8: Meta changed (right). Costco changed (wrong: expected steady; 40%
moved, exactly at the pass mark, 1.6% chance; "Membership model" rose from
14% to 48% of the news). Nvidia not enough articles (26 / 11).
The pass mark was not moved to rescue Costco.
