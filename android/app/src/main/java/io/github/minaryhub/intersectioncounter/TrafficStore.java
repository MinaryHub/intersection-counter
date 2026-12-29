package io.github.minaryhub.intersectioncounter;

import android.content.Context;
import com.knoxxr.bangdb.Args;
import com.knoxxr.bangdb.Bangdb;
import com.knoxxr.bangdb.Database;
import com.knoxxr.bangdb.Options;
import com.knoxxr.bangdb.Rows;
import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import org.json.JSONObject;

/**
 * BangDB (com.knoxxr.bangdb, bangdb-0.8.104.aar) 네이티브 싱글턴 스토리지.
 * PC 버전과 동일한 USING timeseries 시계열 압축 테이블 및 time_bucket 집계를 수행한다.
 */
public final class TrafficStore {
    private static TrafficStore instance;
    private final Database db;
    private final File dbFile;

    private TrafficStore(Context appContext) throws Exception {
        File dir = appContext.getNoBackupFilesDir();
        if (!dir.exists()) {
            //noinspection ResultOfMethodCallIgnored
            dir.mkdirs();
        }
        this.dbFile = new File(dir, "traffic_counts.bangdb");

        Options opts = Bangdb.newOptions();
        opts.setTempDir(appContext.getCacheDir().getAbsolutePath());
        opts.setCacheSize(8L << 20); // 모바일 최적화 8 MiB 페이지 캐시
        opts.setBusyTimeoutMillis(5000L);

        this.db = Bangdb.openWithOptions(this.dbFile.getAbsolutePath(), opts);
        initSchema();
    }

    public static synchronized TrafficStore getInstance(Context context) throws Exception {
        if (instance == null) {
            instance = new TrafficStore(context.getApplicationContext());
        }
        return instance;
    }

    private void initSchema() throws Exception {
        db.exec(
            "CREATE TABLE IF NOT EXISTS system_settings ("
                + "key TEXT PRIMARY KEY, "
                + "value_json TEXT NOT NULL, "
                + "updated_at REAL NOT NULL"
                + ");"
                + "CREATE TABLE IF NOT EXISTS passages ("
                + "ts_ms INTEGER NOT NULL, "
                + "iso_time TEXT NOT NULL, "
                + "session_name TEXT NOT NULL, "
                + "track_id INTEGER NOT NULL, "
                + "vehicle_type TEXT NOT NULL, "
                + "entry_gate_id TEXT NOT NULL, "
                + "entry_gate_name TEXT NOT NULL, "
                + "exit_gate_id TEXT NOT NULL, "
                + "exit_gate_name TEXT NOT NULL, "
                + "movement_type TEXT NOT NULL, "
                + "confidence REAL NOT NULL, "
                + "dwell_time_sec REAL NOT NULL"
                + ") USING timeseries WITH (time_column = ts_ms, time_unit = 'ms');",
            null
        );
    }

    public String getBangVersion() {
        return Bangdb.version();
    }

    public double getDbSizeMb() {
        long bytes = dbFile.exists() ? dbFile.length() : 0L;
        File wal = new File(dbFile.getAbsolutePath() + "-wal");
        if (wal.exists()) {
            bytes += wal.length();
        }
        return Math.round((bytes / (1024.0 * 1024.0)) * 100.0) / 100.0;
    }

    public synchronized String loadSetting(String key) throws Exception {
        Args args = Bangdb.newArgs().addString(key);
        Rows rows = db.query("SELECT value_json FROM system_settings WHERE key = ?", args);
        try {
            if (rows.next()) {
                return rows.getString(0);
            }
            return "";
        } finally {
            rows.close();
        }
    }

    public synchronized void saveSetting(String key, String jsonValue) throws Exception {
        double now = System.currentTimeMillis() / 1000.0;
        Args args = Bangdb.newArgs().addString(key).addString(jsonValue).addDouble(now);
        db.exec(
            "INSERT INTO system_settings(key, value_json, updated_at) VALUES (?, ?, ?) "
                + "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
            args
        );
    }

    public synchronized void recordPassage(JSONObject ev) throws Exception {
        long tsMs = ev.optLong("ts_ms", System.currentTimeMillis());
        Args args = Bangdb.newArgs()
            .addLong(tsMs)
            .addString(ev.optString("iso_time", ""))
            .addString(ev.optString("session_name", "모바일 조사 #1"))
            .addLong(ev.optLong("track_id", 0L))
            .addString(ev.optString("vehicle_type", "car"))
            .addString(ev.optString("entry_gate_id", "N"))
            .addString(ev.optString("entry_gate_name", "북측"))
            .addString(ev.optString("exit_gate_id", "S"))
            .addString(ev.optString("exit_gate_name", "남측"))
            .addString(ev.optString("movement_type", "straight"))
            .addDouble(ev.optDouble("confidence", 0.85))
            .addDouble(ev.optDouble("dwell_time_sec", 2.0));

        db.exec(
            "INSERT INTO passages(ts_ms, iso_time, session_name, track_id, vehicle_type, "
                + "entry_gate_id, entry_gate_name, exit_gate_id, exit_gate_name, "
                + "movement_type, confidence, dwell_time_sec) "
                + "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            args
        );
    }

