# Accuracy test results

Question: can DriftWatch tell a company whose news story changed from one whose
story stayed steady?

## Method (locked before the unseen test)

- Script: `eval/theme_score.py`, label prompt v8 (commit f157ba4).
- Predictions for the unseen companies were committed before their data was
  fetched (commit 659a6d7, `eval/predictions_unseen.md`).
- Local model: qwen3.5-9b-mlx in LM Studio, thinking off, temperature 0.
- For each company the model proposes up to 5 themes from article titles, then
  gives every article one theme, "Other" or "Not about this company".
- Score: how much of the news moved between themes from the first year to the
  last year, with a 5,000-shuffle test for luck.
- Pass mark: "changed" if at least 40% moved and luck explains it less than 5%
  of the time. Fewer than 20 articles in either year means no answer.
- Same settings for every company: topic "<Company> business strategy",
  2021-10-01 to 2024-12-31.

## Verdicts

Practice companies (seen while building the method, not proof):

| Company | Expected | Result | Moved | Luck | |
|---|---|---|---|---|---|
| Meta | changed | changed | 63% | 0.0% | right |
| Costco | steady | changed | 40% | 1.6% | wrong |
| Nvidia | changed | not enough articles (26 / 11) | - | - | no answer |

Unseen companies (predictions sealed first):

| Company | Predicted | Result | Moved | Luck | |
|---|---|---|---|---|---|
| WeWork | changed | steady | 31% | 23.9% | wrong |
| Coca-Cola | steady | steady | 34% | 12.7% | right |
| Procter & Gamble | steady | steady | 24% | 45.3% | right |

2 of 3 unseen predictions were right, but both were "steady", which a method
that always answers "steady" would also get. Across all six companies the
method caught one real change (Meta, seen data) and raised one false alarm
(Costco).

## Label agreement (reference labels vs the model)

Each company has a blind sheet of 30 random articles (no model labels shown).
**Correction:** the reference labels on these sheets were drafted by Claude
(a second, larger LLM), not hand-labelled by me, as `predictions_unseen.md`
planned. So these numbers show how often two different LLMs agree, not how
often the model matches a human. Human labels are still to do.

| Set | Agreement | Baseline |
|---|---|---|
| Practice (Meta, Nvidia, Costco), v6 / v7 / v8 prompt | 61% / 59% / 64% | 42% |
| Unseen (WeWork, Coca-Cola, P&G), v8 prompt | **50%** (45 / 90) | 31% |

Baseline = always answering the most common reference label for that
company (an optimistic guess that already knows the answers).

Per company (v8): Meta 67%, Nvidia 70%, Costco 57%, WeWork 30%, Coca-Cola 47%,
P&G 73%. The prompt was tuned 3 times on the practice labels and then locked, so the
unseen 50% is the fair model-vs-model number.

## What went wrong

1. **Topic shift is not strategy shift.** The score tracks what the news talks
   about. It caught Meta's move from metaverse to AI, but missed WeWork, whose
   change was financial (going public, then bankruptcy) while its business
   stayed the same. It flagged Costco because one story (membership fees)
   dominated late-2024 coverage.
2. **Off-topic articles get through.** 9 of the 30 WeWork reference labels were "Not about
   this company" (mostly the founder's new startups). The model gave most of
   them a WeWork theme, so the search and relevance filters upstream need work.
3. **Overlapping themes.** Many misses were between neighbouring themes
   (Metaverse vs Hardware, Membership vs Warehouse retail, Marketing vs
   Beverage portfolio). Some of this is a fuzzy task: the reference labels were
   not always consistent either.
4. **Too few articles.** Nvidia had 11 articles in its last year, below the
   20-article minimum.

## Conclusion

The theme score works for a clear change of business focus (Meta), but on
this small test it does not reliably separate changed from steady companies,
and its article labels agree with the reference labels only half the time
on unseen data. I
did not move the pass mark or retune after seeing these results.
