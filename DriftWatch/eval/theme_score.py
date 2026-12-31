"""Theme-shift accuracy test for DriftWatch. Read-only: it never writes to the database.

For each company:
1. Export its accepted articles from Postgres (via docker compose exec).
2. The local LLM proposes up to 5 broad topic themes, each with a one-line
   meaning, from titles only. Code picks the titles evenly from the first and
   last year, but the LLM never sees dates.
3. The LLM checks every pair of themes ("same topic under two names?");
   duplicate pairs are merged (union-find), and each merged group is renamed.
   If fewer than 3 themes are left, the script stops instead of continuing.
3b. A "sharpen" step rewrites the meanings so no product or example appears in
   two meanings (names stay the same).
4. The LLM gives every article ONE theme, or "Other", or
   "Not about this company" (no dates shown).
5. Plain code compares theme shares in the first year vs the last year.

Run from the inner DriftWatch folder, with Docker and the LM Studio server running:
    LLM_MODEL=<model id> .venv/bin/python eval/theme_score.py --check 20 2 4 5  # label check only
    LLM_MODEL=<model id> .venv/bin/python eval/theme_score.py 2 4 5             # full score
Labels are cached in theme_cache/v8/<model id>/, so a rerun does not ask the LLM again.
"""
from __future__ import annotations

import csv
import json
import os
import random
import re
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import numpy as np
import requests

# ---- Fixed before seeing any score. Do not change after the run. ----
MAX_THEMES = 5
TITLES_PER_YEAR = 40     # titles from the first year + the last year shown when proposing themes
MIN_THEMES = 3          # a merge that leaves fewer themes than this is treated as a failure
MIN_ARTICLES = 20        # per year, after dropping "Not about this company"
CHANGED_MOVED = 0.40     # at least 40% of the news moved to different themes
CHANGED_CHANCE = 0.05    # and luck explains it less than 5% of the time
SHUFFLES = 5000
OTHER_WARN = 0.30        # diagnostic only: above this share in "Other", the themes do not fit well
HAND_CHECK = 30          # articles exported for Syed to label by hand
SEED = 42
# ----------------------------------------------------------------------

OTHER = "Other"
NOT_ABOUT = "Not about this company"
LLM_URL = os.environ.get("LLM_URL", "http://localhost:1235/v1").rstrip("/")
CACHE_ROOT = Path("theme_cache/v8")
THEMES_FROM = Path("theme_cache/v6")  # v7/v8 changed only the label prompt: reuse v6 themes
# Articles already checked by hand (eval/round*_checked.csv): never used as
# prompt examples, never picked again for a new check.
EVAL_DIR = Path(__file__).parent

THEME_PROMPT = """You are sorting news coverage of {name}.
Below are article titles about {name}, in random order.
List at most {max_themes} broad, recurring business themes these articles are about.
Rules:
- Each theme name is 1 to 3 words.
- Themes are topics: what the company makes, sells or does. Not about one person or one single event.
- Each theme covers a WHOLE business line, product category or core business activity
  (for example "Gaming", not "Cloud Gaming"; "Pricing", not "Gas price cuts").
  Do not pick a narrow sub-part. Choose the themes that most of these articles are about.
- Every product or activity belongs to exactly one theme: two themes must never share an
  example (for example, headsets cannot be in two themes).
- Themes are never about change itself: no "pivot", "shift", "transition", "strategy change",
  "growth" or "trend" themes.
- Themes must not overlap: an article should clearly fit one theme, not several.
- Do not include "Other"; it is added automatically.
Answer with one theme per line, in this exact format and nothing else:
Theme name: one-line meaning

Titles:
{titles}"""

PAIR_PROMPT = """Two news themes about {name}:
A) {a}: {a_meaning}
B) {b}: {b_meaning}

Are A and B the SAME topic under two different names (duplicates)?
Answer "no" if they are different topics, even if one article could mention both.
Answer with only yes or no.
Answer:"""

SHARPEN_PROMPT = """News themes about {name}, with their meanings:
{themes}

Rewrite the meanings so they do not overlap: if a product, activity or example
appears in more than one meaning, keep it in only the ONE theme where it fits best
and remove it from the others. Keep every theme name exactly the same, and keep
the same number of themes.
Answer with one theme per line, in this exact format and nothing else:
Theme name: one-line meaning"""

RENAME_PROMPT = """These news themes about {name} are duplicates:
{themes}

Write ONE theme that covers all of them: a name of 1 to 3 words and a one-line
meaning. It must be a topic, not a change, pivot, shift or trend.
Answer in this exact format and nothing else:
Theme name: one-line meaning"""

