# Further reading

Public sources only. None of them is needed for the tutorial; they go deeper on one lesson each.

## Matching (lessons 2 to 6)

- I. P. Fellegi and A. B. Sunter, "A Theory for Record Linkage", *Journal of the American
  Statistical Association* 64 (328), 1969, pp. 1183-1210. The origin of m and u probabilities.
- P. Christen, *Data Matching: Concepts and Techniques for Record Linkage, Entity Resolution, and
  Duplicate Detection*, Springer, 2012. A full textbook: normalising, blocking, comparison,
  classification, evaluation.
- Splink documentation, <https://moj-analytical-services.github.io/splink/>. The open-source
  library behind the probabilistic tier; its tutorials explain blocking and match weights with
  pictures.

## Choosing values (lessons 7 to 9)

- X. L. Dong and D. Srivastava, *Big Data Integration*, Morgan & Claypool, 2015. Chapters on
  record linkage and on data fusion (choosing the true value when sources disagree).
- W3C, *PROV-O: The PROV Ontology*, <https://www.w3.org/TR/prov-o/>. The provenance vocabulary the
  engine's lineage export uses.

## Ontology and checks (lesson 10)

- W3C, *Shapes Constraint Language (SHACL)*, <https://www.w3.org/TR/shacl/>.
- W3C, *RDF 1.1 Primer*, <https://www.w3.org/TR/rdf11-primer/>.
- J. Talisman, *Ontology Pipeline*, Technics, 2026. The method this project follows. Printed pages:
  - competency questions as the scope and the acceptance test: p. 192-194, 298-299;
  - reviewing the question set regularly: p. 240;
  - validation suites, including each question as a query with its expected result: p. 230-232;
  - SHACL, and what a check does and does not do: p. 265-266, 288;
  - validation on every load, and keeping shapes in step with the ontology: p. 313-314;
  - entity resolution as a job of a knowledge graph: p. 268, 271, 278;
  - MDM and a semantic layer as two halves of one problem: p. 69-73;
  - merging duplicates while keeping every provenance record: p. 28-29;
  - the risk of asserting total identity between things that are only similar: p. 293-294;
  - governance: ownership, change control and who approves a change: p. 233-247.

## Measuring (lessons 11 and 12)

- Database Group Leipzig, "Benchmark datasets for entity resolution",
  <https://dbs.uni-leipzig.de/research/projects/benchmark-datasets-for-entity-resolution>. Public
  matching tasks with answer keys.
- The project's own reports in `bench/results/`, which compare the engine with Splink on public
  data.
