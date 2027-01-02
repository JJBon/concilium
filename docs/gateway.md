# The PostgreSQL gateway: BI tools read the metrics

`concilium serve` lets a BI tool (Power BI, Excel, Tableau, Metabase, Superset, DBeaver, psql,
any PostgreSQL driver) read the metrics of a built dbt project (`concilium build`) as tables in
a schema `metrics`. Each metric is one table: its value column first, then the dimensions,
entities and time columns it can be grouped by.

The gateway computes nothing. It answers the tool's catalog queries (which schemas, tables and
columns there are) from the build, and reads each query on a metric table into a MetricFlow
request: the metric, the group-by (with the grain from `date_trunc` or a
`metric_time__<grain>` column), the filters, the order and the limit. **MetricFlow writes every
warehouse statement**, for the engine the project uses. A query the gateway cannot map to a
MetricFlow request exactly is refused with an error that says why and what to write instead;
it is never answered by guessing or by adding up rows.

It is read-only: every write and every DDL statement is refused (`25006`).

## Start it

```sh
concilium serve DBT_DIR [--model MODEL] [--host 127.0.0.1] [--port 5433] \
    [--tls-cert FILE --tls-key FILE | --tls-self-signed] [--users FILE] [--auth scram|password] \
    [--log FILE] [--max-connections 32] [--keep-open]
concilium serve --users FILE --add-user NAME    # asks for the password
```

| Option | What it does |
|---|---|
| `DBT_DIR`, `--model` | The built dbt project, and the model file it is checked against (by default the model it was generated from, found beside it). While the check fails, every metric query is refused with the reason, and the gateway says so when it starts. |
| `--host`, `--port` | Where to listen: `127.0.0.1:5433` by default. Any other address needs TLS and a users file, or the gateway does not start. |
| `--tls-cert`, `--tls-key` | The server certificate and its key (PEM). The way to serve Power BI and Excel (below). |
| `--tls-self-signed` | A certificate made at start (30 days, for `localhost` and `127.0.0.1`), kept in memory only: for tests and for tools that can skip the certificate check. |
| `--users` | The users file: who may sign in. Without one, only clients on the same machine connect, with no password (trust, loopback only). |
| `--auth` | `scram` (SCRAM-SHA-256, the default) or `password` (cleartext, for a driver without SCRAM; only over TLS when the client is not on the same machine). |
| `--log` | Append every statement as a JSON line (below). |
| `--max-connections` | More connections at once are refused (`53300`). |
| `--keep-open` | Hold the warehouse open between queries: faster, but while the gateway runs no other program can open it for writing (`mf query`, `dbt`; on Windows `concilium build` cannot replace it). Off by default. |

The gateway picks up a new `concilium build` between queries: the next query sees the new
metrics, and the catalog is rebuilt.

## Users

```sh
concilium serve --users gateway-users --add-user ada      # asks twice on a terminal
printf '%s\n' "$PASSWORD" | concilium serve --users gateway-users --add-user ada   # or from stdin
```

The file holds one `name:SCRAM-SHA-256$4096:salt$StoredKey:ServerKey` line per user, the
format PostgreSQL stores, written with mode 0600; the same command again replaces the
password. There is no option that takes a password on the command line, and no password
reaches the log. The file is read again when it changes, so adding a user needs no restart.

## Power BI and Excel: a certificate the client trusts

Power BI and Excel connect with Npgsql 4.0. With encryption on they check the server
certificate against the Windows certificate store and reject a self-signed one:

> The remote certificate is invalid according to the validation procedure.

Serve a certificate the Windows machine trusts with `--tls-cert` and `--tls-key`:

- **Your organisation's CA**: a certificate for the gateway's host name, from the CA the
  machines already trust.