LABEL_PROMPT = """Which ONE theme is this news article mainly about?
Themes:
{themes}
- {other}: about {name}, but none of the themes above is the main point
- {not_about}: the article is mainly about a different company or person

Rules:
1. If the article is mainly about a different company (a rival, partner or
   supplier) and {name} is only mentioned or compared, answer "{not_about}".
2. Choose the theme of the article's MAIN point, not one that is only
   mentioned. No theme is a default: if none is the main point, answer "{other}".

Article title: {title}
Article text: {text}

Answer with exactly ONE theme name, copied exactly. Nothing else.
Theme:"""


def ask_llm(prompt: str, model: str, max_tokens: int = 300) -> str:
    """Ask with thinking off.

    The chat endpoint ignored every thinking-off flag, so we build Qwen's chat
    format ourselves and pre-fill an empty <think></think> block. The model
    then answers straight away (3 tokens instead of 200 in our test).
    """
    raw_prompt = (
        f"<|im_start|>user\n{prompt}<|im_end|>\n"
        "<|im_start|>assistant\n<think>\n\n</think>\n\n"
    )
    body = {"model": model, "prompt": raw_prompt, "temperature": 0,
            "max_tokens": max_tokens, "stop": ["<|im_end|>"]}
    waits = [5, 10, 20, 30, 30]  # LM Link sometimes drops for a while; wait for it to reconnect
    for attempt in range(1, len(waits) + 2):
        try:
            response = requests.post(f"{LLM_URL}/completions", json=body, timeout=120)
            if response.ok:
                break
            problem = f"HTTP {response.status_code}: {response.text[:300]}"
        except requests.RequestException as exc:
            problem = f"{type(exc).__name__}: {exc}"
        if attempt > len(waits):
            sys.exit(f"LLM request failed {attempt} times. Last error: {problem}\n"
                     "Rerun the same command: finished labels are cached.")
        print(f"\n  LLM request failed ({problem.splitlines()[0][:120]}); retrying in {waits[attempt - 1]}s")
        time.sleep(waits[attempt - 1])
    text = response.json()["choices"][0]["text"] or ""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def pick_model() -> str:
    """Use the model named in LLM_MODEL, and check it is really loaded."""
    model = os.environ.get("LLM_MODEL", "").strip()
    if not model:
        sys.exit("Set LLM_MODEL to the exact model id (see: lms ps)")
    models = requests.get(f"{LLM_URL.removesuffix('/v1')}/api/v0/models", timeout=10).json()["data"]
    state = {m["id"]: m.get("state") for m in models}
    if state.get(model) != "loaded":
        sys.exit(f"Model {model!r} is not loaded (state: {state.get(model)}). Load it with lms load.")
    return model


def export_articles(entity_id: int) -> dict:
    sql = f"""
    SELECT json_build_object(
      'name', e.name, 'start', e.history_start, 'end', e.history_end,
      'articles', COALESCE((
        SELECT json_agg(json_build_object(
          'id', s.id, 'date', s.published_at::date, 'url', s.source_url,
          'title', COALESCE(s.title, ''), 'text', LEFT(COALESCE(s.raw_text, ''), 600)))
        FROM statements s
        WHERE s.entity_id = e.id AND s.embedding IS NOT NULL
          AND s.relevance_score IS NOT NULL AND s.published_at IS NOT NULL), '[]'))
    FROM entities e WHERE e.id = {int(entity_id)};"""
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "db", "sh", "-c",
         'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At'],
        input=sql, capture_output=True, text=True,
    )
    if result.returncode != 0:
        sys.exit(f"Database not reachable: {result.stderr.strip()}\nStart it with: docker compose up -d")
    out = result.stdout.strip()
    if not out:
        sys.exit(f"No entity with id {entity_id}")
    return json.loads(out)


def checked_ids() -> set[int]:
    ids: set[int] = set()
    for sheet in sorted(EVAL_DIR.glob("round*_checked.csv")):
        with sheet.open() as f:
            ids |= {int(row["id"]) for row in csv.DictReader(f)}
    return ids


def year_bounds(data: dict) -> tuple[date, date, date]:
    """(end of first year, start of last year, end of range)."""
    start, end = date.fromisoformat(data["start"]), date.fromisoformat(data["end"])
    return start.replace(year=start.year + 1), end.replace(year=end.year - 1), end


TEMPLATE_WORDS = {"theme name", "theme", "name", "one-line meaning", "meaning", "topic"}


