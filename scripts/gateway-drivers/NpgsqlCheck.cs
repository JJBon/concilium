// The gateway's manual Npgsql check (scripts/gateway-drivers/run.sh); made-up metrics.
using System;
using System.Data;
using System.Data.Common;
using Npgsql;

class P {
    static void Dump(DbDataReader r, int max) {
        var cols = "   cols:";
        for (int i = 0; i < r.FieldCount; i++) cols += $" {r.GetName(i)}/{r.GetDataTypeName(i)}/{r.GetFieldType(i).Name}";
        Console.WriteLine(cols);
        int n = 0;
        while (r.Read()) {
            if (n++ < max) {
                var s = "   ";
                for (int i = 0; i < r.FieldCount; i++) s += (r.IsDBNull(i) ? "null" : r.GetValue(i).ToString()) + " | ";
                Console.WriteLine(s);
            }
        }
        Console.WriteLine($"   rows: {n}");
    }
    static void Q(NpgsqlConnection c, string sql, object p = null) {
        Console.WriteLine("Q " + sql);
        try {
            using var cmd = new NpgsqlCommand(sql, c);
            if (p != null) cmd.Parameters.AddWithValue("p", p);
            using var r = cmd.ExecuteReader();
            Dump(r, 5);
        } catch (Exception e) { Console.WriteLine("   ERROR " + e.GetType().Name + ": " + e.Message); }
    }
    static void Table(DataTable t, int max, params string[] cols) {
        Console.WriteLine($"   rows: {t.Rows.Count}");
        int n = 0;
        foreach (DataRow row in t.Rows) {
            if (n++ >= max) break;
            var s = "   ";
            foreach (var c in cols) s += (t.Columns.Contains(c) ? row[c]?.ToString() : "?") + " | ";
            Console.WriteLine(s);
        }
    }
    static void Main(string[] a) {
        var extra = a.Length > 0 ? a[0] : "";
        var cs = "Host=127.0.0.1;Port=" + Environment.GetEnvironmentVariable("CHECK_PORT") + ";Database=concilium;Username=check;SSL Mode=Require;Trust Server Certificate=true;Application Name=npgsql-check" + extra;
        cs += ";Password=" + Environment.GetEnvironmentVariable("CHECK_PASSWORD");
        Console.WriteLine("Npgsql " + typeof(NpgsqlConnection).Assembly.GetName().Version);
        using var c = new NpgsqlConnection(cs);
        try { c.Open(); } catch (Exception e) { Console.WriteLine("CONNECT ERROR " + e); return; }
        Console.WriteLine("connected: server version " + c.ServerVersion);
        foreach (var coll in new[] { "MetaDataCollections", "Databases", "Tables", "Columns", "Views", "DataTypes" }) {
            Console.WriteLine("GetSchema " + coll);
            try {
                DataTable t = coll == "Tables" ? c.GetSchema("Tables", new[] { null, "metrics" })
                           : coll == "Columns" ? c.GetSchema("Columns", new[] { null, "metrics", "late_fees" })
                           : c.GetSchema(coll);
                if (coll == "Columns") Table(t, 20, "table_name", "column_name", "data_type", "ordinal_position");
                else if (coll == "MetaDataCollections") Table(t, 30, "CollectionName");
                else if (coll == "Databases") Table(t, 5, "database_name");
                else if (coll == "DataTypes") Table(t, 3, "TypeName", "DataType");
                else Table(t, 10, "table_schema", "table_name", "table_type");
            } catch (Exception e) { Console.WriteLine("   ERROR " + e.GetType().Name + ": " + e.Message); }
        }
        Q(c, "SELECT member, SUM(late_fees) FROM metrics.late_fees GROUP BY member ORDER BY member");
        Q(c, "SELECT date_trunc('month', metric_time) AS month, SUM(late_fees) AS late_fees FROM metrics.late_fees GROUP BY 1 ORDER BY 1");
        Q(c, "SELECT member__name, SUM(late_fees) AS fees FROM metrics.late_fees WHERE metric_time >= @p GROUP BY member__name ORDER BY fees DESC LIMIT 3", new DateTime(2026, 6, 1));
        Q(c, "SELECT AVG(average_loan_days) FROM metrics.average_loan_days");
        Q(c, "SELECT SUM(average_loan_days) FROM metrics.average_loan_days");
        Q(c, "SELECT member, SUM(fines) FROM metrics.fines GROUP BY member");
    }
}
