# Keep the @JavascriptInterface bridge method reachable from WebView JavaScript.
-keepclassmembers class com.cybertron.app.ClipboardBridge {
    @android.webkit.JavascriptInterface <methods>;
}
