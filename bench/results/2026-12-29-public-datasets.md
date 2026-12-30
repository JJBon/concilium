# Benchmark: public datasets

Run on 2026-12-29, Python 3.12.12, Linux x86_64, DuckDB backend, in memory; Splink 5.0.0 on DuckDB as the reference. No model or cloud calls. Data downloaded by `bench/datasets.py` into a directory outside the repository and checked against pinned SHA-256 sums; nothing from the datasets is committed.

The engine runs with configuration only (the entity definitions in `bench/entities/`): exact and normalised rules, the rule kinds it has today. Splink runs a standard, untuned model as a reference point, not as a target. Pairs are counted after clustering for both (two records form a predicted pair when they end in one entity).

## Summary

| Dataset | Licence | Engine, best rule set: P / R / F1 | Splink p >= 0.5: P / R / F1 | Engine recall if a person accepts every correct queue item |
|---|---|---|---|---|
| Febrl 1 | clear for CI | `febrl-rules`: 1.000 / 0.954 / 0.976 | 1.000 / 1.000 / 1.000 | 0.972 |
| Febrl 2 | clear for CI | `febrl-rules`: 1.000 / 0.961 / 0.980 | 0.999 / 0.998 / 0.999 | 0.988 |
| Febrl 3 | clear for CI | `febrl-rules`: 1.000 / 0.949 / 0.974 | 1.000 / 1.000 / 1.000 | 0.977 |
| Febrl 4 (link 4a to 4b) | clear for CI | `febrl-rules`: 1.000 / 0.968 / 0.984 | 0.999 / 1.000 / 1.000 | 0.986 |
| Splink fake_1000 | clear for CI | `fake_1000-rules`: 1.000 / 0.486 / 0.655 | 1.000 / 0.860 / 0.925 | 0.626 |

Book fusion (local only), accuracy of `current` against the gold standard (strict): `book-raw` 0.00, `book-normalised` 0.12, `book-precedence` 0.75; naive majority vote, for reference, 0.74.

## Licences and credit

| Dataset | Licence | Clear for CI | Credit | Status |
|---|---|---|---|---|
| Febrl synthetic person records, data sets 1 to 4 | ANU Open Source License (derived from the Mozilla Public License 1.1). The Febrl manual says: 'The Febrl program code and associated documentation and data files are published under the ANU Open Source License'; it permits free use, modification and redistribution of the data files. The copies used here are the ones bundled in the recordlinkage package (BSD-3-Clause, Jonathan de Bruin). | yes | Febrl (Freely Extensible Biomedical Record Linkage), Peter Christen and Tim Churches, Australian National University; data files as packaged by the recordlinkage Python package, Jonathan de Bruin. | available |
| Splink built-in sample fake_1000 (1,000 made-up person records, labelled) | MIT License, Copyright (c) 2023 MoJ Analytical Services (repository LICENSE). | yes | Splink datasets, Ministry of Justice Analytical Services (MIT). | available |
| Data fusion: Book (AbeBooks author lists, 2007) | No licence or terms of use stated on the page: unclear, local benchmark only, not for CI or redistribution. | no (local only) | Collected from AbeBooks.com in 2007. Described in X. Yin, J. Han and P. S. Yu, 'Truth discovery with multiple conflicting information providers on the web', IEEE TKDE 20:796-808, 2008; and X. L. Dong, L. Berti-Equille and D. Srivastava, 'Integrating conflicting data: the role of source dependence', VLDB 2009. Data page: Xin Luna Dong. | available |
| Leipzig benchmark: Abt-Buy (product offers, perfect mapping) | Not read: the page did not answer. Treated as unclear, local benchmark only, not for CI or redistribution. | no (local only) | H. Koepcke, A. Thor and E. Rahm, 'Evaluation of entity resolution approaches on real-world match problems', PVLDB 3(1), 2010; Database Group, Leipzig University. | not downloaded: dbs.uni-leipzig.de timed out (no connection after 30-120 s) on 2026-12-29; no mirror used |
| Leipzig benchmark: DBLP-ACM (bibliographic records, perfect mapping) | Not read: the page did not answer. Treated as unclear, local benchmark only, not for CI or redistribution. | no (local only) | H. Koepcke, A. Thor and E. Rahm, PVLDB 3(1), 2010; Database Group, Leipzig University. | not downloaded: same site, unreachable on 2026-12-29 |