    public synchronized String querySummaryJson(String sessionName) throws Exception {
        String routesJson = db.queryJSON(
            "SELECT entry_gate_id, MIN(entry_gate_name) AS entry_name, "
                + "exit_gate_id, MIN(exit_gate_name) AS exit_name, "
                + "movement_type, vehicle_type, COUNT(*) AS cnt "
                + "FROM passages WHERE session_name = ? "
                + "GROUP BY entry_gate_id, exit_gate_id, movement_type, vehicle_type",
            Bangdb.newArgs().addString(sessionName)
        );

        long cutoffMs = System.currentTimeMillis() - 86_400_000L;
        String bucketsJson = db.queryJSON(
            "SELECT time_bucket('15 minutes', ts_ms, 'ms') AS b_ms, vehicle_type, COUNT(*) AS cnt "
                + "FROM passages WHERE ts_ms >= ? AND session_name = ? "
                + "GROUP BY b_ms, vehicle_type ORDER BY b_ms ASC",
            Bangdb.newArgs().addLong(cutoffMs).addString(sessionName)
        );

        String recentJson = db.queryJSON(
            "SELECT iso_time, entry_gate_name, exit_gate_name, movement_type, vehicle_type, confidence "
                + "FROM passages WHERE session_name = ? ORDER BY ts_ms DESC LIMIT 30",
            Bangdb.newArgs().addString(sessionName)
        );

        JSONObject out = new JSONObject();
        out.put("routes", new JSONObject(routesJson));
        out.put("buckets", new JSONObject(bucketsJson));
        out.put("recent", new JSONObject(recentJson));
        out.put("dbSizeMb", getDbSizeMb());
        return out.toString();
    }

    public synchronized long resetSession(String sessionName) throws Exception {
        return db.exec(
            "DELETE FROM passages WHERE session_name = ?",
            Bangdb.newArgs().addString(sessionName)
        ).getRowsAffected();
    }

    public synchronized File writeCsvExport(Context context, String sessionName) throws Exception {
        File exportDir = new File(context.getCacheDir(), "exports");
        if (!exportDir.exists()) {
            //noinspection ResultOfMethodCallIgnored
            exportDir.mkdirs();
        }
        String safeName = sessionName.replaceAll("[^0-9A-Za-z가-힣._-]", "_");
        File outFile = new File(exportDir, safeName + "_교통량조사.csv");

        Rows rows = db.query(
            "SELECT iso_time, track_id, entry_gate_name, exit_gate_name, movement_type, vehicle_type, confidence, dwell_time_sec "
                + "FROM passages WHERE session_name = ? ORDER BY ts_ms ASC",
            Bangdb.newArgs().addString(sessionName)
        );

        StringBuilder sb = new StringBuilder();
        sb.append("연번,통과시각,트랙ID,진입방향,진출방향,회전유형,차종,신뢰도,체류시간(초)\n");
        long idx = 1L;
        try {
            while (rows.next()) {
                sb.append(idx++).append(',')
                    .append(csvCell(rows.getString(0))).append(',')
                    .append(rows.getLong(1)).append(',')
                    .append(csvCell(rows.getString(2))).append(',')
                    .append(csvCell(rows.getString(3))).append(',')
                    .append(csvCell(koMovement(rows.getString(4)))).append(',')
                    .append(csvCell(koVehicle(rows.getString(5)))).append(',')
                    .append(String.format(java.util.Locale.US, "%.3f", rows.getDouble(6))).append(',')
                    .append(String.format(java.util.Locale.US, "%.2f", rows.getDouble(7))).append('\n');
            }
        } finally {
            rows.close();
        }

        try (FileOutputStream fos = new FileOutputStream(outFile)) {
            // 한국어 Excel 호환 UTF-8 BOM 기록
            fos.write(new byte[] {(byte) 0xEF, (byte) 0xBB, (byte) 0xBF});
            fos.write(sb.toString().getBytes(StandardCharsets.UTF_8));
        }
        return outFile;
    }

    private static String csvCell(String s) {
        if (s == null) return "";
        if (s.contains(",") || s.contains("\"") || s.contains("\n")) {
            return "\"" + s.replace("\"", "\"\"") + "\"";
        }
        return s;
    }

    private static String koVehicle(String k) {
        if ("bus".equals(k)) return "버스";
        if ("truck".equals(k)) return "화물트럭";
        if ("motorcycle".equals(k)) return "이륜차";
        return "승용차/SUV";
    }

    private static String koMovement(String m) {
        if ("left".equals(m)) return "좌회전";
        if ("right".equals(m)) return "우회전";
        if ("uturn".equals(m)) return "유턴";
        return "직진";
    }
}
