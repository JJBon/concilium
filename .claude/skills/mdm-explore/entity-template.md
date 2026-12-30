# Writing an entity definition with the person

Ask one question at a time, in plain words. Show the column names from the file's header and
offer your best guess (from `concilium profile FILE`, if you ran it); let the person confirm or
correct it. For a new dataset, the `mdm-model` skill starts from the questions the data must
answer and uses this page for the settings.

| Ask | Goes into |
|---|---|
| "What is one row about? A customer, a supplier, a product?" | `[entity] name` |
| "Which column is the row's own id in this file?" | `[fields] record_id` |
| "Which column says which system the row came from?" (if none, add one) | `[fields] source` |
| "Which column says when the row was last updated?" | `[fields] observed_at` |
| "Is there a column saying whether a row was checked? Which values mean checked?" | `[fields] status`, `[status_values] confirmed` |
| "Does any row say it corrects another row?" | `[fields] corrects` |
| "Is there an id that the outside world gives the thing, copied by several systems?" | `[key] fields` |
| "Is that id typed differently in different systems (case, dashes, spaces)?" | a `normalised` key rule, and a normaliser for the key field |
| "When there is no such id, which two or three columns together would convince you two rows are the same?" | a `normalised` match rule with `when_key_missing = true` |
| "Could two different things share those columns (same name and address, a successor, a variant)?" | more columns in that rule, or `[lookalike_guard]`; see below |
| "Which column alone should only make you *wonder* whether two rows are the same?" | a `[[candidate_rules]]` rule |
| "Which columns do you want reconciled?" | `[attributes.<column>]` |
| For each: "When sources disagree, what should win? Or should a person decide?" | its `survivorship` list, in order (below) |
| "Which system do you trust most, then next?" | `[sources] precedence` |
| "Do you need a view with only checked rows?" | `[[views]]` |

## Everything a definition accepts (`src/concilium/config.py`)

- **Match kinds** (`kind` of a match or candidate rule): `exact` (equal as typed, after
  trimming) and `normalised` (equal in normal form: the field's normaliser, or the built-in
  text form: Unicode NFC, lower case, anything but letters, marks and digits of any script to
  spaces, `[normalise.replace]` words swapped; accents are kept, fold them with a normaliser's
  `fold_accents` step). A rule may
  set `when_key_missing = true` (only pairs where a record has no key) and, on a `normalised`
  rule, `normalise = { field = "<normaliser>" }` for that rule only.
- **Survivorship rules**, tried in order until the remaining candidates agree; when none
  settles, the value is a conflict for a person:
  - `correction_supersedes`: a correction record (`[fields] corrects`) beats the record it
    corrects;
  - `confirmed_beats_proposed`: a checked value (`[fields] status` in `[status_values]
    confirmed`) beats an unchecked one;
  - `source_precedence`: the first source in `[sources] precedence` that gives a value;
  - `most_recent`: the newest `observed_at`; leave it out where a person should decide;
  - `most_sources`: the value the most sources give (one vote per source, or weighted by
    `[sources] trust = { crm = 1.0, web = 0.5 }`, or `trust = "ranking"`); a tie is not
    settled;
  - `ranked_sources`: the best-ranked source's value, from `[sources] ranking`, a file that
    `concilium rank-sources` estimates from how often each source agrees with the others,
    pinned with `ranking_sha256` (this rule needs it).
- **Normalisers**: `[normalise.fields] field = ["step", ...]` (or the name of one in
  `[normalisers] name = ["step", ...]`). Steps: `nfkc`, `casefold`, `fold_accents`,
  `fold_digraphs`, `punctuation`, `sort_words`, `postcode`, `id` (letters and digits only, upper
  case), `confusables`, `strip_zeros`, `isbn`, `person_name`, and with an argument `date:dmy`,
  `phone:44`, `name_list`, `vocab:<scheme>`, `drop:<scheme>`, `null_if:<scheme>`,
  `translit:<table>` (schemes in `vocab/`, or files in `[normalise] vocab = [...]`).
- **The key guard** `[key_guard]`: a shared key alone does not merge two records whose other
  `fields` strongly disagree (by `measure` `best`, `words`, `chars` or `exact`; thresholds
  `agree_at`, `chars_at`, `min_compared`, `max_agreeing`; `rules` it guards, `models`): a person
  is asked instead. Lesson 11.
- **The look-alike guard** `[lookalike_guard]`: two records whose `names` disagree while every
  `contact` detail agrees (`"street|postcode"`: either one) are not merged by a rule without the
  key or by the model; a person is asked. Settings as the key guard's, plus `normalise`.
- **Keyless bridges** `[keyless] bridges = "ask"` (the default): a record with no key that the
  missing-key rules link to records of two different keys joins neither; each link goes to a
  person. `"merge"` joins them all. Lesson 6.
- **Blocking** `[blocking]`: `max_block_size` (default 200; a bigger block is reported, not
  compared) and `max_comparisons` (a Splink model's limit).
- **The probabilistic tier** `[probabilistic]`: a Splink model or another matcher's pairs, with
  `merge_at` and `ask_at`. Lesson 5 and the `mdm-rules` skill; never write one without them.
- **Views** `[[views]] name = "current"`, and `only_confirmed = true` for checked rows only.

Rules the engine enforces: names are plain identifiers; there must be a business key and at
least one match rule; word replacements are words (letters, marks and digits of any script,
lower-cased by the engine).

Template (copy, then edit):

```toml
[entity]
name = "thing"

[fields]
record_id = "record_id"
source = "source"
observed_at = "updated_at"
# status = "status"
# corrects = "corrects"

# [status_values]
# confirmed = ["confirmed"]

[key]
fields = ["external_id"]

[[match_rules]]
name = "exact-key"
kind = "exact"
fields = ["external_id"]

[[match_rules]]
name = "normalised-key"
kind = "normalised"
fields = ["external_id"]

[[match_rules]]
name = "name-postcode"
kind = "normalised"
fields = ["name", "postcode"]
when_key_missing = true

[[candidate_rules]]
name = "same-name"
kind = "normalised"
fields = ["name"]

# [normalise.fields]
# external_id = ["id"]

[normalise.replace]
limited = "ltd"

# [lookalike_guard]
# names = ["name"]
# contact = ["postcode"]

[sources]
precedence = ["most_trusted", "next"]

[attributes.name]
survivorship = ["correction_supersedes", "source_precedence", "most_recent"]

# [attributes.phone]
# survivorship = ["most_sources"]
```

Check it loads before anything else:
`python -c "from concilium import EntityType; EntityType.from_toml('PATH')"`.
A `ConfigError` names the problem; explain it in plain words and fix it together.
