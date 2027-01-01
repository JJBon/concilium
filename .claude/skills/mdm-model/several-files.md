# Several files: a Data Vault model (mdm-model)

Part of the `mdm-model` skill ([SKILL.md](SKILL.md)); its rules hold here too.

After steps 1 and 2 of SKILL.md (the data is allowed; the questions are written to
`questions.md`, numbered Q1, Q2, ...), for files that describe different things (people, items, the events between them):

1. **Suggest.** Run `concilium model suggest FILE... --questions questions.md --out model.toml`
   (or the MCP `model_suggest` tool, which returns the TOML: write it to `model.toml` only if the
   person wants the file). It profiles the files together (`concilium profile FILE...` shows the
   same facts) and writes a draft: sources, hubs, links, satellites, a point-in-time table,
   information marts (a dimension per hub, a fact per link), checks and draft metrics, each
   with a `why`. It shows no values and calls no model. Tell the
   person what it found in two or three sentences: how many hubs, links and satellites, and how
   many open questions.
2. **One element at a time**, in this order: sources, hubs, links, satellites, the business
   vault, the marts, metrics, then the checks together. For each one say what it is in plain words (a hub
   is a kind of thing with a key the systems share; a link joins hubs, a transaction link is an
   event that is never updated; a satellite is the descriptive columns of one hub from one
   system, with their history), then its `why` in your own words, then ask: "Keep it as it is,
   change it, or drop it?" Change the file as the person says, and move on. For example: "The
   hub `member` is keyed by `email`: it is filled on every member row and on 88% of event
   rows, one person per value, and 20 emails are in both systems (one of them only when case
   is ignored, so it is compared normalised). The name is not a key: two members share one. Right?"
   A mart is a table for people who query tables directly: a dimension shows one hub's
   reconciled attributes (never a personal one), a fact one link's rows at the link's grain.
   Its `why` ends with the question to ask: are these the columns consumers need?
3. **Each `ask` is the person's question, not yours.** Read it out with the evidence and the
   options; never pick one yourself. If the evidence is weak, say so ("only 60% of the orders
   name a known customer").
4. **Metrics are drafts** (`draft = true`): read the question, the measure and how it is
   aggregated ("Q3, how long loans last on average: the average of `days` per loan"), and ask
   whether that is what the question means. A question listed with no metric (a list, a rate, no
   matching measure) is discussed, not invented.
5. **Acceptance is the person's.** When they accept an element, they set
   `accepted_by = "<their name>"` on it themselves (or tell you to remove `ask` or `draft` after
   they answered). **You never write `accepted_by`**, even when asked: it records a person's
   decision, like `concilium decide`.
6. **Check.** Run `concilium model check model.toml`. Explain each violation in plain words (it
   names the element, for example a link that joins a hub not in the model) and fix it with the
   person; then go through the open questions it lists, and the elements not yet accepted.
7. **What comes next**: the model is the input of the generated dbt project (raw vault, business
   vault, MetricFlow metrics; designed in `docs/design/modelling.md`, not built yet). Each hub
   can already be reconciled with an entity definition (steps 4 to 6 of SKILL.md, one hub at a time).

The worked example is the made-up library in `examples/library/` (its `model.toml` is the
draft `suggest` writes; `answers.json` explains what each element should be, and why).
