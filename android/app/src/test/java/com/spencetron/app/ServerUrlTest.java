package com.spencetron.app;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class ServerUrlTest {

    @Test
    public void normalizesHostPortToHttp() {
        assertEquals("http://192.168.1.20:7717", ServerUrl.normalizeOrigin("192.168.1.20:7717"));
        assertEquals("http://localhost:7717", ServerUrl.normalizeOrigin("localhost:7717"));
    }

    @Test
    public void trimsAndDropsPathQueryAndFragment() {
        assertEquals("http://192.168.1.20:7717", ServerUrl.normalizeOrigin("  http://192.168.1.20:7717/  "));
        assertEquals("http://host:7717", ServerUrl.normalizeOrigin("http://host:7717/#/bot/3/chat"));
        assertEquals("https://grid.example.com", ServerUrl.normalizeOrigin("https://grid.example.com/ui/?a=1"));
    }

    @Test
    public void lowercasesSchemeAndHost() {
        assertEquals("http://myhost:7717", ServerUrl.normalizeOrigin("HTTP://MyHost:7717"));
    }

    @Test
    public void keepsIpv6Literal() {
        assertEquals("http://[::1]:7717", ServerUrl.normalizeOrigin("http://[::1]:7717"));
        assertEquals("http://[::1]", ServerUrl.normalizeOrigin("[::1]"));
        assertEquals("[::1]:7717", ServerUrl.displayHostPort("http://[::1]:7717"));
    }

    @Test
    public void rejectsUnusableAddresses() {
        assertNull(ServerUrl.normalizeOrigin(null));
        assertNull(ServerUrl.normalizeOrigin(""));
        assertNull(ServerUrl.normalizeOrigin("   "));
        assertNull(ServerUrl.normalizeOrigin("ftp://host"));
        assertNull(ServerUrl.normalizeOrigin("http://"));
        assertNull(ServerUrl.normalizeOrigin("http://user:pass@host:7717"));
        assertNull(ServerUrl.normalizeOrigin("http://host:99999"));
        assertNull(ServerUrl.normalizeOrigin("http://host:abc"));
        assertNull(ServerUrl.normalizeOrigin("http://bad host:7717"));
        assertNull(ServerUrl.normalizeOrigin("javascript:alert(1)"));
    }

    @Test
    public void baseUrlAddsTrailingSlashOnce() {
        assertEquals("http://host:7717/", ServerUrl.baseUrl("http://host:7717"));
        assertEquals("http://host:7717/", ServerUrl.baseUrl("http://host:7717/"));
    }

    @Test
    public void sameOriginComparesSchemeHostAndEffectivePort() {
        assertTrue(ServerUrl.sameOrigin("http://h:7717", "http://h:7717/"));
        assertTrue(ServerUrl.sameOrigin("http://h:7717", "http://h:7717/api/events"));
        assertTrue(ServerUrl.sameOrigin("http://h:7717", "http://H:7717/login.html"));
        assertTrue(ServerUrl.sameOrigin("http://h", "http://h:80/x"));
        assertTrue(ServerUrl.sameOrigin("https://h", "https://h:443/x"));

        assertFalse(ServerUrl.sameOrigin("http://h:7717", "http://h:7718/"));
        assertFalse(ServerUrl.sameOrigin("http://h:7717", "https://h:7717/"));
        assertFalse(ServerUrl.sameOrigin("http://h:7717", "http://other:7717/"));
        assertFalse(ServerUrl.sameOrigin("http://h:7717", "http://sub.h:7717/"));
        assertFalse(ServerUrl.sameOrigin("http://h:7717", "http://h:7717.evil.example/"));
        assertFalse(ServerUrl.sameOrigin("http://h:7717", "ws://h:7717/api/bots/1/vnc"));
        assertFalse(ServerUrl.sameOrigin("http://h:7717", null));
        assertFalse(ServerUrl.sameOrigin(null, "http://h:7717/"));
    }

    @Test
    public void displayHostPortAndEffectivePort() {
        assertEquals("192.168.1.20:7717", ServerUrl.displayHostPort("http://192.168.1.20:7717"));
        assertEquals("grid.example.com:443", ServerUrl.displayHostPort("https://grid.example.com"));
        assertEquals(7717, ServerUrl.effectivePort("http://h:7717"));
        assertEquals(80, ServerUrl.effectivePort("http://h"));
        assertEquals(443, ServerUrl.effectivePort("https://h"));
        assertEquals(-1, ServerUrl.effectivePort("not a url"));
    }
}
