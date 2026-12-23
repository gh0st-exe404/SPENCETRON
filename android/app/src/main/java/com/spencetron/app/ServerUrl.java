package com.spencetron.app;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.Locale;

/**
 * Parsing and normalising of SPENCETRON server addresses. Pure Java so it can be unit tested on
 * the host JVM.
 *
 * The control server serves the whole UI at the root of its origin (port 7717 by default), so an
 * origin is all the app stores: {@code scheme://host[:port]} with no trailing slash.
 */
public final class ServerUrl {

    /** Default port of the SPENCETRON control server (SPENCETRON_PORT). */
    public static final int DEFAULT_PORT = 7717;

    private ServerUrl() {
    }

    /**
     * Turns what the user typed into a canonical origin {@code scheme://host[:port]}, or null when
     * it is not a usable http(s) address. A missing scheme means http. Path, query and fragment
     * are dropped (the UI always lives at the origin root); credentials in the URL are refused.
     */
    public static String normalizeOrigin(String input) {
        if (input == null) {
            return null;
        }
        String s = input.trim();
        if (s.isEmpty()) {
            return null;
        }
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (Character.isWhitespace(c) || Character.isISOControl(c)) {
                return null;
            }
        }
        if (!s.contains("://")) {
            s = "http://" + s;
        }
        URI uri;
        try {
            uri = new URI(s);
        } catch (URISyntaxException e) {
            return null;
        }
        String scheme = uri.getScheme();
        if (scheme == null) {
            return null;
        }
        scheme = scheme.toLowerCase(Locale.ROOT);
        if (!scheme.equals("http") && !scheme.equals("https")) {
            return null;
        }
        if (uri.getRawUserInfo() != null) {
            return null; // no user:password@host in the address
        }
        String host = uri.getHost();
        if (host == null || host.isEmpty()) {
            return null;
        }
        if (host.startsWith("[") && host.endsWith("]")) {
            host = host.substring(1, host.length() - 1);
        }
        if (host.isEmpty() || host.contains("[") || host.contains("]")) {
            return null;
        }
        if (host.contains(":") && !isIpv6Literal(host)) {
            return null;
        }
        int port = uri.getPort();
        if (port == 0 || port > 65535) {
            return null;
        }
        host = host.toLowerCase(Locale.ROOT);
        StringBuilder out = new StringBuilder(scheme).append("://");
        if (host.contains(":")) {
            out.append('[').append(host).append(']');
        } else {
            out.append(host);
        }
        if (port != -1) {
            out.append(':').append(port);
        }
        return out.toString();
    }

    /** The origin with the trailing slash the server expects for the UI root. */
    public static String baseUrl(String origin) {
        if (origin == null) {
            return null;
        }
        return origin.endsWith("/") ? origin : origin + "/";
    }

    /** True when the scheme, host and effective port of {@code url} match {@code origin}. */
    public static boolean sameOrigin(String origin, String url) {
        if (origin == null || url == null) {
            return false;
        }
        try {
            URI a = new URI(origin);
            URI b = new URI(url);
            String schemeA = a.getScheme();
            String schemeB = b.getScheme();
            if (schemeA == null || schemeB == null || !schemeA.equalsIgnoreCase(schemeB)) {
                return false;
            }
            String hostA = bareHost(a.getHost());
            String hostB = bareHost(b.getHost());
            if (hostA == null || hostB == null || !hostA.equalsIgnoreCase(hostB)) {
                return false;
            }
            return effectivePort(a) == effectivePort(b);
        } catch (URISyntaxException e) {
            return false;
        }
    }

    /** Host and port for messages, for example {@code 192.168.1.20:7717} or {@code [::1]:7717}. */
    public static String displayHostPort(String origin) {
        if (origin == null) {
            return "";
        }
        try {
            URI uri = new URI(origin);
            String host = uri.getHost();
            if (host == null || host.isEmpty()) {
                return origin;
            }
            if (host.startsWith("[") && host.endsWith("]")) {
                host = host.substring(1, host.length() - 1);
            }
            if (host.contains(":")) {
                host = "[" + host + "]";
            }
            return host + ":" + effectivePort(uri);
        } catch (URISyntaxException e) {
            return origin;
        }
    }

    /** The port {@code origin} effectively connects to (explicit, or 80/443 by scheme); -1 if bad. */
    public static int effectivePort(String origin) {
        if (origin == null) {
            return -1;
        }
        try {
            return effectivePort(new URI(origin));
        } catch (URISyntaxException e) {
            return -1;
        }
    }

    private static int effectivePort(URI uri) {
        int port = uri.getPort();
        if (port != -1) {
            return port;
        }
        return "https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80;
    }

    private static String bareHost(String host) {
        if (host == null || host.isEmpty()) {
            return null;
        }
        if (host.startsWith("[") && host.endsWith("]")) {
            return host.substring(1, host.length() - 1);
        }
        return host;
    }

    private static boolean isIpv6Literal(String host) {
        if (host.indexOf(':') == host.lastIndexOf(':')) {
            return false;
        }
        for (int i = 0; i < host.length(); i++) {
            char c = host.charAt(i);
            boolean hex = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
            if (!hex && c != ':' && c != '.') {
                return false;
            }
        }
        return true;
    }
}
