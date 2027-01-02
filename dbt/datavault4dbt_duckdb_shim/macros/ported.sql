{#-
  DuckDB versions of the datavault4dbt macros whose PostgreSQL versions do not run on DuckDB.
  Everything else is delegated unchanged in delegates.sql.
-#}

{#- Reads a datavault4dbt global variable that may be a plain value or a per-adapter mapping. -#}
{%- macro _shim_global(name, default) -%}
    {%- set v = var('datavault4dbt.' ~ name, none) -%}
    {%- if v is mapping -%}
        {%- do return(v.get('duckdb', default)) -%}
    {%- elif datavault4dbt.is_something(v) -%}
        {%- do return(v) -%}
    {%- endif -%}
    {%- do return(default) -%}
{%- endmacro -%}

{#- PostgreSQL uses TO_TIMESTAMP(text, 'YYYY-MM-DD HH24:MI:SS'); DuckDB has STRPTIME with strftime codes. -#}
{%- macro duckdb__timestamp_format() -%}
    {%- do return(datavault4dbt_duckdb_shim._shim_global('timestamp_format', '%Y-%m-%d %H:%M:%S')) -%}
{%- endmacro -%}

{%- macro duckdb__date_format() -%}
    {%- do return(datavault4dbt_duckdb_shim._shim_global('date_format', '%Y-%m-%d')) -%}
{%- endmacro -%}

{%- macro duckdb__string_to_timestamp(format, timestamp) -%}
    CAST(STRPTIME('{{ timestamp }}', '{{ format }}') AS {{ datavault4dbt.timestamp_default_dtype() }})
{%- endmacro -%}

{#- PostgreSQL's ghost record for DATE uses TO_DATE, which DuckDB lacks; every other type is unchanged. -#}
{%- macro duckdb__ghost_record_per_datatype(column_name, datatype, ghost_record_type, col_size, alias) -%}
    {%- if (datatype | string | upper | trim) == 'DATE' and ghost_record_type in ['unknown', 'error'] -%}
        {%- set d = datavault4dbt.beginning_of_all_times_date() if ghost_record_type == 'unknown' else datavault4dbt.end_of_all_times_date() -%}
        {%- do return("CAST(STRPTIME('" ~ d ~ "', '" ~ datavault4dbt.date_format() ~ "') AS DATE) AS " ~ alias) -%}
    {%- endif -%}
    {%- do return(datavault4dbt.postgres__ghost_record_per_datatype(column_name=column_name, datatype=datatype, ghost_record_type=ghost_record_type, col_size=col_size, alias=alias)) -%}
{%- endmacro -%}

{#- control_snap_v0: one PostgreSQL-only habit in its first CTE.
    `generate_series(...) AS sdts(day)` names the column "day" and makes `sdts` the whole row;
    in DuckDB that row is a STRUCT and `CAST(sdts AS timestamp)` fails. The PostgreSQL SQL is
    reused with that fragment replaced. (datavault4dbt 2.0.0 also wrote `sdts::timestamp`,
    which DuckDB names "CAST(sdts AS TIMESTAMP)"; 2.4.0 writes `CAST(sdts AS ...) AS sdts`, so
    that second fragment is replaced only where it is found.) -#}
{%- macro duckdb__control_snap_v0(start_date, daily_snapshot_time, sdts_alias, end_date=none) -%}
    {%- set ns = namespace(sql=datavault4dbt.postgres__control_snap_v0(start_date=start_date, daily_snapshot_time=daily_snapshot_time, sdts_alias=sdts_alias, end_date=end_date)) -%}
    {%- set required = "Interval '1 day') AS sdts(day)" -%}
    {%- if required not in ns.sql -%}
        {%- do exceptions.raise_compiler_error("datavault4dbt_duckdb_shim: control_snap_v0 changed upstream; port it again") -%}
    {%- endif -%}
    {%- set ns.sql = ns.sql | replace(required, "Interval '1 day') AS g(sdts)") -%}
    {%- set ns.sql = ns.sql | replace("sdts::timestamp\n", "CAST(sdts AS TIMESTAMP) AS sdts\n") -%}
    {#- DATE(x) is PostgreSQL's; DuckDB 1.1 (the floor) has no function date: a cast -#}
    {%- set ns.sql = ns.sql | replace("DATE(sdts)", "CAST(sdts AS DATE)") -%}
    {%- do return(ns.sql) -%}
{%- endmacro -%}

{#-
  With disable_hwm, PostgreSQL's sat_v0 compares only the earliest incoming row of a hash key
  with the latest row in the satellite, so on the next load every older version already there
  is inserted again. The same SQL, without the rows whose hash key and load date the satellite
  has. (Concilium's generated projects no longer set disable_hwm: their load date is the load
  time, issue #34; a project that sets it still gets this.)
-#}
{%- macro duckdb__sat_v0(parent_hashkey, src_hashdiff, src_payload, src_ldts, src_rsrc, source_model, disable_hwm, source_is_single_batch, additional_columns) -%}
    {%- set sql = datavault4dbt.postgres__sat_v0(parent_hashkey=parent_hashkey, src_hashdiff=src_hashdiff, src_payload=src_payload, src_ldts=src_ldts, src_rsrc=src_rsrc, source_model=source_model, disable_hwm=disable_hwm, source_is_single_batch=source_is_single_batch, additional_columns=additional_columns) -%}
    {%- if not (is_incremental() and disable_hwm) -%}
        {%- do return(sql) -%}
    {%- endif -%}
    {%- if parent_hashkey is not string -%}
        {%- do exceptions.raise_compiler_error("datavault4dbt_duckdb_shim: sat_v0 with disable_hwm takes one parent hash key") -%}
    {%- endif -%}
    {%- do return("SELECT * FROM (\n" ~ sql ~ "\n) AS shim_new\nWHERE NOT EXISTS (SELECT 1 FROM " ~ this ~ " AS shim_old WHERE shim_old." ~ parent_hashkey ~ " = shim_new." ~ parent_hashkey ~ " AND shim_old." ~ src_ldts ~ " = shim_new." ~ src_ldts ~ ")") -%}
{%- endmacro -%}
