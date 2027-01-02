"""The catalog answers: what a driver asks ``pg_catalog`` and ``information_schema`` about the
metric tables, answered from :meth:`MetricService.tables` (names, types, descriptions).

An in-memory DuckDB holds a small, faithful copy of the PostgreSQL catalog tables the drivers
read (``pg_catalog`` as schema ``pgc``, ``information_schema`` as ``isc``), filled from the
metric tables. A client's catalog query is parsed with SQLGlot as PostgreSQL; its catalog
tables, casts to reg* types and PostgreSQL-only functions are rewritten, and it runs there.
That SQL is about names and types, never about metrics: no metric value is ever in this
database, and the metric tables in it are empty.

The DuckDB is locked down: no file system, no extensions, one thread, a memory limit, a time
limit per query, and only the catalog tables (and unnest and generate_series) may be read.

OID columns are DuckDB UINTEGER here (nothing else uses that type), so a result column of that
type is sent as ``oid`` (Npgsql reads oid columns as uint and refuses an int8).

Built on the spike of issue #57 (what each driver sends is recorded in tests/pg_sessions/).
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Mapping
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp

from ..metrics import MetricTable
from . import pgtypes as T
from .errors import FEATURE_NOT_SUPPORTED, QUERY_CANCELED, UNDEFINED_TABLE, PgError
from .pgtypes import Field, Result

OID_BOOL, OID_BPCHAR, OID_BYTEA, OID_CHAR, OID_DATE = T.BOOL, T.BPCHAR, T.BYTEA, T.CHAR, T.DATE
OID_FLOAT4, OID_FLOAT8, OID_INT2, OID_INT4, OID_INT8 = T.FLOAT4, T.FLOAT8, T.INT2, T.INT4, T.INT8
OID_INTERVAL, OID_NAME, OID_NUMERIC, OID_OID, OID_TEXT = (
    T.INTERVAL,
    T.NAME,
    T.NUMERIC,
    T.OID,
    T.TEXT,
)
OID_TEXT_ARRAY, OID_TIME, OID_TIMESTAMP, OID_TIMESTAMPTZ = (
    T.TEXT_ARRAY,
    T.TIME,
    T.TIMESTAMP,
    T.TIMESTAMPTZ,
)
OID_UUID, OID_VARCHAR = T.UUID, T.VARCHAR

SERVER_VERSION = "14.0"
VERSION = "PostgreSQL 14.0 (Concilium metrics gateway) on x86_64-pc-linux-gnu, 64-bit"
MAX_ROWS = 100_000  # a catalog answer larger than this is refused
TIME_LIMIT = 10.0  # seconds a catalog query may run
MEMORY_LIMIT = "256MB"

NS_PG_CATALOG, NS_PUBLIC, NS_INFO, NS_METRICS = 11, 2200, 13000, 16390
DB_OID, ROLE_OID = 16384, 10
CLASS_PG_CLASS = 1259

# (oid, name, len, byval, category, array oid, receive proc); arrays are added from the list
BASE_TYPES = [
    (16, "bool", 1, True, "B", 1000, "boolrecv"),
    (17, "bytea", -1, False, "U", 1001, "bytearecv"),
    (18, "char", 1, True, "Z", 1002, "charrecv"),
    (19, "name", 64, False, "S", 1003, "namerecv"),
    (20, "int8", 8, True, "N", 1016, "int8recv"),
    (21, "int2", 2, True, "N", 1005, "int2recv"),
    (22, "int2vector", -1, False, "A", 1006, "int2vectorrecv"),
    (23, "int4", 4, True, "N", 1007, "int4recv"),
    (24, "regproc", 4, True, "N", 1008, "regprocrecv"),
    (25, "text", -1, False, "S", 1009, "textrecv"),
    (26, "oid", 4, True, "N", 1028, "oidrecv"),
    (27, "tid", 6, False, "U", 1010, "tidrecv"),
    (28, "xid", 4, True, "U", 1011, "xidrecv"),
    (29, "cid", 4, True, "U", 1012, "cidrecv"),
    (30, "oidvector", -1, False, "A", 1013, "oidvectorrecv"),
    (114, "json", -1, False, "U", 199, "json_recv"),
    (142, "xml", -1, False, "U", 143, "xml_recv"),
    (700, "float4", 4, True, "N", 1021, "float4recv"),
    (701, "float8", 8, True, "N", 1022, "float8recv"),
    (790, "money", 8, True, "N", 791, "cash_recv"),
    (1042, "bpchar", -1, False, "S", 1014, "bpcharrecv"),
    (1043, "varchar", -1, False, "S", 1015, "varcharrecv"),
    (1082, "date", 4, True, "D", 1182, "date_recv"),
    (1083, "time", 8, True, "D", 1183, "time_recv"),
    (1114, "timestamp", 8, True, "D", 1115, "timestamp_recv"),
    (1184, "timestamptz", 8, True, "D", 1185, "timestamptz_recv"),
    (1186, "interval", 16, False, "T", 1187, "interval_recv"),
    (1266, "timetz", 12, False, "D", 1270, "timetz_recv"),
    (1560, "bit", -1, False, "V", 1561, "bit_recv"),
    (1562, "varbit", -1, False, "V", 1563, "varbit_recv"),
    (1700, "numeric", -1, False, "N", 1231, "numeric_recv"),
    (2205, "regclass", 4, True, "N", 2210, "regclassrecv"),
    (2206, "regtype", 4, True, "N", 2211, "regtyperecv"),
    (2950, "uuid", 16, False, "U", 2951, "uuid_recv"),
    (3802, "jsonb", -1, False, "U", 3807, "jsonb_recv"),
]
PSEUDO_TYPES = [(2249, "record", "record_recv", 2287), (2278, "void", "void_recv", 0),
                (705, "unknown", "unknownrecv", 0), (2275, "cstring", "cstring_recv", 1263)]  # fmt: skip

DUCK_TO_PG = {
    "BOOLEAN": OID_BOOL, "TINYINT": OID_INT2, "SMALLINT": OID_INT2, "INTEGER": OID_INT4,
    "BIGINT": OID_INT8, "HUGEINT": OID_NUMERIC, "UINTEGER": OID_OID, "USMALLINT": OID_INT4,
    "UTINYINT": OID_INT2, "UBIGINT": OID_NUMERIC, "FLOAT": OID_FLOAT4, "DOUBLE": OID_FLOAT8,
    "VARCHAR": OID_TEXT, "BLOB": OID_BYTEA, "DATE": OID_DATE, "TIME": OID_TIME,
    "TIMESTAMP": OID_TIMESTAMP, "TIMESTAMP WITH TIME ZONE": OID_TIMESTAMPTZ,
    "INTERVAL": OID_INTERVAL, "UUID": OID_UUID, "VARCHAR[]": OID_TEXT_ARRAY,
    "TIMESTAMP_NS": OID_TIMESTAMP, "TIMESTAMP_MS": OID_TIMESTAMP, "TIMESTAMP_S": OID_TIMESTAMP,
    '"NULL"': OID_TEXT, "NULL": OID_TEXT,
}  # fmt: skip

PG_TYPE_NAME = {OID_BOOL: "bool", OID_INT2: "int2", OID_INT4: "int4", OID_INT8: "int8",
                OID_FLOAT4: "float4", OID_FLOAT8: "float8", OID_NUMERIC: "numeric",
                OID_TEXT: "text", OID_VARCHAR: "varchar", OID_DATE: "date",
                OID_TIMESTAMP: "timestamp", OID_TIMESTAMPTZ: "timestamptz", OID_NAME: "name",
                OID_CHAR: "char", OID_OID: "oid", OID_BPCHAR: "bpchar"}  # fmt: skip


DDL = """
CREATE SCHEMA pgc; CREATE SCHEMA isc; CREATE SCHEMA metrics; CREATE SCHEMA public;
CREATE TABLE pgc.pg_namespace(oid UINTEGER, nspname VARCHAR, nspowner UINTEGER, nspacl VARCHAR);
CREATE TABLE pgc.pg_class(oid UINTEGER, relname VARCHAR, relnamespace UINTEGER, reltype UINTEGER,
  reloftype UINTEGER, relowner UINTEGER, relam UINTEGER, relfilenode UINTEGER,
  reltablespace UINTEGER, relpages INTEGER, reltuples FLOAT, relallvisible INTEGER,
  reltoastrelid UINTEGER, relhasindex BOOLEAN, relisshared BOOLEAN, relpersistence VARCHAR,
  relkind VARCHAR, relnatts SMALLINT, relchecks SMALLINT, relhasrules BOOLEAN,
  relhastriggers BOOLEAN, relhassubclass BOOLEAN, relrowsecurity BOOLEAN,
  relforcerowsecurity BOOLEAN, relispopulated BOOLEAN, relreplident VARCHAR,
  relispartition BOOLEAN, relrewrite UINTEGER, relfrozenxid UINTEGER, relminmxid UINTEGER,
  relacl VARCHAR, reloptions VARCHAR[], relpartbound VARCHAR, relhasoids BOOLEAN);
