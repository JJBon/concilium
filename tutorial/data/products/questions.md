# Questions the product list must answer

Written before the definition (lesson 13, the `mdm-model` skill). Each line of `entity.toml`
says which question, or which fact from `concilium profile`, it is there for. A column no
question needs is left out: `bin` (the warehouse shelf) and `rating` (webshop stars).

1. Which products do we sell, under which brand and pack size, and in which of our systems is
   each one listed?
2. What is each product's list price? (The catalogue sets list prices; the webshop may show a
   promotion.)
3. What does each product weigh, for shipping labels? (When the systems disagree, the value
   most of them give; a tie goes to a person.)
4. Which products are on sale in the webshop but missing from the catalogue?