- **mkcert** on one machine or a small team: `mkcert -install` on each client machine (it adds
  mkcert's local CA to the Windows store), then `mkcert gateway.example localhost 127.0.0.1` to
  make the certificate and key for the gateway.

`--tls-self-signed` is for tests and for clients that can skip the check: psql and libpq with
`sslmode=require`, Npgsql with `Trust Server Certificate=true`, pgjdbc with `sslmode=require`.
Tested on Windows: Npgsql 4.0.10 connects with `SSL Mode=Require;Trust Server Certificate=true`
and with SSL off; with the certificate check on it connects only with a trusted certificate.

## What a tool can ask

| The tool writes | The gateway asks MetricFlow for |
|---|---|
| `SELECT member, SUM(late_fees) FROM metrics.late_fees GROUP BY member` | `late_fees` by `member` |
| `SUM(m)`, `MEASURE(m)`, the bare `m` of an additive metric | the metric |
| `AVG(m)`, `MEASURE(m)`, the bare `m` of a metric that is not additive (an average, a ratio) | the metric, never re-aggregated |
| `date_trunc('month', metric_time)`, `CAST(date_trunc(...) AS timestamp)`, `metric_time__month` | `metric_time` at the grain `month` (day, week, month, quarter, year) |
| `WHERE` on dimensions, entities and time: `=`, `<>`, `<`, `IN`, `BETWEEN`, `LIKE`, `IS NULL`, `AND`, `OR`, `NOT`; `CURRENT_DATE - INTERVAL '1 month'` and `TO_TIMESTAMP(text, format)` folded to a constant | filters in MetricFlow's where syntax |
| `HAVING SUM(m) > 10` when grouping by entities only | a metric filter by those entities |
| `ORDER BY` a column, an alias, a position or the metric; `LIMIT`; `OFFSET 0` | the order and the limit |
| Power BI's nested `select ... from (select ...) "rows"` and Tableau's casts | flattened, then as above |
| `SELECT DISTINCT member__name FROM metrics.late_fees` (a tool's filter list) | `late_fees` by `member__name`, the metric's column left out: the values the metric has |
| `SELECT * FROM metrics.late_fees` | the metric by every column; `metric_time` and `metric_time__day` are one MetricFlow column |

Parameters of prepared statements (`$1`, `?`, `@p`) are bound as typed values, never pasted
into the text.

Refused, with a hint (`0A000` unless said):

- `COUNT(...)`: a metric table has no rows to count; ask for the metric.
- `SUM`, `MAX` or any other aggregate over a metric that is not additive, and `AVG` over an
  additive one: the metric's own definition is its only correct aggregation.
- An aggregate over an aggregate (`SELECT SUM(s) FROM (SELECT ..., SUM(m) s ... GROUP BY ...)`),
  a filter on an inner aggregate, a `LIMIT` inside a subquery.
- Joins, `UNION`, `WITH`, window functions, `EXTRACT` and other expressions on columns, `OFFSET`
  greater than 0, `ILIKE`, grains finer than a day.
- A table that is not a metric (`42P01`), a column the metric cannot be grouped by (`42703`).
- `HAVING` on a metric when grouping by a dimension that is not an entity.
- `FOR UPDATE`, `SELECT INTO`, `INSERT`, `UPDATE`, `DELETE`, DDL, `BEGIN READ WRITE`,
  `SET default_transaction_read_only = off` (`25006`).
- What MetricFlow or the model check refuses (`42501`, with MetricFlow's reason).

## The statement log

With `--log FILE` each statement is one JSON line: the time, the user, the application name,
the client's address, whether TLS was on, the route (`metric`, `catalog`, `set`, ...), whether
it succeeded, the time it took, the SQL and the parameters, the SQLSTATE and message of a
refusal, and for a metric query the MetricFlow request and the build it ran on. A statement
that names a password is logged without its text or parameters.

## Drivers

The catalog answers were checked against what each driver sends: psql 16 (`\d`, `\dt`,
`\d+`), psycopg 3, SQLAlchemy with psycopg2 (Superset), pgjdbc 42.7 (Metabase, DBeaver),
Npgsql 4.0.10 (Power BI, Excel) and 8.0, and Metabase 0.66. The recorded sessions are replayed
in `tests/test_pg_catalog.py`; `scripts/gateway-drivers/run.sh` runs pgjdbc and Npgsql in
Docker against a gateway on made-up metrics.

## Limits

- The gateway holds a small copy of `pg_catalog` and `information_schema` in an in-memory
  DuckDB, filled from the build; it holds no metric value. A catalog query runs there with no
  file system or extension access, one thread, a memory limit, 10 seconds and 100 000 rows.
- One thread per connection. MetricFlow queries run one at a time.
- No `COPY`, no `LISTEN`, no cursors declared in SQL, no channel binding in SCRAM.