CREATE TABLE pgc.pg_attribute(attrelid UINTEGER, attname VARCHAR, atttypid UINTEGER,
  attstattarget INTEGER, attlen SMALLINT, attnum SMALLINT, attndims INTEGER,
  attcacheoff INTEGER, atttypmod INTEGER, attbyval BOOLEAN, attstorage VARCHAR,
  attalign VARCHAR, attnotnull BOOLEAN, atthasdef BOOLEAN, atthasmissing BOOLEAN,
  attidentity VARCHAR, attgenerated VARCHAR, attisdropped BOOLEAN, attislocal BOOLEAN,
  attinhcount INTEGER, attcollation UINTEGER, attacl VARCHAR, attoptions VARCHAR[],
  attfdwoptions VARCHAR[], attmissingval VARCHAR, attcompression VARCHAR);
CREATE TABLE pgc.pg_type(oid UINTEGER, typname VARCHAR, typnamespace UINTEGER, typowner UINTEGER,
  typlen SMALLINT, typbyval BOOLEAN, typtype VARCHAR, typcategory VARCHAR,
  typispreferred BOOLEAN, typisdefined BOOLEAN, typdelim VARCHAR, typrelid UINTEGER,
  typsubscript UINTEGER, typelem UINTEGER, typarray UINTEGER, typinput UINTEGER,
  typoutput UINTEGER, typreceive UINTEGER, typsend UINTEGER, typmodin UINTEGER,
  typmodout UINTEGER, typanalyze UINTEGER, typalign VARCHAR, typstorage VARCHAR,
  typnotnull BOOLEAN, typbasetype UINTEGER, typtypmod INTEGER, typndims INTEGER,
  typcollation UINTEGER, typdefaultbin VARCHAR, typdefault VARCHAR, typacl VARCHAR);
CREATE TABLE pgc.pg_proc(oid UINTEGER, proname VARCHAR, pronamespace UINTEGER,
  proowner UINTEGER, prolang UINTEGER, prorettype UINTEGER, proargtypes VARCHAR,
  prokind VARCHAR, proretset BOOLEAN, pronargs SMALLINT, proargnames VARCHAR[],
  prosrc VARCHAR, proisagg BOOLEAN, proiswindow BOOLEAN);
CREATE TABLE pgc.pg_range(rngtypid UINTEGER, rngsubtype UINTEGER, rngmultitypid UINTEGER,
  rngcollation UINTEGER, rngsubopc UINTEGER, rngcanonical UINTEGER, rngsubdiff UINTEGER);
CREATE TABLE pgc.pg_enum(oid UINTEGER, enumtypid UINTEGER, enumsortorder FLOAT,
  enumlabel VARCHAR);
CREATE TABLE pgc.pg_description(objoid UINTEGER, classoid UINTEGER, objsubid INTEGER,
  description VARCHAR);
CREATE TABLE pgc.pg_shdescription(objoid UINTEGER, classoid UINTEGER, description VARCHAR);
CREATE TABLE pgc.pg_database(oid UINTEGER, datname VARCHAR, datdba UINTEGER, encoding INTEGER,
  datlocprovider VARCHAR, datcollate VARCHAR, datctype VARCHAR, datistemplate BOOLEAN,
  datallowconn BOOLEAN, datconnlimit INTEGER, datlastsysoid UINTEGER,
  dattablespace UINTEGER, datacl VARCHAR);
CREATE TABLE pgc.pg_roles(oid UINTEGER, rolname VARCHAR, rolsuper BOOLEAN, rolinherit BOOLEAN,
  rolcreaterole BOOLEAN, rolcreatedb BOOLEAN, rolcanlogin BOOLEAN, rolreplication BOOLEAN,
  rolconnlimit INTEGER, rolpassword VARCHAR, rolvaliduntil TIMESTAMP, rolbypassrls BOOLEAN,
  rolconfig VARCHAR[]);
CREATE TABLE pgc.pg_user(usename VARCHAR, usesysid UINTEGER, usecreatedb BOOLEAN,
  usesuper BOOLEAN, userepl BOOLEAN, usebypassrls BOOLEAN, passwd VARCHAR,
  valuntil TIMESTAMP, useconfig VARCHAR[]);
CREATE TABLE pgc.pg_auth_members(roleid UINTEGER, member UINTEGER, grantor UINTEGER,
  admin_option BOOLEAN);
CREATE TABLE pgc.pg_settings(name VARCHAR, setting VARCHAR, unit VARCHAR, category VARCHAR,
  short_desc VARCHAR, extra_desc VARCHAR, context VARCHAR, vartype VARCHAR, source VARCHAR,
  min_val VARCHAR, max_val VARCHAR, enumvals VARCHAR[], boot_val VARCHAR, reset_val VARCHAR,
  sourcefile VARCHAR, sourceline INTEGER, pending_restart BOOLEAN);
CREATE TABLE pgc.pg_index(indexrelid UINTEGER, indrelid UINTEGER, indnatts SMALLINT,
  indnkeyatts SMALLINT, indisunique BOOLEAN, indisprimary BOOLEAN, indisexclusion BOOLEAN,
  indimmediate BOOLEAN, indisclustered BOOLEAN, indisvalid BOOLEAN, indcheckxmin BOOLEAN,
  indisready BOOLEAN, indislive BOOLEAN, indisreplident BOOLEAN, indkey SMALLINT[],
  indcollation UINTEGER[], indclass UINTEGER[], indoption SMALLINT[], indexprs VARCHAR,
  indpred VARCHAR);
CREATE TABLE pgc.pg_constraint(oid UINTEGER, conname VARCHAR, connamespace UINTEGER,
  contype VARCHAR, condeferrable BOOLEAN, condeferred BOOLEAN, convalidated BOOLEAN,
  conrelid UINTEGER, contypid UINTEGER, conindid UINTEGER, conparentid UINTEGER,
  confrelid UINTEGER, confupdtype VARCHAR, confdeltype VARCHAR, confmatchtype VARCHAR,
  conislocal BOOLEAN, coninhcount INTEGER, connoinherit BOOLEAN, conkey SMALLINT[],
  confkey SMALLINT[], conbin VARCHAR, consrc VARCHAR);
CREATE TABLE pgc.pg_attrdef(oid UINTEGER, adrelid UINTEGER, adnum SMALLINT, adbin VARCHAR,
  adsrc VARCHAR);
