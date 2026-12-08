package com.yg0082.caishenzhilu;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.graphics.Color;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

// 财神指路 1.0：WebView 套壳，只打开 GitHub Pages 上的网页版 APP。
// 数据每天由管线自动更新，壳本身不用为数据发新版。
// 纯 Java + 系统框架，不依赖 AndroidX，便于手动编译（见 README）。
// 2026-12-08 加固：WebView 建不出来不再闪退，改显示原因；
// 网页打不开也不再白屏，显示错误和重试按钮。
public class MainActivity extends Activity {
    private static final String HOME_URL = "https://yg0082.github.io/caishen-zhilu/";

    private WebView webView;
    private LinearLayout errorView;
    private TextView errorText;
    private boolean pageFailed = false;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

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
                if (webView != null) {
                    setContentView(webView);
                    webView.loadUrl(HOME_URL);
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
        setContentView(webView);
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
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
            public void onPageFinished(WebView view, String url) {
                if (!pageFailed) {
                    setContentView(webView);
                }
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
        webView.setWebChromeClient(new WebChromeClient());
        if (savedInstanceState == null) {
            webView.loadUrl(HOME_URL);
        }
    }

    private void showError(String msg) {
        errorText.setText(msg);
        setContentView(errorView);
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
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }
}
