// The gateway's manual pgjdbc check (scripts/gateway-drivers/run.sh); made-up metrics.
import java.sql.*;
import java.util.Properties;

public class JdbcCheck {
    static void dump(ResultSet rs, int max) throws SQLException {
        ResultSetMetaData md = rs.getMetaData();
        StringBuilder h = new StringBuilder("   cols:");
        for (int i = 1; i <= md.getColumnCount(); i++) h.append(" ").append(md.getColumnLabel(i)).append("/").append(md.getColumnTypeName(i));
        System.out.println(h);
        int n = 0;
        while (rs.next()) {
            if (n++ < max) {
                StringBuilder sb = new StringBuilder("   ");
                for (int i = 1; i <= md.getColumnCount(); i++) sb.append(rs.getString(i)).append(" | ");
                System.out.println(sb);
            }
        }
        System.out.println("   rows: " + n);
    }
    static void q(Connection c, String sql) {
        System.out.println("Q " + sql);
        try (Statement s = c.createStatement(); ResultSet rs = s.executeQuery(sql)) { dump(rs, 5); }
        catch (SQLException e) { System.out.println("   ERROR " + e.getSQLState() + " " + e.getMessage()); }
    }
    public static void main(String[] a) throws Exception {
        String url = "jdbc:postgresql://127.0.0.1:" + System.getenv("CHECK_PORT") + "/concilium?sslmode=require&ApplicationName=pgjdbc-check";
        Properties p = new Properties(); p.setProperty("user", "check"); p.setProperty("password", System.getenv("CHECK_PASSWORD"));
        try (Connection c = DriverManager.getConnection(url, p)) {
            DatabaseMetaData md = c.getMetaData();
            System.out.println("connected: " + md.getDatabaseProductName() + " " + md.getDatabaseProductVersion() + " driver " + md.getDriverVersion());
            System.out.println("schema: " + c.getSchema() + " catalog: " + c.getCatalog());
            System.out.println("getSchemas"); try { dump(md.getSchemas(), 10); } catch (SQLException e) { System.out.println("   ERROR " + e.getMessage()); }
            System.out.println("getTables"); try { dump(md.getTables(null, "metrics", "%", new String[]{"TABLE", "VIEW"}), 10); } catch (SQLException e) { System.out.println("   ERROR " + e.getMessage()); }
            System.out.println("getColumns"); try { dump(md.getColumns(null, "metrics", "late_fees", "%"), 20); } catch (SQLException e) { System.out.println("   ERROR " + e.getMessage()); }
            System.out.println("getPrimaryKeys"); try { dump(md.getPrimaryKeys(null, "metrics", "late_fees"), 5); } catch (SQLException e) { System.out.println("   ERROR " + e.getMessage()); }
            System.out.println("getImportedKeys"); try { dump(md.getImportedKeys(null, "metrics", "late_fees"), 5); } catch (SQLException e) { System.out.println("   ERROR " + e.getMessage()); }
            System.out.println("getIndexInfo"); try { dump(md.getIndexInfo(null, "metrics", "late_fees", false, true), 5); } catch (SQLException e) { System.out.println("   ERROR " + e.getMessage()); }
            q(c, "SELECT member, SUM(late_fees) FROM metrics.late_fees GROUP BY member ORDER BY member");
            q(c, "SELECT date_trunc('month', metric_time) AS month, SUM(late_fees) AS late_fees FROM metrics.late_fees GROUP BY 1 ORDER BY 1");
            System.out.println("prepared with a parameter (extended protocol, binary date)");
            try (PreparedStatement ps = c.prepareStatement("SELECT member__name, SUM(late_fees) AS fees FROM metrics.late_fees WHERE metric_time >= ? GROUP BY member__name ORDER BY fees DESC LIMIT 3")) {
                ps.setDate(1, java.sql.Date.valueOf("2026-06-01"));
                for (int i = 0; i < 6; i++) { try (ResultSet rs = ps.executeQuery()) { if (i == 0 || i == 5) dump(rs, 3); } }  // pgjdbc switches to a named server-side statement after 5 runs
            } catch (SQLException e) { System.out.println("   ERROR " + e.getSQLState() + " " + e.getMessage()); }
            q(c, "SELECT SUM(average_loan_days) FROM metrics.average_loan_days");
            q(c, "SELECT member, SUM(fines) FROM metrics.fines GROUP BY member");
            q(c, "SELECT member__phone, SUM(late_fees) FROM metrics.late_fees GROUP BY 1");
        }
    }
}