def parse_themes(answer: str) -> dict[str, str]:
    """Read theme lines into {name: meaning}.

    Accepts "Name: meaning", "Name - meaning", and the model's habit of echoing
    the template ("Theme name: Name - meaning", or "Theme name: Name" followed
    by "one-line meaning: ..."). Template words are never taken as a name.
    """
    themes: dict[str, str] = {}
    pending = None  # a name still waiting for its meaning line
    for line in answer.splitlines():
        line = re.sub(r"^[\s\-*\d.)]+", "", line).replace("**", "").strip()
        label, sep, rest = line.partition(":")
        key = label.strip(" *_`").casefold()
        if sep and key in {"one-line meaning", "meaning"} and pending:
            themes[pending] = rest.strip()
            pending = None
            continue
        if sep and key in TEMPLATE_WORDS:
            line = rest.strip()          # drop the echoed "Theme name:" prefix
        name, meaning = line, ""
        for splitter in (":", " - ", " – ", " — "):
            if splitter in line:
                name, meaning = line.split(splitter, 1)
                break
        name, meaning = name.strip(" *_`"), meaning.strip()
        if (not name or len(name.split()) > 4 or name.casefold() in TEMPLATE_WORDS
                or name.casefold() in {OTHER.casefold(), NOT_ABOUT.casefold()}):
            continue
        if meaning:
            themes[name] = meaning
        else:
            pending = name
    return dict(list(themes.items())[:MAX_THEMES])


def theme_lines(themes: dict[str, str]) -> str:
    return "\n".join(f"- {name}: {meaning}" for name, meaning in themes.items())


def match_one(part: str, names: list[str]) -> str | None:
    clean = part.strip().strip(".\"'*- ").casefold()
    for name in names:
        if clean == name.casefold():
            return name
    for name in names:  # tolerate small extras like "Theme: AI chips"
        if name.casefold() in clean:
            return name
    return None


def parse_labels(answer: str, themes: list[str]) -> list[str]:
    """Turn the LLM answer into 1 or 2 theme names (or Other / Not about)."""
    first_line = (answer.splitlines() or [""])[0]
    names = themes + [OTHER, NOT_ABOUT]
    found: list[str] = []
    for part in first_line.split(";")[:1]:  # one theme per article
        name = match_one(part, names)
        if name and name not in found:
            found.append(name)
    if NOT_ABOUT in found:
        return [NOT_ABOUT]
    found = found[:2]
    if len(found) == 2 and OTHER in found:   # "AI ; Other" means just "AI"
        found.remove(OTHER)
    return found or [OTHER]


