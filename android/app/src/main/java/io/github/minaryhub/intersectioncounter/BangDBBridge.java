package io.github.minaryhub.intersectioncounter;

import android.content.Intent;
import android.content.pm.PackageInfo;
import android.net.Uri;
import android.webkit.JavascriptInterface;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import org.json.JSONObject;

/**
 * WebView <-> 네이티브 BangDB 시계열 엔진(JavaBridge 백그라운드 스레드 실행) 인터페이스.
 */
public final class BangDBBridge {
    private final MainActivity activity;

    public BangDBBridge(MainActivity activity) {
        this.activity = activity;
    }

    @JavascriptInterface
    public String getEngineInfo() {
        try {
            TrafficStore store = TrafficStore.getInstance(activity);
            PackageInfo pInfo = activity.getPackageManager().getPackageInfo(activity.getPackageName(), 0);
            JSONObject obj = new JSONObject();
            obj.put("ok", true);
            obj.put("appVersion", pInfo.versionName);
            obj.put("bangdbVersion", store.getBangVersion());
            obj.put("dbSizeMb", store.getDbSizeMb());
            obj.put("platform", "Android");
            return obj.toString();
        } catch (Exception e) {
            return "{\"ok\":false,\"error\":\"" + safeJson(e.getMessage()) + "\"}";
        }
    }

    @JavascriptInterface
    public String loadSetting(String key) {
        try {
            return TrafficStore.getInstance(activity).loadSetting(key);
        } catch (Exception e) {
            return "";
        }
    }

    @JavascriptInterface
    public boolean saveSetting(String key, String jsonValue) {
        try {
            TrafficStore.getInstance(activity).saveSetting(key, jsonValue);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    @JavascriptInterface
    public boolean recordPassage(String jsonEvent) {
        try {
            TrafficStore.getInstance(activity).recordPassage(new JSONObject(jsonEvent));
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    @JavascriptInterface
    public String getSessionSummary(String sessionName) {
        try {
            return TrafficStore.getInstance(activity).querySummaryJson(sessionName);
        } catch (Exception e) {
            return "{\"error\":\"" + safeJson(e.getMessage()) + "\"}";
        }
    }

    @JavascriptInterface
    public long resetSession(String sessionName) {
        try {
            return TrafficStore.getInstance(activity).resetSession(sessionName);
        } catch (Exception e) {
            return 0L;
        }
    }

    @JavascriptInterface
    public boolean shareSessionCsv(String sessionName) {
        try {
            File csvFile = TrafficStore.getInstance(activity).writeCsvExport(activity, sessionName);
            byte[] csvBytes = Files.readAllBytes(csvFile.toPath());
            activity.promptSaveOrShareCsv(csvFile.getName(), csvBytes);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    @JavascriptInterface
    public void openExternalUrl(String url) {
        if (url == null || (!url.startsWith("https://") && !url.startsWith("http://"))) {
            return;
        }
        activity.runOnUiThread(() -> {
            Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
            activity.startActivity(intent);
        });
    }

    private static String safeJson(String s) {
        if (s == null) return "unknown";
        return s.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", " ");
    }
}
