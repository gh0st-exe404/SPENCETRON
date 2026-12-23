package com.spencetron.app;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.ConnectException;
import java.net.HttpURLConnection;
import java.net.MalformedURLException;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.UnknownHostException;
import java.nio.charset.StandardCharsets;
import java.util.Locale;

import javax.net.ssl.SSLException;

/**
 * Checks that a SPENCETRON control server answers at an origin before the WebView loads it, the
 * same role the desktop shell's probe plays. Mirrors {@code SpencetronDesktop/MainWindow.xaml.cs}:
 * any answer below 500 means the server is up, but here the server's own explanation for 403 /
 * 421 / 503 is surfaced so the user sees why the grid refused the connection.
 *
 * Pure Java (HttpURLConnection only) so it is unit tested against a local HTTP server on the host.
 */
public final class ServerProbe {

    public static final int DEFAULT_TIMEOUT_MS = 4000;
    public static final String USER_AGENT = "SpencetronAndroid/1.0";
    private static final int MAX_REDIRECTS = 4;
    private static final int MAX_BODY_BYTES = 4096;
    private static final int MAX_MESSAGE_CHARS = 700;

    private ServerProbe() {
    }

    /** Outcome of one probe. {@code ok} means the WebView can load the origin. */
    public static final class Result {
        public final boolean ok;
        public final int status;
        public final String message;
        public final String finalUrl;

        private Result(boolean ok, int status, String message, String finalUrl) {
            this.ok = ok;
            this.status = status;
            this.message = message;
            this.finalUrl = finalUrl;
        }

        static Result ok(String finalUrl, int status) {
            return new Result(true, status, "", finalUrl);
        }

        static Result fail(int status, String message) {
            return new Result(false, status, message == null ? "" : message, "");
        }
    }

    public static Result probe(String origin) {
        return probe(origin, DEFAULT_TIMEOUT_MS);
    }

    /**
     * GETs the UI root of {@code origin}, following up to four http(s) redirects. Never throws:
     * every failure comes back as a {@link Result} with a message fit for the connect screen.
     */
    public static Result probe(String origin, int timeoutMs) {
        if (origin == null || origin.isEmpty()) {
            return Result.fail(0, "Invalid server address.");
        }
        String current = ServerUrl.baseUrl(origin);
        String hostPort = ServerUrl.displayHostPort(origin);
        try {
            for (int hop = 0; hop <= MAX_REDIRECTS; hop++) {
                HttpURLConnection conn = null;
                try {
                    conn = (HttpURLConnection) new URL(current).openConnection();
                    conn.setConnectTimeout(timeoutMs);
                    conn.setReadTimeout(timeoutMs);
                    conn.setInstanceFollowRedirects(false);
                    conn.setUseCaches(false);
                    conn.setRequestProperty("Accept", "text/html,application/xhtml+xml");
                    conn.setRequestProperty("User-Agent", USER_AGENT);
                    int code = conn.getResponseCode();
                    if (isRedirect(code)) {
                        String location = conn.getHeaderField("Location");
                        if (location == null || location.trim().isEmpty()) {
                            return Result.fail(code, "The server answered HTTP " + code
                                    + " without a redirect address.");
                        }
                        URL next = new URL(new URL(current), location.trim());
                        String scheme = next.getProtocol() == null
                                ? "" : next.getProtocol().toLowerCase(Locale.ROOT);
                        if (!scheme.equals("http") && !scheme.equals("https")) {
                            return Result.fail(0, "The server redirected to an unsupported address ("
                                    + scheme + ").");
                        }
                        current = next.toString();
                        continue;
                    }
                    if (code >= 200 && code < 300) {
                        return Result.ok(current, code);
                    }
                    String body = readBody(conn);
                    return Result.fail(code, describeHttpError(code, current, body));
                } finally {
                    if (conn != null) {
                        conn.disconnect();
                    }
                }
            }
            return Result.fail(0, "Too many redirects.");
        } catch (MalformedURLException e) {
            return Result.fail(0, "Invalid server address.");
        } catch (UnknownHostException e) {
            return Result.fail(0, "Cannot resolve the host name \"" + hostPort
                    + "\". Check the address and this device's network connection.");
        } catch (ConnectException e) {
            return Result.fail(0, "Connection refused by " + hostPort
                    + ". Is SPENCETRON running, reachable on this network, and listening on this port?"
                    + portHint(origin));
        } catch (SocketTimeoutException e) {
            return Result.fail(0, "Timed out contacting " + hostPort
                    + ". Check that this device and the SPENCETRON host are on the same network."
                    + portHint(origin));
        } catch (SSLException e) {
            return Result.fail(0, "TLS error while contacting " + hostPort + ": " + safeMessage(e));
        } catch (IOException e) {
            return Result.fail(0, "Could not reach " + hostPort + ": " + safeMessage(e));
        } catch (RuntimeException e) {
            return Result.fail(0, "Could not reach " + hostPort + ": " + safeMessage(e));
        }
    }

