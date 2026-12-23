package com.spencetron.app;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Tests {@link ServerProbe} against a real local HTTP server. The server is a small raw
 * {@link ServerSocket} responder (not com.sun.net.httpserver) so the test compiles against the
 * Android unit-test classpath.
 */
public class ServerProbeTest {

    @FunctionalInterface
    private interface Responder {
        HttpResponse respond(String path);
    }

    private static final class HttpResponse {
        final int status;
        final String body;
        final Map<String, String> headers = new LinkedHashMap<>();

        HttpResponse(int status, String body) {
            this.status = status;
            this.body = body == null ? "" : body;
        }

        HttpResponse header(String name, String value) {
            headers.put(name, value);
            return this;
        }
    }

    /** Minimal HTTP/1.1 responder: one request per connection, Connection: close. */
    private static final class MiniHttpServer implements AutoCloseable {
        private final ServerSocket socket;
        private final ExecutorService pool = Executors.newCachedThreadPool();
        private final Responder responder;
        private volatile boolean closed;

        MiniHttpServer(Responder responder) throws IOException {
            this.responder = responder;
            this.socket = new ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"));
            pool.execute(this::acceptLoop);
        }

        int port() {
            return socket.getLocalPort();
        }

        String origin() {
            return "http://127.0.0.1:" + port();
        }

        private void acceptLoop() {
            while (!closed) {
                try {
                    Socket client = socket.accept();
                    pool.execute(() -> serve(client));
                } catch (IOException e) {
                    if (!closed) {
                        continue;
                    }
                }
            }
        }

        private void serve(Socket client) {
            try (Socket sock = client) {
                BufferedReader in = new BufferedReader(
                        new InputStreamReader(sock.getInputStream(), StandardCharsets.ISO_8859_1));
                String requestLine = in.readLine();
                if (requestLine == null) {
                    return;
                }
                String[] parts = requestLine.split(" ");
                String path = parts.length >= 2 ? parts[1] : "/";
                String line;
                while ((line = in.readLine()) != null && !line.isEmpty()) {
                    // ignore request headers
                }
                HttpResponse resp = responder.respond(path);
                if (resp == null) {
                    resp = new HttpResponse(404, "");
                }
                byte[] body = resp.body.getBytes(StandardCharsets.UTF_8);
                StringBuilder head = new StringBuilder();
                head.append("HTTP/1.1 ").append(resp.status).append(" X\r\n");
                head.append("Connection: close\r\n");
                head.append("Content-Type: text/html; charset=utf-8\r\n");
                for (Map.Entry<String, String> entry : resp.headers.entrySet()) {
                    head.append(entry.getKey()).append(": ").append(entry.getValue()).append("\r\n");
                }
                head.append("Content-Length: ").append(body.length).append("\r\n\r\n");
                OutputStream out = sock.getOutputStream();
                out.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
                out.write(body);
                out.flush();
            } catch (IOException ignored) {
                // client went away
            }
        }

        @Override
        public void close() {
            closed = true;
            try {
                socket.close();
            } catch (IOException ignored) {
                // already closed
            }
            pool.shutdownNow();
        }
    }

    private static ServerProbe.Result probe(MiniHttpServer server, int timeoutMs) {
        try {
            return ServerProbe.probe(server.origin(), timeoutMs);
        } finally {
            server.close();
        }
    }

    @Test
    public void okWhenUiRootAnswers200() throws IOException {
        try (MiniHttpServer server = new MiniHttpServer(path ->
                new HttpResponse(200, "<!doctype html><title>SPENCETRON</title>"))) {
            ServerProbe.Result result = ServerProbe.probe(server.origin(), 2000);
            assertTrue(result.ok);
            assertEquals(200, result.status);
            assertEquals(server.origin() + "/", result.finalUrl);
        }
    }

    @Test
    public void forbiddenSurfacesServersAllowListExplanation() throws IOException {
        String body = "SPENCETRON does not accept connections from this address.\n"
                + "Add it to SPENCETRON_ALLOW_FROM in /etc/spencetron/spencetron.env, then run\n"
                + "  sudo /opt/spencetron/vm/gridctl firewall-sync && sudo systemctl restart spencetron\n";
        ServerProbe.Result result = probe(new MiniHttpServer(path -> new HttpResponse(403, body)), 2000);
        assertFalse(result.ok);
        assertEquals(403, result.status);
        assertTrue(result.message.contains("does not accept connections from this address"));
        assertTrue(result.message.contains("SPENCETRON_ALLOW_FROM"));
        assertFalse(result.message.contains("<"));
    }

