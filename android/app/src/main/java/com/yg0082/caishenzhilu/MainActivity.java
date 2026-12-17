package com.yg0082.caishenzhilu;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.graphics.Color;
import android.graphics.PorterDuff;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.content.Intent;
import android.os.Build;
import android.provider.Settings;
import android.app.DownloadManager;
import android.content.Context;
import android.net.Uri;
import android.os.Environment;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;

// 财神指路 2.5：WebView 套壳，只打开 GitHub Pages 上的网页版 APP。
// 数据每天由管线自动更新，壳本身不用为数据发新版。
// 纯 Java + 系统框架，不依赖 AndroidX，便于手动编译（见 README）。
// 2026-12-08 加固：WebView 建不出来不再闪退，改显示原因；
// 网页打不开也不再白屏，显示错误和重试按钮。
// 2026-12-09 启动提速：点开 APP 先立刻显示加载页（标题 + 转圈），不再对着
// 白屏等 3 秒——慢的那 3 秒是网页本身在下载（GitHub Pages 在国内慢，加上
// 网页 2.0 同步后变大到约 620KB，1.0 时只有约 166KB），壳里没有任何人为
// 延时；加载页一出现就是“已打开”，网页画出第一帧就马上切过去，不等全部
// 资源都下完（onPageCommitVisible）。WebView 底色改成跟网页一致的深色，
// 切过去不再闪一下白屏。
public class MainActivity extends Activity {
    private static final String HOME_URL = "https://caishen.yanggang.eu.org/";
    // 网页底色（跟空间/网页版一致），加载页和 WebView 都用它，不闪白屏
    private static final int BG_DARK = 0xFF0D1117;