CREATE TABLE pgc.pg_inherits(inhrelid UINTEGER, inhparent UINTEGER, inhseqno INTEGER,
  inhdetachpending BOOLEAN);
CREATE TABLE pgc.pg_am(oid UINTEGER, amname VARCHAR, amhandler UINTEGER, amtype VARCHAR);
CREATE TABLE pgc.pg_tablespace(oid UINTEGER, spcname VARCHAR, spcowner UINTEGER,
  spcacl VARCHAR, spcoptions VARCHAR[]);
CREATE TABLE pgc.pg_collation(oid UINTEGER, collname VARCHAR, collnamespace UINTEGER,
  collowner UINTEGER, collprovider VARCHAR, collisdeterministic BOOLEAN, collencoding INTEGER,
  collcollate VARCHAR, collctype VARCHAR);
CREATE TABLE pgc.pg_extension(oid UINTEGER, extname VARCHAR, extowner UINTEGER,
  extnamespace UINTEGER, extrelocatable BOOLEAN, extversion VARCHAR);
CREATE TABLE pgc.pg_trigger(oid UINTEGER, tgrelid UINTEGER, tgname VARCHAR, tgfoid UINTEGER,
  tgtype SMALLINT, tgenabled VARCHAR, tgisinternal BOOLEAN, tgconstrrelid UINTEGER);
CREATE TABLE pgc.pg_rewrite(oid UINTEGER, rulename VARCHAR, ev_class UINTEGER,
  ev_type VARCHAR);
CREATE TABLE pgc.pg_depend(classid UINTEGER, objid UINTEGER, objsubid INTEGER,
  refclassid UINTEGER, refobjid UINTEGER, refobjsubid INTEGER, deptype VARCHAR);
CREATE TABLE pgc.pg_sequence(seqrelid UINTEGER, seqtypid UINTEGER, seqstart BIGINT,
  seqincrement BIGINT, seqmax BIGINT, seqmin BIGINT, seqcache BIGINT, seqcycle BOOLEAN);
CREATE TABLE pgc.pg_foreign_table(ftrelid UINTEGER, ftserver UINTEGER, ftoptions VARCHAR[]);
CREATE TABLE pgc.pg_foreign_server(oid UINTEGER, srvname VARCHAR);
CREATE TABLE pgc.pg_partitioned_table(partrelid UINTEGER, partstrat VARCHAR);
CREATE TABLE pgc.pg_policy(oid UINTEGER, polname VARCHAR, polrelid UINTEGER, polcmd VARCHAR,
  polpermissive BOOLEAN, polroles UINTEGER[], polqual VARCHAR, polwithcheck VARCHAR);
CREATE TABLE pgc.pg_event_trigger(oid UINTEGER, evtname VARCHAR);
CREATE TABLE pgc.pg_cast(oid UINTEGER, castsource UINTEGER, casttarget UINTEGER,
  castfunc UINTEGER, castcontext VARCHAR, castmethod VARCHAR);
CREATE TABLE pgc.pg_operator(oid UINTEGER, oprname VARCHAR, oprnamespace UINTEGER);
CREATE TABLE pgc.pg_language(oid UINTEGER, lanname VARCHAR);
CREATE TABLE pgc.pg_opclass(oid UINTEGER, opcmethod UINTEGER, opcname VARCHAR,
  opcnamespace UINTEGER, opcdefault BOOLEAN);
CREATE TABLE pgc.pg_statistic_ext(oid UINTEGER, stxrelid UINTEGER, stxname VARCHAR,
  stxnamespace UINTEGER, stxowner UINTEGER, stxstattarget INTEGER, stxkeys SMALLINT[],
  stxkind VARCHAR[], stxexprs VARCHAR);
CREATE TABLE pgc.pg_publication(oid UINTEGER, pubname VARCHAR, puballtables BOOLEAN);
CREATE TABLE pgc.pg_publication_rel(oid UINTEGER, prpubid UINTEGER, prrelid UINTEGER,
  prqual VARCHAR, prattrs SMALLINT[]);
CREATE TABLE pgc.pg_publication_namespace(oid UINTEGER, pnpubid UINTEGER, pnnspid UINTEGER);
CREATE TABLE pgc.pg_stat_activity(datid UINTEGER, datname VARCHAR, pid INTEGER,
  usename VARCHAR, application_name VARCHAR, client_addr VARCHAR, backend_start TIMESTAMP,
  state VARCHAR, query VARCHAR);
CREATE TABLE pgc.pg_locks(locktype VARCHAR, pid INTEGER, mode VARCHAR, granted BOOLEAN);
CREATE TABLE pgc.pg_prepared_xacts(transaction UINTEGER, gid VARCHAR);
CREATE TABLE pgc.pg_matviews(schemaname VARCHAR, matviewname VARCHAR, matviewowner VARCHAR,
  tablespace VARCHAR, hasindexes BOOLEAN, ispopulated BOOLEAN, definition VARCHAR);
CREATE TABLE pgc.pg_tables(schemaname VARCHAR, tablename VARCHAR, tableowner VARCHAR,
  tablespace VARCHAR, hasindexes BOOLEAN, hasrules BOOLEAN, hastriggers BOOLEAN, rowsecurity BOOLEAN);
CREATE TABLE pgc.pg_views(schemaname VARCHAR, viewname VARCHAR, viewowner VARCHAR,
  definition VARCHAR);
CREATE TABLE pgc.pg_indexes(schemaname VARCHAR, tablename VARCHAR, indexname VARCHAR,
  tablespace VARCHAR, indexdef VARCHAR);
CREATE TABLE pgc.pg_stat_user_tables(relid UINTEGER, schemaname VARCHAR, relname VARCHAR,
  n_live_tup BIGINT);
CREATE TABLE isc.schemata(catalog_name VARCHAR, schema_name VARCHAR, schema_owner VARCHAR,
  default_character_set_catalog VARCHAR, default_character_set_schema VARCHAR,
  default_character_set_name VARCHAR, sql_path VARCHAR);
CREATE TABLE isc.tables(table_catalog VARCHAR, table_schema VARCHAR, table_name VARCHAR,
  table_type VARCHAR, self_referencing_column_name VARCHAR, reference_generation VARCHAR,
  user_defined_type_catalog VARCHAR, user_defined_type_schema VARCHAR,
  user_defined_type_name VARCHAR, is_insertable_into VARCHAR, is_typed VARCHAR,
  commit_action VARCHAR);
CREATE TABLE isc.columns(table_catalog VARCHAR, table_schema VARCHAR, table_name VARCHAR,
  column_name VARCHAR, ordinal_position INTEGER, column_default VARCHAR, is_nullable VARCHAR,
  data_type VARCHAR, character_maximum_length INTEGER, character_octet_length INTEGER,
  numeric_precision INTEGER, numeric_precision_radix INTEGER, numeric_scale INTEGER,
  datetime_precision INTEGER, interval_type VARCHAR, interval_precision INTEGER,
  character_set_catalog VARCHAR, character_set_schema VARCHAR, character_set_name VARCHAR,
  collation_catalog VARCHAR, collation_schema VARCHAR, collation_name VARCHAR,
  domain_catalog VARCHAR, domain_schema VARCHAR, domain_name VARCHAR, udt_catalog VARCHAR,
  udt_schema VARCHAR, udt_name VARCHAR, scope_catalog VARCHAR, scope_schema VARCHAR,
  scope_name VARCHAR, maximum_cardinality INTEGER, dtd_identifier VARCHAR,
  is_self_referencing VARCHAR, is_identity VARCHAR, identity_generation VARCHAR,
  identity_start VARCHAR, identity_increment VARCHAR, identity_maximum VARCHAR,
  identity_minimum VARCHAR, identity_cycle VARCHAR, is_generated VARCHAR,
  generation_expression VARCHAR, is_updatable VARCHAR);