    @Test
    public void misdirectedHostNameSurfacesExplanation() throws IOException {
        ServerProbe.Result result = probe(new MiniHttpServer(path -> new HttpResponse(421,
                "SPENCETRON does not answer to this host name.\nOpen it by IP address or as localhost.\n")), 2000);
        assertFalse(result.ok);
        assertEquals(421, result.status);
        assertTrue(result.message.contains("does not answer to this host name"));
    }

    @Test
    public void notReady503SurfacesBody() throws IOException {
        ServerProbe.Result result = probe(new MiniHttpServer(path -> new HttpResponse(503,
                "SPENCETRON is running, but the web UI was not found (index.html missing).\n")), 2000);
        assertFalse(result.ok);
        assertEquals(503, result.status);
        assertTrue(result.message.contains("web UI was not found"));
    }

    @Test
    public void internalError500IsReported() throws IOException {
        ServerProbe.Result result = probe(new MiniHttpServer(path -> new HttpResponse(500, "")), 2000);
        assertFalse(result.ok);
        assertEquals(500, result.status);
        assertTrue(result.message.contains("internal error (HTTP 500)"));
    }

    @Test
    public void notFoundMentionsAddress() throws IOException {
        ServerProbe.Result result = probe(new MiniHttpServer(path -> new HttpResponse(404, "")), 2000);
        assertFalse(result.ok);
        assertEquals(404, result.status);
        assertTrue(result.message.contains("No SPENCETRON UI was found at"));
    }

    @Test
    public void htmlErrorBodiesAreSquashed() throws IOException {
        String html = "<html><head><style>body{color:red}</style></head>"
                + "<body><h1>Forbidden</h1><p>Blocked&nbsp;by proxy</p><script>alert(1)</script></body></html>";
        ServerProbe.Result result = probe(new MiniHttpServer(path -> new HttpResponse(403, html)), 2000);
        assertFalse(result.ok);
        assertTrue(result.message.contains("Forbidden"));
        assertTrue(result.message.contains("Blocked by proxy"));
        assertFalse(result.message.contains("<h1>"));
        assertFalse(result.message.contains("alert(1)"));
        assertFalse(result.message.contains("color:red"));
    }

    @Test
    public void followsRedirectToTheUi() throws IOException {
        MiniHttpServer server = new MiniHttpServer(path -> {
            if (path.equals("/ui/")) {
                return new HttpResponse(200, "<!doctype html>");
            }
            return new HttpResponse(302, "").header("Location", "/ui/");
        });
        ServerProbe.Result result;
        try {
            result = ServerProbe.probe(server.origin(), 2000);
        } finally {
            server.close();
        }
        assertTrue(result.ok);
        assertEquals(server.origin() + "/ui/", result.finalUrl);
    }

    @Test
    public void reportsRedirectLoop() throws IOException {
        AtomicInteger hits = new AtomicInteger();
        ServerProbe.Result result = probe(new MiniHttpServer(path -> {
            hits.incrementAndGet();
            return new HttpResponse(302, "").header("Location", "/");
        }), 2000);
        assertFalse(result.ok);
        assertTrue(result.message.contains("Too many redirects"));
        assertTrue(hits.get() <= 5);
    }

    @Test
    public void connectionRefusedIsExplained() throws IOException {
        int closedPort;
        try (ServerSocket socket = new ServerSocket(0)) {
            closedPort = socket.getLocalPort();
        }
        ServerProbe.Result result = ServerProbe.probe("http://127.0.0.1:" + closedPort, 1500);
        assertFalse(result.ok);
        assertTrue(result.message, result.message.contains("Connection refused by 127.0.0.1:" + closedPort));
        assertTrue(result.message.contains("default SPENCETRON port is 7717"));
    }

    @Test
    public void timeoutIsExplained() throws IOException {
        ServerProbe.Result result = probe(new MiniHttpServer(path -> {
            try {
                Thread.sleep(900);
            } catch (InterruptedException ignored) {
                Thread.currentThread().interrupt();
            }
            return new HttpResponse(200, "late");
        }), 200);
        assertFalse(result.ok);
        assertTrue(result.message, result.message.contains("Timed out contacting"));
    }

    @Test
    public void invalidOriginFailsWithoutThrowing() {
        ServerProbe.Result result = ServerProbe.probe("", 1000);
        assertFalse(result.ok);
        assertNotNull(result.message);
        assertFalse(result.message.isEmpty());
    }

    @Test
    public void squashCollapsesWhitespaceAndTruncates() {
        assertEquals("a b\n\nc", ServerProbe.squash("  a\t b\r\n\n\n  c  "));
        String longText = "x".repeat(1200);
        String squashed = ServerProbe.squash(longText);
        assertTrue(squashed.length() < 800);
        assertTrue(squashed.endsWith("..."));
    }
}
