# Placement questions

Ask these together, in plain words, and say "it's fine not to know". Start at the first lesson
whose idea they are unsure of.

| Ask | If they can answer it well | Otherwise start at |
|---|---|---|
| "If three systems each have a row for the same shop, how many shops is that?" | they know records vs entities | lesson 1 |
| "Two rows have the same tax or registry number but different names. Same company?" | they know keys and their limits | lesson 2 |
| "How would you compare 'BIRCH AND SONS' with 'Birch & Sons'?" | they know normalising | lesson 3 |
| "Why not compare every row with every other row?" | they know blocking | lesson 4 |
| "Two rows disagree on the phone number. How would you pick one?" | they know survivorship | lesson 7 |
| "Who should decide when two trusted systems disagree?" | they know stewardship | lesson 8 |
| "How would you know your matching is good?" | they know precision and recall | lesson 11 |

Someone who answers all of them well can start at lesson 9 or go straight to the `mdm-explore`
or `mdm-rules` skill. Even then, offer lesson 8: the "agents suggest, people decide" guard is
specific to this project. Someone who wants to bring their own (synthetic) data can go to
lesson 13, which models a new dataset, and then to the `mdm-model` skill. Someone who works with dbt or
a data warehouse can go to lesson 14 after lesson 8: the model, accepted by them, becomes a
generated dbt project and a data vault.