    private static boolean isRedirect(int code) {
        return code == 301 || code == 302 || code == 303 || code == 307 || code == 308;
    }

    private static String describeHttpError(int code, String url, String rawBody) {
        String body = squash(rawBody);
        switch (code) {
            case 403:
                return body.isEmpty()
                        ? "SPENCETRON refused this device's address (HTTP 403)."
                        : body;
            case 421:
                return body.isEmpty()
                        ? "SPENCETRON does not answer to this host name (HTTP 421)."
                        : body;
            case 404:
                return "No SPENCETRON UI was found at " + url + " (HTTP 404).";
            case 503:
                return body.isEmpty()
                        ? "SPENCETRON is not ready yet (HTTP 503). Try again in a moment."
                        : body;
            default:
                if (code >= 500) {
                    return "SPENCETRON reported an internal error (HTTP " + code + ")."
                            + (body.isEmpty() ? "" : "\n\n" + body);
                }
                return "SPENCETRON answered HTTP " + code + " at " + url + "."
                        + (body.isEmpty() ? "" : "\n\n" + body);
        }
    }

    private static String portHint(String origin) {
        int port = ServerUrl.effectivePort(origin);
        if (port != ServerUrl.DEFAULT_PORT) {
            return "\n\nThe default SPENCETRON port is " + ServerUrl.DEFAULT_PORT + ".";
        }
        return "";
    }

    private static String safeMessage(Throwable t) {
        String msg = t.getMessage();
        if (msg == null || msg.trim().isEmpty()) {
            return t.getClass().getSimpleName();
        }
        return msg;
    }

    private static String readBody(HttpURLConnection conn) {
        InputStream in = null;
        try {
            in = conn.getErrorStream();
            if (in == null) {
                return "";
            }
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[1024];
            int total = 0;
            while (total < MAX_BODY_BYTES) {
                int n = in.read(buf, 0, Math.min(buf.length, MAX_BODY_BYTES - total));
                if (n <= 0) {
                    break;
                }
                out.write(buf, 0, n);
                total += n;
            }
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        } catch (IOException e) {
            return "";
        } finally {
            if (in != null) {
                try {
                    in.close();
                } catch (IOException ignored) {
                    // nothing to do
                }
            }
        }
    }

    /** Reduces a plain-text or HTML error body to a short readable message. */
    static String squash(String raw) {
        if (raw == null) {
            return "";
        }
        String text = raw.replaceAll("(?s)<script[^>]*>.*?</script>", " ")
                .replaceAll("(?s)<style[^>]*>.*?</style>", " ")
                .replaceAll("<[^>]+>", " ")
                .replace("&nbsp;", " ")
                .replace("&amp;", "&")
                .replace("&lt;", "<")
                .replace("&gt;", ">")
                .replace("&#39;", "'")
                .replace("&quot;", "\"");
        text = text.replaceAll("[\\t\\r\\f\\u000b]+", " ")
                .replaceAll(" *\\n *", "\n")
                .replaceAll("\\n{3,}", "\n\n")
                .replaceAll(" {2,}", " ")
                .trim();
        if (text.length() > MAX_MESSAGE_CHARS) {
            text = text.substring(0, MAX_MESSAGE_CHARS).trim() + "...";
        }
        return text;
    }
}