class Subject:
    """One company: its articles, themes and cached labels for one model."""

    def __init__(self, entity_id: int, model: str):
        self.id, self.model = entity_id, model
        self.data = export_articles(entity_id)
        self.name = self.data["name"]
        self.articles = self.data["articles"]
        self.path = CACHE_ROOT / re.sub(r"[^\w.-]", "_", model) / f"entity_{entity_id}.json"
        self.cache = json.loads(self.path.read_text()) if self.path.exists() else {}
        old = THEMES_FROM / self.path.parent.name / self.path.name
        if "themes" not in self.cache and old.exists():
            # Same themes as v6, fresh labels: so only the labeller changes.
            self.cache = {k: v for k, v in json.loads(old.read_text()).items()
                          if k not in ("labels", "raw")}
            self.cache.update(labels={}, raw={})
            self._save()
        if "themes" not in self.cache:
            self._make_themes()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.cache, indent=1))

    def _make_themes(self) -> None:
        excluded = checked_ids()
        first_cut, last_cut, end = year_bounds(self.data)
        rng = random.Random(SEED)
        first = [a["title"] for a in self.articles if a["title"] and a["id"] not in excluded
                 and date.fromisoformat(a["date"]) < first_cut]
        last = [a["title"] for a in self.articles if a["title"] and a["id"] not in excluded
                and last_cut < date.fromisoformat(a["date"]) <= end]
        # Even sample from both years, then mixed, so the LLM cannot tell which is which.
        titles = rng.sample(first, min(TITLES_PER_YEAR, len(first))) + \
            rng.sample(last, min(TITLES_PER_YEAR, len(last)))
        rng.shuffle(titles)
        proposed = parse_themes(ask_llm(THEME_PROMPT.format(
            name=self.name, max_themes=MAX_THEMES,
            titles="\n".join(f"- {t}" for t in titles)), self.model))
        merged, overlaps = self._merge(proposed)
        sharpened = self._sharpen(merged)
        if len(merged) < MIN_THEMES:
            # Not saved, so a rerun tries again instead of reusing a collapsed list.
            sys.exit(f"STOPPED: {self.name} merged down to {len(merged)} theme(s), fewer than "
                     f"{MIN_THEMES}.\n  proposed: {', '.join(proposed)}\n  duplicate pairs: "
                     f"{'; '.join(' + '.join(p) for p in overlaps)}")
        self.cache = {"proposed": proposed, "overlapping_pairs": overlaps,
                      "before_sharpen": merged, "themes": sharpened, "labels": {}, "raw": {}}
        self._save()

    def _sharpen(self, themes: dict[str, str]) -> dict[str, str]:
        """New meanings with no shared examples. Falls back to the old ones if names change."""
        answer = parse_themes(ask_llm(SHARPEN_PROMPT.format(
            name=self.name, themes=theme_lines(themes)), self.model))
        by_name = {n.casefold(): m for n, m in answer.items()}
        if {n.casefold() for n in themes} != set(by_name):
            print(f"  note: sharpen step changed the theme names for {self.name}; kept old meanings")
            return dict(themes)
        return {n: by_name[n.casefold()] for n in themes}

    def _merge(self, themes: dict[str, str]) -> tuple[dict[str, str], list[list[str]]]:
        """Ask about every pair; merge overlapping ones with union-find."""
        names = list(themes)
        parent = {n: n for n in names}

        def find(n: str) -> str:
            while parent[n] != n:
                parent[n] = parent[parent[n]]
                n = parent[n]
            return n

        overlaps = []
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                answer = ask_llm(PAIR_PROMPT.format(name=self.name, a=a, a_meaning=themes[a],
                                                    b=b, b_meaning=themes[b]), self.model, max_tokens=5)
                if answer.strip().casefold().startswith("yes"):
                    overlaps.append([a, b])
                    parent[find(b)] = find(a)

        groups: dict[str, list[str]] = {}
        for n in names:
            groups.setdefault(find(n), []).append(n)
        merged: dict[str, str] = {}
        for members in groups.values():
            if len(members) == 1:
                merged[members[0]] = themes[members[0]]
                continue
            renamed = parse_themes(ask_llm(RENAME_PROMPT.format(
                name=self.name, themes=theme_lines({m: themes[m] for m in members})), self.model))
            merged.update(renamed or {members[0]: themes[members[0]]})
        return merged, overlaps

    @property
    def themes(self) -> dict[str, str]:
        return self.cache["themes"]

    def label(self, article: dict) -> list[str]:
        key = str(article["id"])
        if key not in self.cache["labels"]:
            prompt = LABEL_PROMPT.format(
                name=self.name, themes=theme_lines(self.themes), other=OTHER,
                not_about=NOT_ABOUT, title=article["title"], text=article["text"])
            answer = ask_llm(prompt, self.model, max_tokens=30)
            self.cache["raw"][key] = answer
            self.cache["labels"][key] = parse_labels(answer, list(self.themes))
            self._save()
        return self.cache["labels"][key]


def share_vectors(label_lists: list[list[str]], columns: list[str]) -> np.ndarray:
    """One row per article; a single theme counts 1, two themes count half each."""
    rows = np.zeros((len(label_lists), len(columns)))
    for i, labels in enumerate(label_lists):
        for name in labels:
            rows[i, columns.index(name)] = 1 / len(labels)
    return rows


def moved_share(a: np.ndarray, b: np.ndarray) -> float:
    """Half the sum of share differences: the % of news that changed theme."""
    return float(np.abs(a.mean(axis=0) - b.mean(axis=0)).sum() / 2)


def print_themes(subject: Subject) -> None:
    print(f"{subject.name} (id {subject.id})")
    print(f"  proposed: {', '.join(subject.cache['proposed'])}")
    pairs = subject.cache.get("overlapping_pairs", [])
    print(f"  duplicate pairs merged: {'; '.join(' + '.join(p) for p in pairs) or 'none'}")
    if subject.cache.get("before_sharpen") and subject.cache["before_sharpen"] != subject.themes:
        print("  meanings before sharpen:")
        for name, meaning in subject.cache["before_sharpen"].items():
            print(f"    - {name}: {meaning}")
    print("  final themes:")
    for name, meaning in subject.themes.items():
        print(f"    - {name}: {meaning}")
    print(f"    - {OTHER} / {NOT_ABOUT}")


