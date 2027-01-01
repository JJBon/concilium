# Glossary

Plain definitions of every term the tutorial uses. The lesson where each term first matters is in
brackets.

| Term | Plain meaning |
|---|---|
| **agreement** | The values from all records are the same (after normalising), so no rule has to choose. [7] |
| **answer key** | A file with the right answers, written by a person, used to measure the engine. Here `tutorial/data/answers.json`. [11] |
| **attribute** | One property of an entity that the engine reconciles, such as `name` or `phone`. [7] |
| **batch mode** | Loading a whole table at once and recomputing every entity. The opposite of incremental mode. [1] |
| **benchmark** | A repeatable measurement on data with known answers, run before and after a change. [11] |
| **block, blocking** | Grouping records that share something simple (a key, a postcode) and only comparing records inside the same group, to avoid comparing everything with everything. [4] |
| **business key** | An identifier the outside world gives the thing and several systems copy, such as a registry id. Strong evidence of a match, not proof. [2] |
| **candidate, possible duplicate** | Two records a candidate rule thinks might be the same, which no match rule may join. They go to the steward queue. [8] |
| **candidate rule** | A rule that finds possible duplicates for a person to look at. It never joins records itself. [4, 8] |
| **chain** | Records joined through other records: A matches B, B matches C, so A, B and C are one entity. [6] |
| **claim** | What one source record says about an attribute in a conflict. [8] |
| **cluster** | The group of records that ends up as one entity after pairs are joined. [6] |
| **comparison level** | One of the ways a field of two records can compare in a matching model: exactly the same, nearly the same (say Jaro-Winkler at least 0.95), different, or missing. Each level has its own evidence. [5] |
| **competency question** | A plain question the exported graph must be able to answer, with a known answer. Together they are the contract for the ontology. A new definition starts from such questions too: they set what goes in. [10, 13] |
| **confirmed, proposed** | A record's status. Confirmed: someone checked it, or the source is trusted. Proposed: nobody checked it yet. [1, 7] |
| **conflict** | Values for one attribute that still differ after every survivorship rule has run. A person decides. [8] |
| **correction** | A record that says another record's value was wrong (the `corrects` column). [7] |
| **data vault** | A way to model a warehouse that keeps every source row: hubs (the business keys of a kind of thing), links (how things relate) and satellites (their details over time). Nothing is overwritten; history is insert-only. [14] |
| **decided_by** | The person who made a decision. The engine refuses a decision without one. [8] |
| **decision** | A person's answer to a steward queue item, kept with who decided and the question shown. [8] |
| **entity** | The real thing in the world that records are about: here, one business. [1] |
| **entity definition** | The file that says what an entity is and how to reconcile it: key, match rules, survivorship rules, views. Here `tutorial/data/entity.toml`. [2] |
| **evidence (m / u)** | How much one comparison level argues for a match: m divided by u, "N times more likely if they are the same". Below 1 it argues against. [5] |
| **exact matching** | Joining two records when a field is exactly equal. [2] |
| **F1** | One number combining precision and recall (their harmonic mean). [11] |
| **false merge, wrong merge** | Joining records that belong to different entities. Lowers precision. [11] |
| **format pattern** | A value with each letter written `A` and each digit `9`, punctuation and spaces kept: `TW-1001` is `AA-9999`. Shows how a column is typed without showing its values. [13] |
| **fuzzy matching** | Comparing how alike two values are ("Gorse Hil" and "Gorse Hill") instead of asking whether they are equal. The engine does it with a trained Splink model (lesson 5). [5] |
| **glue** | One ambiguous record that matches two different entities and, through a chain, merges them. [6] |
| **golden record** | The traditional idea of one single "best" record per entity. This engine builds several views instead. [9] |
| **Graph-Governed Data Vault** | Concilium's modelling approach, built for agents: a standard data vault whose business vault is where records are reconciled into stable entities, with marts and metrics generated from the model, and a knowledge graph (the ontology) that defines what each thing means and checks every layer. An agent can rely on the graph's rules instead of reading SQL. In a traditional data vault the master data comes from a separate MDM system. [14] |
| **guard** | The engine's rule that only a person may resolve a queue item, and the question shown is recorded. A model may only propose; an agent never records a person's answer: the person types `concilium decide` themselves. [8] |
| **incremental mode** | Adding one new record and recomputing only the entity it touches. Gives the same result as batch mode. [1] |
| **ingest** | Feeding new records in as they arrive, a small batch at a time (`concilium ingest`), each batch in one transaction. [13] |
| **key guard** | A check that stops a shared key from merging two records when none of their other details agrees (a copied or reused key); the pair goes to a person instead. It also holds a matching model's merges. [11] |
| **lineage** | For a value: which records it came from and which rule or decision picked it. [9] |
| **m and u probabilities** | In fuzzy matching: m is how often a field agrees when two records really match, u how often it agrees by chance. [5] |
| **master data** | The core things a business deals with again and again (customers, suppliers, products, places), kept in many systems. [1] |
| **match probability** | How likely two records are the same thing, from adding up the evidence of each field. [5] |
| **match rule** | A rule that joins two records when it fires: here `exact-key`, `normalised-key`, `name-postcode`. [2] |
| **matching model** | A fixed, trained Splink model that scores pairs (lesson 5). It is a rule, not an agent: reviewed, pinned by its SHA-256, and it merges only above `merge_at`. Not to be confused with **model** below. [5] |
| **MDM (master data management)** | The work of finding which records describe the same thing and deciding the right values, with a record of why. [1] |
| **MDM as code** | Keeping rules in files under version control, changing them through reviewed pull requests, and measuring every change. [12] |
| **missed match** | Two records that belong together but the engine kept apart. Lowers recall. [11] |
| **model** | In this project: an AI model or agent (not a **matching model**). It may propose, never decide. [8] |
| **most recent** | The survivorship rule where the newest value wins. [7] |
| **normalise, normalising** | Turning a value into a standard form before comparing: lower case, punctuation to spaces (letters of every script and their accents are kept), agreed word swaps. [3] |
| **ontology** | A shared, written-down vocabulary of the kinds of things and links in a domain, here in `ontology/core.ttl`. [10] |
| **pair** | Two records that a rule compared or matched. [2] |
| **precision** | Of the pairs the engine joined, the share that is right. [11] |
| **profile** | A first look at a raw file (`concilium profile`): per column, how often it is filled, how many distinct values, the format patterns, and suggestions for a key or a match rule, each with its reason. [13] |
| **proposal** | A model's or agent's suggested answer, with a reason. It changes no view until a person accepts it. [8] |
| **PROV-O** | The W3C vocabulary for provenance (where things came from), used for lineage. [10] |
| **RDF** | A standard way to write facts as a graph of subject, link, object. The engine exports lineage as RDF. [10] |
| **recall** | Of the pairs the engine should have joined, the share it found. [11] |
| **record** | One row that one system holds about something. [1] |
| **same-as link** | In a traditional data vault, a table that maps each duplicate business key to one chosen master key. Concilium's stable entity ids and id crosswalk do this job, and survive merges and splits. [14] |
| **SHACL, shape** | A W3C language for rules the data must obey; a shape is one such rule. A SHACL check reports what breaks. [10] |
| **source** | The system a record came from: here `registry`, `crm`, `invoicing`. [1] |
| **source precedence** | The survivorship rule where the most trusted source wins, in the order given in the entity definition. [7] |
| **Splink** | An open-source library for probabilistic (fuzzy) record linkage. The engine's probabilistic tier is trained with it, once, and Splink scores the pairs through the engine's adapter; the engine applies its thresholds, guards and survivorship to Splink's pairs. [5] |
| **steward** | The person who answers the questions rules cannot: conflicts and possible duplicates. [8] |
| **steward queue** | The list of items waiting for a steward. [8] |
| **survivorship** | Choosing which value of an attribute survives into a view, by rules tried in order. [7] |
| **threshold (merge_at, ask_at)** | The match probabilities at which the engine merges a pair (`merge_at`, by default 0.99; lower only for a model whose file records a **validation** at that threshold) or asks a person (`ask_at`, by default 0.5). [5] |
| **trap set** | A set of hard test cases written by someone else (here a separate agent; not blind, since its README lists the variants), to catch rules that only look good on their own examples. [11] |
| **validation (of a matching model)** | A test of a trained model on held-out records with known answers, never used for training: its precision and recall at one threshold, recorded in the model file with the test set's name and fingerprint. Only such a record lets a model merge below 0.99 by default. [5] |
| **view** | One reconciled picture of every entity, built by the rules from a chosen set of records: here `current` and `confirmed_only`. [9] |
| **when_key_missing** | A setting on a match rule: only use it when at least one of the two records has no business key. [3, 12] |