Scores on datasets marked "no (local only)" are a local benchmark only: not for CI, not for redistribution, not for a public claim.

## Matching

### Febrl 1

1000 records, 500 true entities, 500 true pairs.

| Run | Precision | Recall | F1 | Predicted pairs | Clusters | Exact clusters | Over-merged clusters | Split entities | Batch time |
|---|---|---|---|---|---|---|---|---|---|
| engine, `febrl-key` | 1.0000 | 0.9000 | 0.9474 | 450 | 550 | 450 | 0 | 50 | 0.34 s |
| engine, `febrl-rules` | 1.0000 | 0.9540 | 0.9765 | 477 | 523 | 477 | 0 | 23 | 0.24 s |
| Splink, p >= 0.5 | 1.0000 | 1.0000 | 1.0000 | 500 | 500 | 500 | 0 | 0 | 1.53 s (train + predict) |
| Splink, p >= 0.95 | 1.0000 | 0.9980 | 0.9990 | 499 | 501 | 499 | 0 | 1 | 1.53 s (train + predict) |

Steward queue (engine): possible duplicates the candidate rules left for a person.

| Run | Queue items | True pairs among them | True pairs not merged | Of those, in the queue as an item | Recovered if a person accepts every correct item | Recall then | Open conflicts (all attributes) |
|---|---|---|---|---|---|---|---|
| `febrl-key` | 36 | 36 | 50 | 36 | 36 | 0.9720 | 732 |
| `febrl-rules` | 9 | 9 | 23 | 9 | 9 | 0.9720 | 765 |

### Febrl 2

5000 records, 4000 true entities, 1934 true pairs.

| Run | Precision | Recall | F1 | Predicted pairs | Clusters | Exact clusters | Over-merged clusters | Split entities | Batch time |
|---|---|---|---|---|---|---|---|---|---|
| engine, `febrl-key` | 1.0000 | 0.8718 | 0.9315 | 1686 | 4089 | 3913 | 0 | 87 | 0.35 s |
| engine, `febrl-rules` | 1.0000 | 0.9612 | 0.9802 | 1859 | 4029 | 3971 | 0 | 29 | 0.34 s |
| Splink, p >= 0.5 | 0.9995 | 0.9984 | 0.9990 | 1932 | 4000 | 3997 | 1 | 1 | 7.94 s (train + predict) |
| Splink, p >= 0.95 | 1.0000 | 0.9984 | 0.9992 | 1931 | 4001 | 3999 | 0 | 1 | 7.94 s (train + predict) |

Steward queue (engine): possible duplicates the candidate rules left for a person.

| Run | Queue items | True pairs among them | True pairs not merged | Of those, in the queue as an item | Recovered if a person accepts every correct item | Recall then | Open conflicts (all attributes) |
|---|---|---|---|---|---|---|---|
| `febrl-key` | 183 | 181 | 248 | 181 | 224 | 0.9876 | 1152 |
| `febrl-rules` | 38 | 36 | 75 | 36 | 51 | 0.9876 | 1174 |

### Febrl 3

5000 records, 2000 true entities, 6538 true pairs.

| Run | Precision | Recall | F1 | Predicted pairs | Clusters | Exact clusters | Over-merged clusters | Split entities | Batch time |
|---|---|---|---|---|---|---|---|---|---|
| engine, `febrl-key` | 1.0000 | 0.8567 | 0.9228 | 5601 | 2291 | 1746 | 0 | 254 | 0.31 s |
| engine, `febrl-rules` | 1.0000 | 0.9486 | 0.9736 | 6202 | 2103 | 1904 | 0 | 96 | 0.23 s |
| Splink, p >= 0.5 | 1.0000 | 0.9998 | 0.9999 | 6537 | 2001 | 1999 | 0 | 1 | 4.17 s (train + predict) |
| Splink, p >= 0.95 | 1.0000 | 0.9995 | 0.9998 | 6535 | 2002 | 1998 | 0 | 2 | 4.17 s (train + predict) |

Steward queue (engine): possible duplicates the candidate rules left for a person.