CREATE TABLE isc.views(table_catalog VARCHAR, table_schema VARCHAR, table_name VARCHAR,
  view_definition VARCHAR, check_option VARCHAR, is_updatable VARCHAR, is_insertable_into VARCHAR,
  is_trigger_updatable VARCHAR, is_trigger_deletable VARCHAR, is_trigger_insertable_into VARCHAR);
CREATE TABLE isc.routines(specific_catalog VARCHAR, specific_schema VARCHAR,
  specific_name VARCHAR, routine_catalog VARCHAR, routine_schema VARCHAR,
  routine_name VARCHAR, routine_type VARCHAR, data_type VARCHAR);
CREATE TABLE isc.table_constraints(constraint_catalog VARCHAR, constraint_schema VARCHAR,
  constraint_name VARCHAR, table_catalog VARCHAR, table_schema VARCHAR, table_name VARCHAR,
  constraint_type VARCHAR, is_deferrable VARCHAR, initially_deferred VARCHAR,
  enforced VARCHAR);
CREATE TABLE isc.key_column_usage(constraint_catalog VARCHAR, constraint_schema VARCHAR,
  constraint_name VARCHAR, table_catalog VARCHAR, table_schema VARCHAR, table_name VARCHAR,
  column_name VARCHAR, ordinal_position INTEGER, position_in_unique_constraint INTEGER);
CREATE TABLE isc.referential_constraints(constraint_catalog VARCHAR, constraint_schema VARCHAR,
  constraint_name VARCHAR, unique_constraint_catalog VARCHAR,
  unique_constraint_schema VARCHAR, unique_constraint_name VARCHAR, match_option VARCHAR,
  update_rule VARCHAR, delete_rule VARCHAR);
CREATE TABLE isc.constraint_column_usage(table_catalog VARCHAR, table_schema VARCHAR,
  table_name VARCHAR, column_name VARCHAR, constraint_catalog VARCHAR,
  constraint_schema VARCHAR, constraint_name VARCHAR);
CREATE TABLE isc.character_sets(character_set_catalog VARCHAR, character_set_schema VARCHAR,
  character_set_name VARCHAR, character_repertoire VARCHAR, form_of_use VARCHAR,
  default_collate_catalog VARCHAR, default_collate_schema VARCHAR,
  default_collate_name VARCHAR);
CREATE TABLE isc.enabled_roles(role_name VARCHAR);
CREATE TABLE isc.applicable_roles(grantee VARCHAR, role_name VARCHAR, is_grantable VARCHAR);
CREATE TABLE isc.table_privileges(grantor VARCHAR, grantee VARCHAR, table_catalog VARCHAR,
  table_schema VARCHAR, table_name VARCHAR, privilege_type VARCHAR, is_grantable VARCHAR,
  with_hierarchy VARCHAR);
CREATE TABLE isc.parameters(specific_schema VARCHAR, specific_name VARCHAR,
  ordinal_position INTEGER, parameter_mode VARCHAR, parameter_name VARCHAR, data_type VARCHAR);
