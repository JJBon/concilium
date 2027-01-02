"""The PostgreSQL protocol front end of the metrics (issue #57): ``concilium serve``.

BI tools (Power BI, Excel, Metabase, Superset, DBeaver, psql) connect as to PostgreSQL and see a
schema ``metrics`` with one table per metric. ``translate`` reads each SELECT into a
:class:`~concilium.metrics.MetricQuery`; :class:`~concilium.metrics.MetricService` has
MetricFlow write and run the SQL. ``catalog`` answers the drivers' questions about names and
types; ``protocol`` speaks the wire protocol; ``server`` routes statements and starts it all.
"""

from .server import ConfigError, Gateway, ServeConfig, make_server

__all__ = ["ConfigError", "Gateway", "ServeConfig", "make_server"]