    private WebView webView;
    private LinearLayout splashView;
    private LinearLayout errorView;
    private TextView errorText;
    private boolean pageFailed = false;
    private boolean contentShown = false;
    // 4.2 头像上传：WebView 文件选择回调（取消时回 null，不卡死）
    private ValueCallback<Uri[]> filePathCallback;
    private static final int FILE_CHOOSER_REQUEST = 1001;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        // 加载页：点开立刻就能看见，不用对着白屏等网页下载
        splashView = new LinearLayout(this);
        splashView.setOrientation(LinearLayout.VERTICAL);
        splashView.setGravity(Gravity.CENTER);
        splashView.setBackgroundColor(BG_DARK);
        splashView.setPadding(48, 48, 48, 48);
        TextView title = new TextView(this);
        title.setText("财神指路");
        title.setTextColor(Color.WHITE);
        title.setTextSize(28);
        title.setGravity(Gravity.CENTER);
        ProgressBar spinner = new ProgressBar(this);
        spinner.getIndeterminateDrawable().setColorFilter(Color.WHITE, PorterDuff.Mode.SRC_IN);
        TextView loading = new TextView(this);
        loading.setText("正在加载…");
        loading.setTextColor(0xFF9AA4B2);
        loading.setTextSize(15);
        loading.setGravity(Gravity.CENTER);
        splashView.addView(title, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        LinearLayout.LayoutParams sp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        sp.topMargin = 36;
        sp.bottomMargin = 24;
        splashView.addView(spinner, sp);
        splashView.addView(loading, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        setContentView(splashView);

        // 错误页：WebView 建不出来或网页打不开时显示，不闪退
        errorView = new LinearLayout(this);
        errorView.setOrientation(LinearLayout.VERTICAL);
        errorView.setGravity(Gravity.CENTER);
        errorView.setBackgroundColor(Color.WHITE);
        errorView.setPadding(48, 48, 48, 48);
        errorText = new TextView(this);
        errorText.setTextColor(Color.BLACK);
        errorText.setTextSize(16);
        errorText.setGravity(Gravity.CENTER);
        Button retry = new Button(this);
        retry.setText("重试");
        retry.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                pageFailed = false;
                contentShown = false;
                if (webView != null) {
                    setContentView(splashView);
                    loadLocalPage();
                }
            }
        });
        errorView.addView(errorText, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        errorView.addView(retry, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        try {
            webView = new WebView(this);
        } catch (Throwable t) {
            // 系统 WebView 不可用（被禁用、正在更新等）：显示原因，不闪退
            showError("系统 WebView 不可用，应用无法显示网页。\n请检查系统 WebView 是否被禁用或正在更新，更新完再打开本应用。");
            return;
        }
        webView.setBackgroundColor(BG_DARK);
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setAllowContentAccess(true);
        settings.setDatabaseEnabled(true);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setSupportZoom(true);
        settings.setBuiltInZoomControls(true);
        settings.setDisplayZoomControls(false);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return false; // 所有链接都在 WebView 内打开
            }

            @Override
            public void onPageCommitVisible(WebView view, String url) {
                // 网页画出第一帧就切过去，不等全部资源下完
                showContent();
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                showContent();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    pageFailed = true;
                    showError("网页打不开：" + error.getDescription()
                            + "\n\n地址：" + HOME_URL
                            + "\n请检查手机网络，或开代理再点重试。");
                }
            }

            @Override
            @SuppressWarnings("deprecation")
            public void onReceivedError(WebView view, int errorCode, String description, String failingUrl) {
                pageFailed = true;
                showError("网页打不开：" + description
                        + "\n\n地址：" + HOME_URL
                        + "\n请检查手机网络，或开代理再点重试。");
            }
        });
        webView.setWebChromeClient(new WebChromeClient() {
            // 4.2：实现文件选择，页面点「上传自己的图片」才能弹相册/文件
            // （空 WebChromeClient 时安卓 WebView 点 file input 无反应）。
            @Override
            public boolean onShowFileChooser(WebView view,
                    ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (filePathCallback != null) {
                    filePathCallback.onReceiveValue(null);
                }
                filePathCallback = callback;
                try {
                    Intent intent = params.createIntent();
                    intent.addCategory(Intent.CATEGORY_OPENABLE);
                    startActivityForResult(intent, FILE_CHOOSER_REQUEST);
                    return true;
                } catch (Throwable t) {
                    filePathCallback = null;
                    callback.onReceiveValue(null);
                    return false;
                }
            }
        });
        webView.setDownloadListener(new DownloadListener() {
            @Override public void onDownloadStart(String url, String userAgent,
                    String contentDisposition, String mimeType, long contentLength) {
                try {
                    DownloadManager.Request req = new DownloadManager.Request(Uri.parse(url));
                    req.setMimeType("application/vnd.android.package-archive");
                    req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                    String name = url.substring(url.lastIndexOf('/') + 1);
                    req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
                    DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
                    dm.enqueue(req);
                } catch (Throwable ignored) {}
            }
        });
        webView.addJavascriptInterface(new JsBridge(), "Android");
        if (savedInstanceState == null) {
            loadLocalPage();
        } else {
            showContent();
        }
    }


    // 3.8：页面打包进 APP 本地打开，秒开不依赖网络；后台下载新版页面，
    // 下次打开自动用新版（数据仍由页面里的 app-data 更新器拉取）。
    private void loadLocalPage() {
        // 页面随安装包走，改版只推送版本消息、客户端安装新版（用户 2026-12-12 定）
        // 4.8：已安装版本读包本身的 versionName，不再写死（4.6/4.7 写死 4.5，
        // 装上新版仍显示 4.5 并一直提示更新）。
        String vn = "";
        try {
            vn = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (Exception e) { vn = ""; }
        webView.loadUrl("file:///android_asset/index.html?app=" + (vn == null ? "" : vn));
    }

    // 3.17：页面点绿字 -> 桥接后台下载 APK，边下边回调页面进度条，
    // 下完自动弹系统安装界面。4.11（2026-12-17 用户批准）：三线路
    // （CF/GitHub/联通云）并行竞速，哪条先下完用哪条，其余立即断开；
    // 不再国内线优先傻等。旧 downloadApk 两线签名保留兼容旧页面。
    private volatile boolean downloading = false;
    private final java.util.concurrent.atomic.AtomicInteger dlLastPct =
            new java.util.concurrent.atomic.AtomicInteger(-1);

    public class JsBridge {
        @JavascriptInterface
        public void downloadApk(final String url, final String fallbackUrl, final String fileName) {
            downloadApk3(url, fallbackUrl, null, fileName);
        }

        @JavascriptInterface
        public void downloadApk3(final String url1, final String url2,
                                 final String url3, final String fileName) {
            if (downloading) return;
            downloading = true;
            new Thread(new Runnable() {
                @Override public void run() {
                    try {
                        String name = (fileName == null || fileName.contains("/")
                                || fileName.contains("..")) ? "caishen-zhilu.apk" : fileName;
                        File dst = new File(getCacheDir(), name);
                        // 已有完整包（上次下完取消了安装）直接弹安装，不重复下载
                        if (!(dst.exists() && dst.length() > 100000)) {
                            java.util.List<String> urls =
                                    new java.util.ArrayList<String>();
                            for (String u : new String[]{url1, url2, url3}) {
                                if (u != null && u.length() > 0 && !urls.contains(u)) {
                                    urls.add(u);
                                }
                            }
                            if (urls.isEmpty()) throw new Exception("no url");
                            downloadRace(urls, dst);
                        }
                        jsCallback("window.__dlDone&&window.__dlDone()");
                        installApk(dst);
                    } catch (Throwable e) {
                        jsCallback("window.__dlError&&window.__dlError('下载失败')");
                    } finally {
                        downloading = false;
                    }
                }
            }).start();
        }
    }

    // 三线路并行竞速：各下各的临时文件，首个完整下完者胜出并落到 dst，
    // 其余线程下一轮读时发现已有人胜出立即断开删临时文件。
    private void downloadRace(final java.util.List<String> urls, final File dst)
            throws Exception {
        dlLastPct.set(-1);
        final java.util.concurrent.atomic.AtomicBoolean won =
                new java.util.concurrent.atomic.AtomicBoolean(false);
        final java.util.concurrent.atomic.AtomicReference<Throwable> lastErr =
                new java.util.concurrent.atomic.AtomicReference<Throwable>();
        final java.util.concurrent.CountDownLatch latch =
                new java.util.concurrent.CountDownLatch(urls.size());
        for (int i = 0; i < urls.size(); i++) {
            final String url = urls.get(i);
            final File tmp = new File(dst.getParentFile(),
                    dst.getName() + ".tmp" + i);
            new Thread(new Runnable() {
                @Override public void run() {
                    try {
                        downloadToTmp(url, tmp, won);
                        synchronized (dst) {
                            if (won.compareAndSet(false, true)) {
                                if (dst.exists()) dst.delete();
                                if (!tmp.renameTo(dst)) {
                                    won.set(false);
                                    throw new Exception("rename failed");
                                }
                            } else {
                                tmp.delete();
                            }
                        }
                    } catch (Throwable e) {
                        lastErr.set(e);
                        tmp.delete();
                    } finally {
                        latch.countDown();
                    }
                }
            }).start();
        }
        latch.await();
        if (!won.get() || !dst.exists() || dst.length() <= 100000) {
            Throwable e = lastErr.get();
            throw new Exception(e == null ? "download failed" : String.valueOf(e));
        }
    }

    private void downloadToTmp(String url, File tmp,
                               java.util.concurrent.atomic.AtomicBoolean won)
            throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setConnectTimeout(15000);
        c.setReadTimeout(30000);
        c.setInstanceFollowRedirects(true);
        int code = c.getResponseCode();
        if (code < 200 || code >= 300) throw new Exception("http " + code);
        long total = c.getContentLength();
        InputStream in = c.getInputStream();
        FileOutputStream out = new FileOutputStream(tmp);
        byte[] buf = new byte[16384];
        long done = 0;
        int n;
        try {
            while ((n = in.read(buf)) > 0) {
                if (won.get()) throw new Exception("race lost");
                out.write(buf, 0, n);
                done += n;
                if (total > 0) {
                    int pct = (int) (done * 100 / total);
                    int prev;
                    do {
                        prev = dlLastPct.get();
                        if (pct <= prev) break;
                    } while (!dlLastPct.compareAndSet(prev, pct));
                    if (pct > prev) {
                        jsCallback("window.__dlProgress&&window.__dlProgress("
                                + pct + ")");
                    }
                }
            }
        } finally {
            try { out.close(); } catch (Throwable ignored) {}
            try { in.close(); } catch (Throwable ignored) {}
            c.disconnect();
        }
        if (tmp.length() <= 100000) {
            tmp.delete();
            throw new Exception("file too small");
        }
    }

    private void installApk(File apk) {
        // Android 8+ 需用户允许本应用安装未知应用；没允许先去系统设置开，
        // 页面绿字恢复可点，回来再点直接弹安装（包已下好不重复下）。
        if (Build.VERSION.SDK_INT >= 26 && !getPackageManager().canRequestPackageInstalls()) {
            jsCallback("window.__dlError&&window.__dlError('请先允许财神指路安装应用')");
            try {
                Intent si = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + getPackageName()));
                si.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(si);
            } catch (Throwable ignored) {}
            return;
        }
        Uri uri = Uri.parse("content://" + getPackageName() + ".fileprovider/" + apk.getName());
        Intent intent = new Intent(Intent.ACTION_VIEW);
        intent.setDataAndType(uri, "application/vnd.android.package-archive");
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                | Intent.FLAG_ACTIVITY_NEW_TASK);
        startActivity(intent);
    }

    private void jsCallback(final String js) {
        runOnUiThread(new Runnable() {
            @Override public void run() {
                if (webView != null) webView.evaluateJavascript(js, null);
            }
        });
    }

    private void downloadLatestPage() {
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(HOME_URL).openConnection();
            c.setConnectTimeout(15000);
            c.setReadTimeout(30000);
            InputStream in = c.getInputStream();
            File tmp = new File(getFilesDir(), "index.html.tmp");
            FileOutputStream out = new FileOutputStream(tmp);
            byte[] buf = new byte[16384];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            out.close(); in.close();
            if (tmp.length() > 100000) {
                File dst = new File(getFilesDir(), "index.html");
                if (dst.exists()) dst.delete();
                tmp.renameTo(dst);
            } else {
                tmp.delete();
            }
        } catch (Throwable ignored) {
            // 下载失败不影响本地页面使用
        }
    }

    private void showContent() {
        if (!pageFailed && !contentShown && webView != null) {
            contentShown = true;
            setContentView(webView);
        }
    }

    private void showError(String msg) {
        errorText.setText(msg);
        setContentView(errorView);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == FILE_CHOOSER_REQUEST && filePathCallback != null) {
            // 选中回 Uri 数组，取消/无结果 parseResult 回 null，页面不卡死
            filePathCallback.onReceiveValue(
                    WebChromeClient.FileChooserParams.parseResult(resultCode, data));
            filePathCallback = null;
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        if (webView != null) {
            webView.saveState(outState);
        }
    }

    @Override
    protected void onRestoreInstanceState(Bundle savedInstanceState) {
        super.onRestoreInstanceState(savedInstanceState);
        if (webView != null) {
            webView.restoreState(savedInstanceState);
        }
    }

    // 返回键：网页能后退就后退，退到头再退出应用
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
        if (filePathCallback != null) {
            filePathCallback.onReceiveValue(null);
            filePathCallback = null;
        }
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }
}
