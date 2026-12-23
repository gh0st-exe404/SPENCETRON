# Keep the @JavascriptInterface bridge method reachable from WebView JavaScript.
-keepclassmembers class com.spencetron.app.ClipboardBridge {
    @android.webkit.JavascriptInterface <methods>;
}