| Run | Queue items | True pairs among them | True pairs not merged | Of those, in the queue as an item | Recovered if a person accepts every correct item | Recall then | Open conflicts (all attributes) |
|---|---|---|---|---|---|---|---|
| `febrl-key` | 651 | 651 | 937 | 651 | 787 | 0.9771 | 3367 |
| `febrl-rules` | 136 | 136 | 336 | 136 | 188 | 0.9774 | 3467 |

### Febrl 4 (link 4a to 4b)

10000 records, 5000 true entities, 5000 true pairs.

| Run | Precision | Recall | F1 | Predicted pairs | Clusters | Exact clusters | Over-merged clusters | Split entities | Batch time |
|---|---|---|---|---|---|---|---|---|---|
| engine, `febrl-key` | 1.0000 | 0.9122 | 0.9541 | 4561 | 5439 | 4561 | 0 | 439 | 0.33 s |
| engine, `febrl-rules` | 1.0000 | 0.9682 | 0.9838 | 4841 | 5159 | 4841 | 0 | 159 | 0.32 s |
| Splink, p >= 0.5 | 0.9992 | 1.0000 | 0.9996 | 5004 | 4999 | 4998 | 1 | 0 | 8.25 s (train + predict) |
| Splink, p >= 0.95 | 1.0000 | 1.0000 | 1.0000 | 5000 | 5000 | 5000 | 0 | 0 | 8.25 s (train + predict) |

Steward queue (engine): possible duplicates the candidate rules left for a person.

| Run | Queue items | True pairs among them | True pairs not merged | Of those, in the queue as an item | Recovered if a person accepts every correct item | Recall then | Open conflicts (all attributes) |
|---|---|---|---|---|---|---|---|
| `febrl-key` | 375 | 365 | 439 | 365 | 365 | 0.9852 | 7263 |
| `febrl-rules` | 98 | 88 | 159 | 88 | 88 | 0.9858 | 7520 |

### Splink fake_1000

1000 records, 251 true entities, 2031 true pairs.

| Run | Precision | Recall | F1 | Predicted pairs | Clusters | Exact clusters | Over-merged clusters | Split entities | Batch time |
|---|---|---|---|---|---|---|---|---|---|
| engine, `fake_1000-key` | 1.0000 | 0.3865 | 0.5575 | 785 | 601 | 75 | 0 | 176 | 0.14 s |
| engine, `fake_1000-rules` | 1.0000 | 0.4865 | 0.6545 | 988 | 536 | 88 | 0 | 163 | 0.14 s |
| Splink, p >= 0.5 | 1.0000 | 0.8597 | 0.9245 | 1746 | 328 | 187 | 0 | 64 | 0.80 s (train + predict) |
| Splink, p >= 0.95 | 1.0000 | 0.6854 | 0.8133 | 1392 | 418 | 133 | 0 | 118 | 0.80 s (train + predict) |

Steward queue (engine): possible duplicates the candidate rules left for a person.

| Run | Queue items | True pairs among them | True pairs not merged | Of those, in the queue as an item | Recovered if a person accepts every correct item | Recall then | Open conflicts (all attributes) |
|---|---|---|---|---|---|---|---|
| `fake_1000-key` | 253 | 253 | 1246 | 253 | 487 | 0.6263 | 368 |
| `fake_1000-rules` | 136 | 136 | 1043 | 136 | 284 | 0.6263 | 387 |

### Splink settings

