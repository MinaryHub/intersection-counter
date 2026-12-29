package io.github.minaryhub.intersectioncounter;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.view.Window;
import android.webkit.PermissionRequest;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;

/**
 * 교차로 다방향 차량 카운터 Android 메인 액티비티 (순수 Android SDK + BangDB AAR, 외부 의존성 0).
 * - 로컬 가상 HTTPS 도메인(https://appassets.local) 인터셉터로 오프라인 보안 컨텍스트 제공
 * - 후면 카메라 런타임 권한 중계 및 Storage Access Framework(SAF) CSV 파일 저장 지원
 */
public final class MainActivity extends Activity {
    private static final int REQ_CAMERA_PERMISSION = 1001;
    private static final int REQ_CREATE_CSV_DOC = 1002;
    private static final String VIRTUAL_HOST = "appassets.local";

    private WebView webView;
    private PermissionRequest pendingWebCameraRequest;
    private byte[] pendingCsvBytes;

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        Window window = getWindow();
        if (window != null) {
            window.setStatusBarColor(Color.parseColor("#121922"));
            window.setNavigationBarColor(Color.parseColor("#0b1016"));
        }

        webView = new WebView(this);
        webView.setBackgroundColor(Color.parseColor("#0b1016"));
        setContentView(webView);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        // 로컬 LAN 상의 현장 미니PC(http://192.168.x.x:8000) 원격 실시간 MJPEG 스트림 관제 지원
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);

        webView.addJavascriptInterface(new BangDBBridge(this), "AndroidBangDB");

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if (uri != null && VIRTUAL_HOST.equals(uri.getHost())) {
                    String path = uri.getPath();
                    if (path == null || "/".equals(path)) {
                        path = "/index.html";
                    }
                    String assetPath = path.startsWith("/") ? path.substring(1) : path;
                    try {
                        InputStream is = getAssets().open(assetPath);
                        return new WebResourceResponse(guessMime(assetPath), "UTF-8", is);
                    } catch (IOException ignored) {
                        return new WebResourceResponse("text/plain", "UTF-8", 404, "Not Found", null, null);
                    }
                }
                return super.shouldInterceptRequest(view, request);
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                for (String res : request.getResources()) {
                    if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(res)) {
                        handleWebCameraPermission(request);
                        return;
                    }
                }
                request.deny();
            }
        });

        webView.loadUrl("https://" + VIRTUAL_HOST + "/index.html");
    }

    private static String guessMime(String path) {
        if (path.endsWith(".html")) return "text/html";
        if (path.endsWith(".css")) return "text/css";
        if (path.endsWith(".js")) return "application/javascript";
        if (path.endsWith(".svg")) return "image/svg+xml";
        if (path.endsWith(".png")) return "image/png";
        return "application/octet-stream";
    }

    private void handleWebCameraPermission(PermissionRequest request) {
        if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            request.grant(new String[] {PermissionRequest.RESOURCE_VIDEO_CAPTURE});
        } else {
            pendingWebCameraRequest = request;
            requestPermissions(new String[] {Manifest.permission.CAMERA}, REQ_CAMERA_PERMISSION);
        }
    }

    public void promptSaveOrShareCsv(String fileName, byte[] csvBytes) {
        this.pendingCsvBytes = csvBytes;
        runOnUiThread(() -> {
            try {
                Intent createDoc = new Intent(Intent.ACTION_CREATE_DOCUMENT);
                createDoc.addCategory(Intent.CATEGORY_OPENABLE);
                createDoc.setType("text/csv");
                createDoc.putExtra(Intent.EXTRA_TITLE, fileName);
                startActivityForResult(createDoc, REQ_CREATE_CSV_DOC);
            } catch (Exception e) {
                Intent share = new Intent(Intent.ACTION_SEND);
                share.setType("text/plain");
                share.putExtra(Intent.EXTRA_SUBJECT, fileName);
                share.putExtra(Intent.EXTRA_TEXT, new String(csvBytes, StandardCharsets.UTF_8));
                startActivity(Intent.createChooser(share, "교통량 조사 CSV 공유"));
            }
        });
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_CREATE_CSV_DOC && resultCode == RESULT_OK && data != null && pendingCsvBytes != null) {
            Uri uri = data.getData();
            if (uri != null) {
                try (OutputStream os = getContentResolver().openOutputStream(uri)) {
                    if (os != null) {
                        os.write(pendingCsvBytes);
                        os.flush();
                    }
                } catch (IOException ignored) {
                }
            }
            pendingCsvBytes = null;
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_CAMERA_PERMISSION && pendingWebCameraRequest != null) {
            if (grantResults.length > 0 && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
                pendingWebCameraRequest.grant(new String[] {PermissionRequest.RESOURCE_VIDEO_CAPTURE});
            } else {
                pendingWebCameraRequest.deny();
            }
            pendingWebCameraRequest = null;
        }
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }
}