"""

# functions PostgreSQL has and DuckDB lacks (or answers from its own catalog); a call to
# one of these names is renamed to pgf_<name>
MACROS = {
    "version": f"() AS '{VERSION}'",
    "format_type": """(t, m) AS (SELECT CASE
        WHEN __ft.typname = 'numeric' AND m > 0 THEN 'numeric(' || ((m - 4) >> 16) || ',' || ((m - 4) & 65535) || ')'
        WHEN __ft.typname = 'varchar' AND m > 0 THEN 'character varying(' || (m - 4) || ')'
        WHEN __ft.typname = 'varchar' THEN 'character varying'
        WHEN __ft.typname = 'int4' THEN 'integer' WHEN __ft.typname = 'int8' THEN 'bigint'
        WHEN __ft.typname = 'int2' THEN 'smallint' WHEN __ft.typname = 'float8' THEN 'double precision'
        WHEN __ft.typname = 'float4' THEN 'real' WHEN __ft.typname = 'bool' THEN 'boolean'
        WHEN __ft.typname = 'timestamp' THEN 'timestamp without time zone'
        WHEN __ft.typname = 'timestamptz' THEN 'timestamp with time zone'
        WHEN __ft.typname = 'bpchar' THEN 'character'
        WHEN __ft.typname LIKE '\\_%' ESCAPE '\\' THEN substr(__ft.typname, 2) || '[]'
        ELSE __ft.typname END FROM pgc.pg_type __ft WHERE __ft.oid = t)""",
    "pg_get_expr": "(e, r, p := false) AS e",
    "pg_get_userbyid": "(o) AS (SELECT __r.rolname FROM pgc.pg_roles __r WHERE __r.oid = o)",
    "obj_description": "(o, c := NULL) AS (SELECT __d.description FROM pgc.pg_description __d WHERE __d.objoid = o AND __d.objsubid = 0 LIMIT 1)",
    "col_description": "(o, n) AS (SELECT __d.description FROM pgc.pg_description __d WHERE __d.objoid = o AND __d.objsubid = n LIMIT 1)",
    "shobj_description": "(o, c) AS NULL::VARCHAR",
    "pg_table_is_visible": "(o) AS true",
    "pg_type_is_visible": "(o) AS true",
    "pg_function_is_visible": "(o) AS true",
    "has_table_privilege": "(a, b := NULL, c := NULL) AS true",
    "has_schema_privilege": "(a, b := NULL, c := NULL) AS true",
    "has_database_privilege": "(a, b := NULL, c := NULL) AS true",
    "has_any_column_privilege": "(a, b := NULL, c := NULL) AS true",
    "has_column_privilege": "(a, b := NULL, c := NULL, d := NULL) AS true",
    "pg_has_role": "(a, b := NULL, c := NULL) AS true",
    "pg_backend_pid": "() AS 4242",
    "pg_encoding_to_char": "(e) AS 'UTF8'",
    "pg_is_in_recovery": "() AS false",
    "pg_postmaster_start_time": "() AS TIMESTAMP '2027-01-01 00:00:00'",
    "pg_get_indexdef": "(a, b := 0, c := false) AS NULL::VARCHAR",
    "pg_get_constraintdef": "(a, b := false) AS NULL::VARCHAR",
    "pg_get_viewdef": "(a, b := false) AS NULL::VARCHAR",
    "pg_get_triggerdef": "(a, b := false) AS NULL::VARCHAR",
    "pg_get_function_identity_arguments": "(a) AS ''",
    "pg_get_function_result": "(a) AS ''",
    "pg_get_function_arguments": "(a) AS ''",
    "pg_total_relation_size": "(a) AS 0::BIGINT",
    "pg_relation_size": "(a, b := NULL) AS 0::BIGINT",
    "pg_table_size": "(a) AS 0::BIGINT",
    "pg_indexes_size": "(a) AS 0::BIGINT",
    "pg_database_size": "(a) AS 0::BIGINT",
    "pg_size_pretty": "(a) AS '0 bytes'",
    "txid_current": "() AS 1::BIGINT",
    "inet_server_addr": "() AS '127.0.0.1'",
    "inet_server_port": "() AS 5433",
    "inet_client_addr": "() AS '127.0.0.1'",
    "array_upper": "(a, d) AS len(a)",
    "array_lower": "(a, d) AS CASE WHEN len(a) > 0 THEN 1 END",
    "pg_get_keywords": "() AS TABLE SELECT 'select' AS word, 'R' AS catcode, 'reserved' AS catdesc",
    "current_schemas": "(b) AS ['pg_catalog', 'metrics', 'public']",
    "pg_tablespace_location": "(a) AS ''",
    "pg_function_is_visible2": "(a) AS true",
    "quote_ident": "(a) AS '\"' || a || '\"'",
    "pg_get_serial_sequence": "(a, b) AS NULL::VARCHAR",
    "pg_is_other_temp_schema": "(a) AS false",
    "pg_my_temp_schema": "() AS 0::UINTEGER",
    "to_regclass": "(a) AS (SELECT __c.oid FROM pgc.pg_class __c WHERE __c.relname = split_part(a, '.', -1) LIMIT 1)",
    "age": "(a) AS 0",
    "_pg_expandarray": "(a) AS {'x': a[1], 'n': 1}",
    "pg_relation_is_publishable": "(a) AS false",
    "pg_get_statisticsobjdef_columns": "(a) AS ''",
    "array_to_string": "(a, s, n := NULL) AS array_to_string(a, s)",
    "txid_snapshot_xmin": "(a) AS 0",
}


def duck_field(name: str, duck_type: Any) -> Field:
    """A result column of the catalog DuckDB, as the PostgreSQL type a driver expects."""
    t = str(duck_type).upper()
    m = re.match(r"DECIMAL\((\d+),\s*(\d+)\)", t)
    if m:
        p, s = int(m.group(1)), int(m.group(2))
        return Field(name, OID_NUMERIC, ((p << 16) | s) + 4)
    if t.endswith("[]"):
        elem = DUCK_TO_PG.get(t[:-2], OID_TEXT)
        return Field(name, T.ARRAY_OF.get(elem, OID_TEXT_ARRAY))
    return Field(name, DUCK_TO_PG.get(t, OID_TEXT))


# the types of the metric tables' columns: PostgreSQL type, DuckDB type of the empty copy
PG_TYPE_OF = {
    "text": (OID_TEXT, "text", "VARCHAR"), "integer": (OID_INT8, "int8", "BIGINT"),
    "decimal": (OID_NUMERIC, "numeric", "DECIMAL(38,10)"), "float": (OID_FLOAT8, "float8", "DOUBLE"),
    "date": (OID_DATE, "date", "DATE"), "timestamp": (OID_TIMESTAMP, "timestamp", "TIMESTAMP"),
    "boolean": (OID_BOOL, "bool", "BOOLEAN"),
}  # fmt: skip


class _Never(exp.Expression):
    """Stands for a SQLGlot class an older SQLGlot does not have: nothing is an instance."""


def _cls(name: str) -> type:
    return getattr(exp, name, _Never)


_FORMAT, _CURRENT_SCHEMA = _cls("Format"), _cls("CurrentSchema")

# the tables a catalog query may read (after rewriting), and the table functions
_FUNCTION_TABLES = {"unnest", "generate_series", "generate_subscripts"}
# DuckDB functions a catalog query may not call (external access is off as well)
_DENIED_FUNCTION = re.compile(
    r"^(duckdb_|pragma|read_|glob|sniff_|parquet_|iceberg_|delta_|query|which_secret|"
    r"getvariable|setvariable|current_setting|checkpoint|force_checkpoint|install|load|"
    r"enable_|disable_|test_|sql_auto_complete|icu_|summary|repeat|range)",
    re.I,
)


def _split_macro(body: str) -> tuple[str, list[str]]:
    """A macro "(a, b := false) AS ..." as "(a, b) AS ..." and the defaults of its parameters
    (None for a required one); calls are padded with the defaults (DuckDB 1.1 does not accept a
    default parameter given by position)."""
    m = re.match(r"\(([^)]*)\)(.*)", body, re.S)
    assert m, body
    names, defaults = [], []
    for part in [x.strip() for x in m.group(1).split(",") if x.strip()]:
        n, _, d = part.partition(":=")
        names.append(n.strip())
        defaults.append(d.strip() or None)
    return "(" + ", ".join(names) + ")" + m.group(2), defaults


_MACRO_BODY: dict[str, str] = {}
_MACRO_DEFAULTS: dict[str, list[str | None]] = {}
for _name, _body in MACROS.items():
    _MACRO_BODY[_name], _MACRO_DEFAULTS[_name] = _split_macro(_body)


def _pad_macro_calls(tree: exp.Expression) -> exp.Expression:
    for node in list(tree.find_all(exp.Anonymous)):
        name = (node.name or "").lower()
        if not name.startswith("pgf_"):
            continue
        defaults = _MACRO_DEFAULTS.get(name[4:])
        if defaults is None:
            continue
        args = list(node.expressions)
        if len(args) > len(defaults):
            raise PgError(f"function {name[4:]} takes at most {len(defaults)} arguments", "42883")
        for d in defaults[len(args) :]:
            if d is None:
                raise PgError(f"function {name[4:]} needs more arguments", "42883")
            args.append(sqlglot.parse_one(d, read="duckdb"))
        node.set("expressions", args)
    return tree


def _order_by_output_names(tree: exp.Expression) -> exp.Expression:
    """ORDER BY a bare name that is an output column: by its position (PostgreSQL resolves
    output names first; DuckDB 1.1 calls it ambiguous when two tables have that column)."""
    for sel in tree.find_all(exp.Select):
        order = sel.args.get("order")
        if order is None:
            continue
        names = [e.alias_or_name for e in sel.expressions]
        for o in order.expressions:
            c = o.this
            if isinstance(c, exp.Column) and not c.table and names.count(c.name) == 1:
                src = sel.expressions[names.index(c.name)]
                if isinstance(src, exp.Alias) or (isinstance(src, exp.Column) and src.table):
                    o.set("this", exp.Literal.number(names.index(c.name) + 1))
    return tree


class Catalog:
    """The catalog copy for one set of metric tables (rebuilt when a new build has others)."""

    def __init__(self, tables: list[MetricTable], database: str = "concilium",
                 owner: str = "concilium"):  # fmt: skip
        self.database, self.owner = database, owner
        self.tables = list(tables)
        self.oids: dict[str, int] = {}  # metric table name -> pg_class oid
        self.con = duckdb.connect(":memory:")
        self.lock = threading.Lock()
        c = self.con
        # rows in insertion order where a query has no ORDER BY (Npgsql's GetSchema Columns)
        c.execute("SET threads = 1")
        c.execute(f"SET memory_limit = '{MEMORY_LIMIT}'")
        c.execute(DDL)
        for name in MACROS:
            try:
                c.execute(f"CREATE MACRO pgf_{name}{_MACRO_BODY[name]}")
            except duckdb.Error:  # DuckDB 1.1: the separator must be a constant
                if name != "array_to_string":
                    raise
                c.execute(f"CREATE MACRO pgf_{name}(a, s, n) AS array_to_string(a, ',')")
        self._fill()
        for setting in ("autoinstall_known_extensions = false", "autoload_known_extensions = false",
                        "enable_external_access = false", "lock_configuration = true"):  # fmt: skip
            try:
                c.execute(f"SET {setting}")
            except duckdb.Error:  # an older DuckDB without this option
                if "external_access" in setting or "lock" in setting:
                    raise

    def close(self) -> None:
        with self.lock:
            self.con.close()

    def _fill(self) -> None:
        c = self.con
        nss = [(NS_PG_CATALOG, "pg_catalog"), (NS_PUBLIC, "public"),
               (NS_INFO, "information_schema"), (NS_METRICS, "metrics")]  # fmt: skip
        c.executemany("INSERT INTO pgc.pg_namespace VALUES (?, ?, 10, NULL)", nss)
        c.executemany("INSERT INTO isc.schemata VALUES (?, ?, ?, NULL, NULL, 'UTF8', NULL)",
                      [(self.database, n, self.owner) for _, n in nss])  # fmt: skip
        procs, types = [], []
        pid = iter(range(5000, 6000))
        proc_oid: dict[str, int] = {}

        def proc(name: str) -> int:
            if name not in proc_oid:
                proc_oid[name] = next(pid)
                procs.append((proc_oid[name], name))
            return proc_oid[name]

        for oid, name, ln, byval, cat, arr, recv in BASE_TYPES:
            types.append((oid, name, NS_PG_CATALOG, ln, byval, "b", cat, 0, 0, arr,
                          proc(name.rstrip("_") + "in"), proc(recv), 0, 0, 0))  # fmt: skip
            types.append((arr, "_" + name, NS_PG_CATALOG, -1, False, "b", "A", 0, oid, 0,
                          proc("array_in"), proc("array_recv"), 0, 0, 0))  # fmt: skip
        for oid, name, recv, arr in PSEUDO_TYPES:
            types.append((oid, name, NS_PG_CATALOG, -1, False, "p", "P", 0, 0, arr,
                          proc(name + "_in"), proc(recv), 0, 0, 0))  # fmt: skip
            if arr:
                types.append((arr, "_" + name, NS_PG_CATALOG, -1, False, "b", "A", 0, oid, 0,
                              proc("array_in"), proc("array_recv"), 0, 0, 0))  # fmt: skip
        c.executemany("INSERT INTO pgc.pg_proc (oid, proname, pronamespace, prorettype, prokind, "
                      "proretset, pronargs) VALUES (?, ?, 11, 0, 'f', false, 1)", procs)  # fmt: skip
        # pg_class for the catalog tables clients cast to regclass, then the metric tables
        classes = [(1259, "pg_class"), (1247, "pg_type"), (1249, "pg_attribute"),
                   (1255, "pg_proc"), (2615, "pg_namespace"), (2606, "pg_constraint"),
                   (2609, "pg_description"), (1262, "pg_database"), (2610, "pg_index"),
                   (1260, "pg_authid")]  # fmt: skip
        rows_class = [(oid, name, NS_PG_CATALOG, 0, "r", 0) for oid, name in classes]
        rows_attr, rows_desc, rows_it, rows_ic = [], [], [], []
        next_oid = 16400
        for t in self.tables:
            t_oid, type_oid = next_oid, next_oid + 1
            next_oid += 2
            self.oids[t.name] = t_oid
            rows_class.append((t_oid, t.name, NS_METRICS, type_oid, "r", len(t.columns)))
            types.append((type_oid, t.name, NS_METRICS, -1, False, "c", "C", t_oid, 0, 0,
                          proc("record_in"), proc("record_recv"), 0, 0, 0))  # fmt: skip
            if t.description:
                rows_desc.append((t_oid, CLASS_PG_CLASS, 0, t.description))
            rows_it.append((self.database, "metrics", t.name, "BASE TABLE", None, None, None,
                            None, None, "NO", "NO", None))  # fmt: skip
            for i, col in enumerate(t.columns, 1):
                oid, tname, _ = PG_TYPE_OF.get(col.type, PG_TYPE_OF["text"])
                rows_attr.append((t_oid, col.name, oid, _typlen(oid), i, -1))
                if col.description:
                    rows_desc.append((t_oid, CLASS_PG_CLASS, i, col.description))
                rows_ic.append((self.database, "metrics", t.name, col.name, i, None, "YES",
                                _data_type(tname, -1), None, None,
                                *_numeric_info(oid), None, None, None, None, None, None, None,
                                None, None, None, None, None, self.database, "pg_catalog",
                                tname, None, None, None, None, str(i), "NO", "NO", None, None,
                                None, None, None, None, "NEVER", None, "NO"))  # fmt: skip
        c.executemany("INSERT INTO pgc.pg_type (oid, typname, typnamespace, typlen, typbyval, "
                      "typtype, typcategory, typrelid, typelem, typarray, typinput, typreceive, "
                      "typbasetype, typtypmod, typndims, typowner, typispreferred, typisdefined, "
                      "typdelim, typnotnull, typalign, typstorage, typcollation) VALUES (?, ?, ?, "
                      "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 10, false, true, ',', false, 'i', 'p', "
                      "0)", types)  # fmt: skip
        c.executemany("INSERT INTO pgc.pg_class (oid, relname, relnamespace, reltype, relkind, "
                      "relnatts, relowner, relam, relfilenode, reltablespace, relpages, reltuples, "
                      "relallvisible, reltoastrelid, relhasindex, relisshared, relpersistence, "
                      "relchecks, relhasrules, relhastriggers, relhassubclass, relrowsecurity, "
                      "relforcerowsecurity, relispopulated, relreplident, relispartition, "
                      "relrewrite, reloftype, relhasoids) VALUES (?, ?, ?, ?, ?, ?, 10, 0, 0, 0, "
                      "0, -1, 0, 0, false, false, 'p', 0, false, false, false, false, false, true, "
                      "'d', false, 0, 0, false)", rows_class)  # fmt: skip
        if rows_attr:
            c.executemany("INSERT INTO pgc.pg_attribute (attrelid, attname, atttypid, attlen, "
                          "attnum, atttypmod, attstattarget, attndims, attcacheoff, attbyval, "
                          "attstorage, attalign, attnotnull, atthasdef, atthasmissing, "
                          "attidentity, attgenerated, attisdropped, attislocal, attinhcount, "
                          "attcollation) VALUES (?, ?, ?, ?, ?, ?, -1, 0, -1, false, 'p', 'i', "
                          "false, false, false, '', '', false, true, 0, 0)", rows_attr)  # fmt: skip
        if rows_desc:
            c.executemany("INSERT INTO pgc.pg_description VALUES (?, ?, ?, ?)", rows_desc)
        if rows_it:
            c.executemany("INSERT INTO isc.tables VALUES (" + ",".join("?" * 12) + ")", rows_it)
            c.executemany("INSERT INTO pgc.pg_tables VALUES ('metrics', ?, ?, NULL, false, false, "
                          "false, false)", [(t.name, self.owner) for t in self.tables])  # fmt: skip
        if rows_ic:
            c.executemany("INSERT INTO isc.columns VALUES (" + ",".join("?" * 44) + ")", rows_ic)
        c.execute("INSERT INTO pgc.pg_database VALUES (?, ?, 10, 6, 'c', 'C', 'C', false, true, "
                  "-1, 0, 1663, NULL)", [DB_OID, self.database])  # fmt: skip
        c.execute("INSERT INTO pgc.pg_roles VALUES (?, ?, false, true, false, false, true, false, "
                  "-1, NULL, NULL, false, NULL)", [ROLE_OID, self.owner])  # fmt: skip
        c.execute("INSERT INTO pgc.pg_user VALUES (?, ?, false, false, false, false, NULL, NULL, "
                  "NULL)", [self.owner, ROLE_OID])  # fmt: skip
        c.execute("INSERT INTO pgc.pg_am VALUES (2, 'heap', 0, 't'), (403, 'btree', 0, 'i')")
        c.execute("INSERT INTO pgc.pg_tablespace VALUES (1663, 'pg_default', 10, NULL, NULL)")
        c.execute("INSERT INTO isc.character_sets VALUES (NULL, NULL, 'UTF8', 'UCS', 'UTF8', ?, "
                  "'pg_catalog', 'C')", [self.database])  # fmt: skip
        c.execute("INSERT INTO isc.enabled_roles VALUES (?)", [self.owner])
        settings = {"max_index_keys": "32", "max_identifier_length": "63",
                    "server_version": SERVER_VERSION, "server_version_num": "140000",
                    "server_encoding": "UTF8", "standard_conforming_strings": "on",
                    "TimeZone": "UTC", "DateStyle": "ISO, MDY",
                    "default_transaction_read_only": "on", "transaction_read_only": "on",
                    "lc_collate": "C", "lc_ctype": "C", "search_path": "metrics, public",
                    "block_size": "8192", "integer_datetimes": "on"}  # fmt: skip
        c.executemany("INSERT INTO pgc.pg_settings (name, setting, context, vartype, source) "
                      "VALUES (?, ?, 'user', 'string', 'default')", list(settings.items()))  # fmt: skip
        # the empty metric tables, so a catalog query that names one parses and binds
        for t in self.tables:
            cols = ", ".join(f'"{_ident(col.name)}" {PG_TYPE_OF.get(col.type, PG_TYPE_OF["text"])[2]}'
                             for col in t.columns)  # fmt: skip
            c.execute(f'CREATE TABLE metrics."{_ident(t.name)}" ({cols})')

    # ------------------------------------------------------------------ rewriting a query

    def rewrite(
        self, tree: exp.Expression, settings: Mapping[str, str], user: str
    ) -> exp.Expression:
        db = self

        def fix(node: exp.Expression) -> exp.Expression:
            if isinstance(node, exp.Collate):  # COLLATE pg_catalog.default: DuckDB has none
                return node.this
            if isinstance(node, exp.Column) and node.args.get("db") is not None:
                schema = node.args["db"].name.lower()  # pg_catalog.pg_class.relname (SQLAlchemy)
                node.set("db", exp.to_identifier(
                    {"pg_catalog": "pgc", "information_schema": "isc"}.get(schema, schema)))  # fmt: skip
                node.set("catalog", None)
                return node
            fmt = _format_call(node)
            if fmt is not None:  # PostgreSQL's format(): %s and %I as the text itself, %L quoted
                parts, args = re.split(r"(%[sIL])", fmt[0]), list(fmt[1])
                out: list[exp.Expression] = []
                for part in parts:
                    if part in ("%s", "%I", "%L") and args:
                        a = _cast(args.pop(0), exp.DataType.build("VARCHAR"))
                        out.append(exp.func("concat", exp.Literal.string("'"), a, exp.Literal.string("'"))
                                   if part == "%L" else a)  # fmt: skip
                    elif part:
                        out.append(exp.Literal.string(part))
                if len(out) > 1:
                    return exp.func("concat", *out)
                return out[0] if out else exp.Literal.string("")
            if isinstance(node, exp.Operator):  # OPERATOR(pg_catalog.~): psql's regex match
                op = str(node.args.get("operator")).split(".")[-1]
                a, b = node.this, node.expression
                f = {"~": exp.RegexpLike(this=a, expression=b),
                     "~*": exp.RegexpILike(this=a, expression=b),
                     "!~": exp.not_(exp.RegexpLike(this=a, expression=b)),
                     "=": exp.EQ(this=a, expression=b)}.get(op)  # fmt: skip
                if f is not None:
                    return f
            if isinstance(node, exp.Table):
                schema = (node.db or "").lower()
                name = node.name.lower()
                if not isinstance(node.this, exp.Identifier):
                    node.set("db", None)
                    return node
                if schema == "pg_catalog" or (not schema and name.startswith("pg_")):
                    node.set("db", exp.to_identifier("pgc"))
                    node.set("catalog", None)
                    if name == "pg_authid":
                        node.set("this", exp.to_identifier("pg_roles"))
                    if name == "pg_shadow":
                        node.set("this", exp.to_identifier("pg_user"))
                elif schema == "information_schema":
                    node.set("db", exp.to_identifier("isc"))
                    node.set("catalog", None)
                elif node.args.get("catalog") is not None:
                    node.set("catalog", None)
                return node
            if isinstance(node, exp.Cast):
                to = node.to
                target = to.sql("postgres").lower().removeprefix("pg_catalog.")
                inner = node.this
                if target in ("regclass", "regtype", "regproc", "regprocedure", "regnamespace",
                              "regrole"):  # fmt: skip
                    if isinstance(inner, exp.Literal) and inner.is_string:
                        return _reg_lookup(target, inner.this)
                    if target == "regclass":  # an oid, or a name known only when it runs
                        name = exp.func(
                            "trim",
                            exp.func("split_part", _cast(inner.copy(), exp.DataType.build("VARCHAR")),
                                     exp.Literal.string("."), exp.Literal.number(-1)),
                            exp.Literal.string('"'),
                        )  # fmt: skip
                        lookup = exp.select("__c.oid").from_("pgc.pg_class AS __c").where(
                            exp.EQ(this=exp.column("relname", "__c"), expression=name)
                        ).limit(1)  # fmt: skip
                        return exp.Coalesce(
                            this=exp.TryCast(
                                this=inner.copy(), to=exp.DataType(this=exp.DataType.Type.UINT)
                            ),
                            expressions=[exp.Subquery(this=lookup)],
                        )
                    return _cast(inner, exp.DataType(this=exp.DataType.Type.UINT))
                if target == "oid":
                    return _cast(inner, exp.DataType(this=exp.DataType.Type.UINT))
                if target in ('"char"', "char", "name", "information_schema.sql_identifier",
                              "sql_identifier", "character_data", "cardinal_number"):  # fmt: skip
                    return _cast(inner, exp.DataType.build("VARCHAR"))
                if target in ("text",) and isinstance(inner, exp.Cast):
                    t2 = inner.to.sql("postgres").lower().removeprefix("pg_catalog.")
                    if t2 == "regclass":
                        return exp.Subquery(this=exp.select("relname").from_("pgc.pg_class").where(
                            exp.EQ(this=exp.column("oid"), expression=inner.this.copy())))  # fmt: skip
                    if t2 == "regnamespace":
                        return exp.Subquery(this=exp.select("nspname").from_("pgc.pg_namespace").where(
                            exp.EQ(this=exp.column("oid"), expression=inner.this.copy())))  # fmt: skip
                    if t2 == "regtype":
                        return exp.Anonymous(
                            this="pgf_format_type", expressions=[inner.this, exp.Literal.number(-1)]
                        )
                return node
            if isinstance(node, exp.Anonymous):
                name = node.name.lower()
                if name in MACROS:
                    node.set("this", "pgf_" + name)
                elif name in ("json_build_object", "jsonb_build_object"):
                    node.set("this", "json_object")
                elif name == "current_setting":
                    arg = node.expressions[0] if node.expressions else None
                    key = arg.this if isinstance(arg, exp.Literal) and arg.is_string else ""
                    return exp.Literal.string(_setting(settings, key))
                elif _DENIED_FUNCTION.match(name):
                    raise PgError(f"function {name}() does not exist", "42883")
                return node
            if isinstance(node, exp.Dot) and isinstance(node.this, exp.Identifier) and \
                    node.this.name.lower() == "pg_catalog" and \
                    isinstance(node.expression, (exp.Anonymous, exp.Func)):  # fmt: skip
                return fix(node.expression)
            if isinstance(node, _CURRENT_SCHEMA) or (
                isinstance(node, exp.Anonymous) and node.name.lower() == "current_schema"
            ):
                return exp.Literal.string("metrics")
            if isinstance(node, exp.CurrentUser) or type(node).__name__ in (
                "SessionUser",
                "CurrentRole",
            ):
                return exp.Literal.string(user)
            if type(node).__name__ in ("CurrentDatabase", "CurrentCatalog"):
                return exp.Literal.string(db.database)
            if type(node).__name__ in ("Version", "CurrentVersion"):
                return exp.Literal.string(VERSION)
            if isinstance(node, exp.Func) and node.sql_name().lower() in MACROS:
                args = [a for a in node.args.values() if isinstance(a, exp.Expression)]
                return exp.Anonymous(this="pgf_" + node.sql_name().lower(), expressions=args)
            return node

        def strip(n: exp.Expression) -> exp.Expression:
            if isinstance(n, exp.Collate):
                return n.this
            if isinstance(n, exp.Dot) and isinstance(n.this, exp.Identifier) and \
                    n.this.name.lower() in ("pg_catalog", "information_schema") and \
                    isinstance(n.expression, exp.Func):  # fmt: skip
                return n.expression
            return n

        for _ in range(3):  # a replaced node's children are not visited again: repeat
            tree = tree.transform(strip)
        for _ in range(4):  # again: the children of a node fix() returned are not visited
            tree = tree.transform(fix)
        return tree

    def _check_tables(self, tree: exp.Expression) -> None:
        """Only the catalog copy, the empty metric tables and a few table functions."""
        ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
        for t in tree.find_all(exp.Table):
            if not isinstance(t.this, exp.Identifier):
                fn = t.this
                name = (fn.name if isinstance(fn, exp.Anonymous) else
                        fn.sql_name() if isinstance(fn, exp.Func) else "").lower()  # fmt: skip
                if name.removeprefix("exploding_") not in _FUNCTION_TABLES:
                    raise PgError(f"function {name or t.sql()}() does not exist", "42883")
                continue
            schema = (t.db or "").lower()
            if schema in ("pgc", "isc", "metrics"):
                continue
            if not schema and (t.name.lower() in ctes or t.name.lower() in _FUNCTION_TABLES):
                continue
            where = f"{t.db}." if t.db else ""
            raise PgError(f'relation "{where}{t.name}" does not exist', UNDEFINED_TABLE)
        for f in tree.find_all(exp.Anonymous):
            if _DENIED_FUNCTION.match(f.name or ""):
                raise PgError(f"function {f.name}() does not exist", "42883")

    # ------------------------------------------------------------------ running a query

    def run(self, tree: exp.Expression, settings: Mapping[str, str], user: str,
            cancelled: Callable[[], bool] | None = None) -> Result:  # fmt: skip
        tree = tree.copy()
        for sel in list(tree.find_all(exp.Select)):  # the names PostgreSQL gives unnamed columns
            for e in list(sel.expressions):
                if not isinstance(e, (exp.Alias, exp.Column, exp.Star)):
                    if isinstance(e, exp.Anonymous):
                        name = e.name.lower()
                    elif isinstance(e, exp.Func):
                        name = e.sql_name().lower()
                    elif isinstance(e, exp.Cast) and isinstance(e.this, exp.Column):
                        name = e.this.name
                    elif isinstance(e, exp.Boolean):
                        name = "bool"
                    else:
                        name = "?column?"
                    name = {"currentversion": "version", "current_version": "version",
                            "currentschema": "current_schema", "currentuser": "current_user",
                            "currentdatabase": "current_database",
                            "currentcatalog": "current_catalog"}.get(name, name)  # fmt: skip
                    e.replace(exp.alias_(e.copy(), name, quoted=True))
        try:
            tree = self.rewrite(tree, settings, user)
            tree = _order_by_output_names(_pad_macro_calls(tree))
            self._check_tables(tree)
            sql = tree.sql("duckdb")
        except PgError:
            raise
        except Exception as e:  # SQLGlot cannot rewrite or write it
            raise PgError(f"catalog query not supported by the gateway: {type(e).__name__}",
                          FEATURE_NOT_SUPPORTED) from None  # fmt: skip
        with self.lock:
            timer = threading.Timer(TIME_LIMIT, self.con.interrupt)
            timer.start()
            try:
                rel = self.con.sql(sql)
                if rel is None:
                    return Result(None, tag="SELECT 0")
                fields = [duck_field(n, t) for n, t in zip(rel.columns, rel.types, strict=True)]
                rows = rel.limit(MAX_ROWS + 1).fetchall()
            except duckdb.InterruptException:
                raise PgError(
                    "canceling statement due to statement timeout", QUERY_CANCELED
                ) from None
            except duckdb.Error as e:
                raise PgError(
                    f"catalog query not supported by the gateway: {str(e).splitlines()[0]}",
                    FEATURE_NOT_SUPPORTED,
                ) from None
            finally:
                timer.cancel()
        if len(rows) > MAX_ROWS:
            raise PgError(f"a catalog answer is limited to {MAX_ROWS} rows", FEATURE_NOT_SUPPORTED)
        return Result(fields, [tuple(r) for r in rows])


def _cast(e: exp.Expression, to: exp.DataType) -> exp.Cast:
    return exp.Cast(this=e, to=to)


def _format_call(node: exp.Expression) -> tuple[str, list[exp.Expression]] | None:
    """format('<literal>', args...) as (the format, the arguments), in SQLGlot's forms."""
    if isinstance(node, _FORMAT) and isinstance(node.this, exp.Literal):
        return node.this.this, list(node.expressions)
    if isinstance(node, exp.Anonymous) and node.name.lower() == "format" and node.expressions:
        first = node.expressions[0]
        if isinstance(first, exp.Literal) and first.is_string:
            return first.this, list(node.expressions[1:])
    return None


