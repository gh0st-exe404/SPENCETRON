package com.spencetron.app;

import android.webkit.JavascriptInterface;

/**
 * The only object exposed to the SPENCETRON web page as {@code window.SpencetronAndroid}.
 *
 * It exists because the "Send clipboard text" dialog in the grid UI reads
 * {@code navigator.clipboard.readText()}, which browsers only allow on secure origins (https or
 * localhost). A grid reached over plain HTTP on the LAN is not a secure origin, so the WebView
 * injects a tiny shim that delegates to this bridge. It exposes nothing but reading the clipboard.
 */
public final class ClipboardBridge {

    private final MainActivity activity;

    ClipboardBridge(MainActivity activity) {
        this.activity = activity;
    }

    @JavascriptInterface
    public String getClipboardText() {
        return activity.readClipboardText();
    }
}