def check(ids: list[int], count: int, model: str) -> None:
    """Label a few NEW random articles and print them, so a person can check them."""
    subjects = [Subject(i, model) for i in ids]
    for subject in subjects:
        print_themes(subject)
    excluded = checked_ids()
    pool = [(s, a) for s in subjects for a in s.articles if a["id"] not in excluded]
    print()
    sample = random.Random(SEED + 1).sample(pool, min(count, len(pool)))
    for n, (subject, article) in enumerate(sample, 1):
        labels = subject.label(article)
        print(f"{n:2}. [{subject.name}] {article['title'][:100]}")
        print(f"      -> {' ; '.join(labels)}")
        print(f"      {article['url']}")
    print("\nOther share in this sample (small sample, just a hint):")
    for subject in subjects:
        labels = [subject.cache["labels"][str(a["id"])] for s2, a in sample if s2 is subject]
        others = sum(lab == [OTHER] for lab in labels)
        flag = "  <- above 30%" if labels and others / len(labels) > OTHER_WARN else ""
        print(f"  {subject.name}: {others}/{len(labels)} Other{flag}")
    print(f"\nModel: {model}")


def run(entity_id: int, model: str) -> None:
    subject = Subject(entity_id, model)
    print()
    print_themes(subject)
    for i, article in enumerate(subject.articles, 1):
        subject.label(article)
        print(f"  labelled {i}/{len(subject.articles)}", end="\r")

    columns = list(subject.themes) + [OTHER]
    first_cut, last_cut, end = year_bounds(subject.data)
    first, last, dropped = [], [], 0
    for article in subject.articles:
        labels = subject.cache["labels"][str(article["id"])]
        if labels == [NOT_ABOUT]:
            dropped += 1
            continue
        day = date.fromisoformat(article["date"])
        if day < first_cut:
            first.append(labels)
        elif last_cut < day <= end:
            last.append(labels)
    a, b = share_vectors(first, columns), share_vectors(last, columns)

    print(f"  dropped as not about {subject.name}: {dropped}")
    kept = first + last
    other_share = sum(lab == [OTHER] for lab in kept) / max(len(kept), 1)
    if other_share > OTHER_WARN:
        print(f"  WARNING: {other_share:.0%} of articles are 'Other' (limit {OTHER_WARN:.0%}): "
              f"the themes do not fit {subject.name} well. Report this with the result.")
    print(f"  {'theme':28} first year   last year")
    for j, name in enumerate(columns):
        pa = a[:, j].mean() if len(a) else 0
        pb = b[:, j].mean() if len(b) else 0
        print(f"  {name:28} {pa:6.0%}      {pb:6.0%}")

    if len(first) < MIN_ARTICLES or len(last) < MIN_ARTICLES:
        print(f"  RESULT: not enough articles (first year {len(first)}, last year {len(last)})")
    else:
        observed = moved_share(a, b)
        pooled, n = np.vstack([a, b]), len(a)
        rng = np.random.default_rng(SEED)
        noise = []
        for _ in range(SHUFFLES):
            order = rng.permutation(len(pooled))  # whole rows move: an article's themes stay together
            noise.append(moved_share(pooled[order[:n]], pooled[order[n:]]))
        chance = float((np.array(noise) >= observed).mean())
        verdict = "changed" if observed >= CHANGED_MOVED and chance < CHANGED_CHANCE else "steady"
        print(f"  moved={observed:.0%}  luck explains it {chance:.1%} of the time  RESULT: {verdict}"
              f"  (first year {len(first)}, last year {len(last)} articles)")

    # Blind hand-check sheet: no AI label and no date, so Syed's labels are his own.
    excluded = checked_ids()
    candidates = [a for a in subject.articles if a["id"] not in excluded]
    sample = random.Random(SEED).sample(candidates, min(HAND_CHECK, len(candidates)))
    sheet = subject.path.parent / f"hand_check_{entity_id}.csv"
    with sheet.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "title", "url", "text", "themes_to_choose_from", "my_label"])
        for art in sample:
            writer.writerow([art["id"], art["title"], art["url"], art["text"],
                             " | ".join(columns + [NOT_ABOUT]), ""])
    print(f"  hand-check sheet: {sheet}")


if __name__ == "__main__":
    args = sys.argv[1:]
    check_count = None
    if args[:1] == ["--check"]:
        check_count, args = int(args[1]), args[2:]
    ids = [int(x) for x in args]
    if not ids:
        sys.exit("Usage: LLM_MODEL=<id> .venv/bin/python eval/theme_score.py [--check N] <entity ids>")
    chosen = pick_model()
    print(f"LLM: {LLM_URL}  model: {chosen}\n")
    if check_count:
        check(ids, check_count, chosen)
    else:
        for entity in ids:
            run(entity, chosen)
        print(f"\nModel: {chosen}")