def _setting(settings: Mapping[str, str], key: str) -> str:
    low = key.lower()
    return next((v for k, v in settings.items() if k.lower() == low), "")


def _ident(name: str) -> str:
    if '"' in name or "\x00" in name:
        raise ValueError(f"a metric or column name with a quote: {name!r}")
    return name


def _numeric_info(oid: int) -> tuple[Any, Any, Any]:
    """information_schema.columns' numeric_precision, numeric_precision_radix, numeric_scale."""
    return {OID_INT8: (64, 2, 0), OID_INT4: (32, 2, 0), OID_FLOAT8: (53, 2, None),
            OID_NUMERIC: (None, 10, None)}.get(oid, (None, None, None))  # fmt: skip


def _reg_lookup(target: str, value: str) -> exp.Expression:
    """'name'::regclass and the like, as a lookup in the catalog copy (the name is a literal
    node, never pasted into SQL text)."""
    name = value.split(".")[-1].strip('"')
    if target == "regtype":
        name = _type_alias(name)
    if target == "regprocedure":
        name = name.split("(")[0]
    table, col = {
        "regclass": ("pgc.pg_class", "relname"), "regtype": ("pgc.pg_type", "typname"),
        "regproc": ("pgc.pg_proc", "proname"), "regprocedure": ("pgc.pg_proc", "proname"),
        "regnamespace": ("pgc.pg_namespace", "nspname"), "regrole": ("pgc.pg_roles", "rolname"),
    }[target]  # fmt: skip
    q = (
        exp.select("oid")
        .from_(table)
        .where(exp.EQ(this=exp.column(col), expression=exp.Literal.string(name)))
        .limit(1)
    )
    return exp.Subquery(this=q)


def _type_alias(name: str) -> str:
    return {"integer": "int4", "bigint": "int8", "smallint": "int2", "boolean": "bool",
            "double precision": "float8", "real": "float4", "character varying": "varchar"}.get(name, name)  # fmt: skip


def _typlen(oid: int) -> int:
    return {16: 1, 20: 8, 21: 2, 23: 4, 26: 4, 700: 4, 701: 8, 1082: 4, 1114: 8, 1184: 8}.get(
        oid, -1
    )


def _data_type(tname: str, typmod: int) -> str:
    return {"int4": "integer", "int8": "bigint", "int2": "smallint", "float8": "double precision",
            "float4": "real", "bool": "boolean", "varchar": "character varying",
            "timestamp": "timestamp without time zone", "timestamptz": "timestamp with time zone",
            "bpchar": "character"}.get(tname, tname)  # fmt: skip