- Comparisons: NameComparison(given_name), NameComparison(surname), DateOfBirthComparison(date_of_birth, %Y%m%d), DamerauLevenshteinAtThresholds(soc_sec_id, [1, 2]), ExactMatch(street_number, tf), LevenshteinAtThresholds(address_1, [1, 3]), JaroWinklerAtThresholds(suburb, [0.9]), ExactMatch(postcode, tf), ExactMatch(state). Blocking for prediction: given_name OR surname OR date_of_birth OR soc_sec_id OR postcode. Training: probability two random records match from soc_sec_id and (given_name, surname, date_of_birth) with recall 0.8; u by random sampling (max_pairs 1e7, seed 1); m by EM blocked on date_of_birth, then on (given_name, surname).
- The comparisons and training of Splink's own quick-start example on this dataset, with wider blocking (the example's blocking, (first_name, dob) OR surname, admits only 38% of the true pairs here and gave recall 0.43). Comparisons: NameComparison(first_name), JaroAtThresholds(surname), DateOfBirthComparison(dob), ExactMatch(city, tf), EmailComparison(email). Blocking for prediction: first_name OR surname OR dob OR email. Training: probability two random records match from (first_name, surname) with recall 0.7; u by random sampling (max_pairs 1e7, seed 1); m by EM blocked on (first_name, surname), then on email.
- Link type `dedupe_only`, except Febrl 4: `link_only` between 4a and 4b. Predictions kept at p >= 0.5, then connected components at 0.5 and at 0.95 (the threshold in Splink's own examples). All fields read as text.

## Data fusion: Book (local only)

33971 listings from 895 bookstores on 1265 books; gold standard on 100 books (author lists from the covers), silver standard on 1263 books.

Author lists are compared in the normal form of Dong, Berti-Equille and Srivastava (VLDB 2009, section 6.5): "preserves the order of the authors and the first name and last name (ignoring the middle name) of each author". Implemented in `bench/loaders.py` (`normalise_authors`): lower case, HTML entities decoded, accents dropped; role markers like "(Author)" or "(Edt)" split authors, other bracketed text is dropped; authors split on `;`, `/`, `and`, `&`, `with`; a part with commas is read as "Last, First" pairs unless every part has two or more words; each author is reduced to first and last name, letters only; "Not Available" counts as no list. Strict: the full first name must agree (so an initial is an error, as the paper counts incomplete names). Lenient: first initial and last name.

| Run | Standard | Accuracy (strict) | Accuracy (lenient) | Books answered | Books with an open conflict | Truth among the conflict's values | Distinct values per conflict | Batch time |
|---|---|---|---|---|---|---|---|---|
| engine, `book-raw` | gold | 0.0000 | 0.0000 | 0 of 100 | 100 (1.00 per book) | 96 (96.0%) | 4.8 | 0.47 s |
| engine, `book-raw` | silver | 0.0111 | 0.0119 | 16 of 1263 | 1247 (0.99 per book) | 1189 (95.3%) | 4.5 | 0.47 s |
| engine, `book-normalised` | gold | 0.1200 | 0.1200 | 12 of 100 | 88 (0.88 per book) | 84 (95.5%) | 5.3 | 0.44 s |
| engine, `book-normalised` | silver | 0.1156 | 0.1164 | 148 of 1263 | 1115 (0.88 per book) | 1057 (94.8%) | 4.9 | 0.44 s |
| engine, `book-precedence` | gold | 0.7500 | 0.7600 | 99 of 100 | 1 (0.01 per book) | 0 (0.0%) | 2.0 | 0.44 s |
| engine, `book-precedence` | silver | 0.7846 | 0.8036 | 1247 of 1263 | 16 (0.01 per book) | 6 (37.5%) | 2.2 | 0.44 s |
| reference: naive majority vote (not the engine) | gold | 0.7400 | 0.7500 | 100 of 100 | - | - | - | - |
| reference: naive majority vote (not the engine) | silver | 0.7973 | 0.8108 | 1263 of 1263 | - | - | - | - |

A book with an open conflict has no value in `current` (a person decides), so it counts as not answered and as wrong. Each book is at most one conflict per view (one attribute is fused), so "per book" is the share of books with a conflict. For comparison, the paper reports naive voting at 0.71 precision on the gold standard with its own cleaning.

## Incremental mode

Febrl 3, `febrl-key`: 4900 records loaded in batch, then the last 100 added one at a time: 66.9 ms per record; state afterwards equals the batch state: yes.

## Not run

- Leipzig benchmark: Abt-Buy (product offers, perfect mapping): not downloaded: dbs.uni-leipzig.de timed out (no connection after 30-120 s) on 2026-12-29; no mirror used.
- Leipzig benchmark: DBLP-ACM (bibliographic records, perfect mapping): not downloaded: same site, unreachable on 2026-12-29.

## Gaps found, most useful first

1. **No approximate comparison.** Rules compare exact or normalised values, so one typo, a swapped day and month or an abbreviated street name keeps two records apart. This is the whole recall gap to Splink on Febrl and most of it on fake_1000. What it would take: the probabilistic tier already planned (Splink scores pairs, the engine records them as proposals or as candidate items, never as silent merges), and a `similar` rule kind for candidate rules (Jaro-Winkler or Levenshtein over a threshold; DuckDB and Spark both have the functions, SQLGlot maps the names), with blocking so it does not compare every pair.
2. **No survivorship rule that settles a disagreement without dates or trust.** With no `observed_at`, no status and no source ranking, every disagreement is a conflict: nearly every book in the Book set is left to a person, and every typo inside a merged Febrl entity is a conflict on that attribute. What it would take: a `most_sources` rule (rank values by the number of distinct sources that give them; a window count in the same chain), and later a source-trust rule that estimates each source's accuracy from agreement (TruthFinder, ACCU), an iterative loop like the clustering one. Naive voting alone reaches the reference row in the Book table.
3. **One text normaliser for every attribute.** Values are compared lower-cased with punctuation removed, so "Knuth, Donald E." and "Donald E. Knuth" disagree and a conflict opens; the same holds for dates written two ways and ISBN-10 against ISBN-13. What it would take: named normalisers per attribute in the entity definition (person name, name list, date, identifier with check digit), as SQL macros so they still transpile, used in matching, survivorship and conflict detection alike. The Book `book-normalised` variant shows the effect when the pipeline does it before the engine.
4. **The steward queue floods when nothing settles.** One conflict per attribute per entity per view, with no ranking, gives thousands of items on 5,000 Febrl records. What it would take: gaps 2 and 3 first; then one queue item per entity listing its open attributes, an attribute flag for values not worth a person's time, and an order by how many sources disagree.
5. **A business key is required.** fake_1000 has none, so e-mail had to stand in, and `when_key_missing` then means "no e-mail". What it would take: allow entity types with no key, where every match rule applies to every pair.
6. **No one-to-one constraint for linking two sources.** Febrl 4 is a one-to-one link; the engine (and Splink's connected components) can join several records of one source. It did not cost precision here. What it would take: an optional constraint per source pair, applied after scoring (Splink has `cluster_using_single_best_links`).
7. **Untested: product and bibliographic matching** (Abt-Buy, DBLP-ACM), where no field is a key and titles need token similarity (Jaccard or TF-IDF over words). Expect the rule engine to find few pairs there until gap 1 is closed.

## Caveats

- **Small gold standards.** The Book gold standard has 100 books, so one book is one point of accuracy; the silver standard is partly produced by fusion methods that agreed, so it favours what those methods do.
- **The classic benchmarks are easy.** Papadakis, Kirielle, Christen and Palpanas, "A critical re-evaluation of benchmark datasets for (deep) learning-based matching algorithms" (ICDE 2024, arXiv:2307.01231), find that most established matching benchmarks pose fairly easy classification tasks. Febrl is generated with independent, random corruptions, so a near-perfect score from a probabilistic model is expected and says little about real data.
- **Synthetic people only.** Febrl and fake_1000 are generated; no real person's record is used, and no health data. Real registers have correlated errors, family members sharing addresses and names, and keys reused by mistake, none of which these sets test.
- **The rule sets are a first try.** They were written once, before the run, the way a user would, and not tuned on the results. The Splink model is a standard one, also untuned; its fake_1000 blocking was widened because the example's blocking admits few true pairs (see the settings).
- **Normalisation decides the Book scores.** The author-list normal form is an implementation of the paper's description, not the authors' code; different cleaning moves the numbers by several points (the paper reports naive voting at 0.71).
- **Time** is wall-clock on one laptop, in memory, single run; Splink time includes training.

## Changes made for this benchmark

- No change to the engine's matching, clustering or survivorship logic.
- Loaders in `bench/loaders.py` for the CSV dialects: Febrl's ", "-separated files (the engine's CSV reader would keep the space in column names), Splink's CSV, and the Book set's tab-separated listings inside a zip; each writes the engine's layout (`record_id`, `source`, `observed_at`, fields) outside the repository.
- The Book precedence variant's source ranking is computed from the data (listings per store) and injected into the definition at run time.

