using System.Diagnostics;
using System.IO.Compression;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using SpencetronChat.Services;

namespace SpencetronChat.SmokeTests;

/// <summary>
/// Exercises the service layer without a real provider: a local SSE mock stands in for the API,
/// and DPAPI is the real Windows DPAPI. Run with: dotnet run --project tools/ChatClient.SmokeTests
/// </summary>
internal static class Program
{
    private static int _checks;
    private static int _failures;
    private static string _key = string.Empty;

    private static async Task<int> Main()
    {
        string temp = Path.Combine(Path.GetTempPath(), "spencetron-chat-smoke-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(temp);

        try
        {
            _key = "sk-" + Guid.NewGuid().ToString("N"); // generated, never a real credential
            TestKeyStore(temp);
            TestSettingsStore(temp);
            TestValidation();
            TestAttachments(temp);
            await TestStreamAsync();
            await TestAttachmentsInRequestAsync();
            await TestKeylessAsync();
            await TestSessionHeadersAsync();
            await TestRetryAfterAsync();
            await TestBackoffAsync();
            await TestGiveUpAsync();
            await TestCancelAsync();
        }
        finally
        {
            try
            {
                Directory.Delete(temp, recursive: true);
            }
            catch (IOException)
            {
                // A locked temp file must not hide the test result.
            }
        }

        Console.WriteLine();
        Console.WriteLine($"{_checks - _failures}/{_checks} checks passed");
        return _failures == 0 ? 0 : 1;
    }

    private static void TestKeyStore(string temp)
    {
        Section("ApiKeyStore (DPAPI)");
        string path = Path.Combine(temp, "key.bin");
        var store = new ApiKeyStore(path);

        Check("no key before the first save", store.Load() is null && !store.Exists);
        store.Save(_key);
        Check("key round-trips through Protect/Unprotect", store.Load() == _key);

        byte[] onDisk = File.ReadAllBytes(path);
        byte[] keyBytes = Encoding.UTF8.GetBytes(_key);
        Check("file does not contain the key as text",
            !Encoding.UTF8.GetString(onDisk).Contains(_key, StringComparison.Ordinal));
        Check("file does not contain the key as bytes", !ContainsBytes(onDisk, keyBytes));

        File.WriteAllBytes(path, new byte[] { 1, 2, 3, 4 });
        Check("a damaged file loads as null instead of throwing", store.Load() is null);

        store.Delete();
        Check("Delete removes the file", !store.Exists);
    }

    private static void TestSettingsStore(string temp)
    {
        Section("ApiSettingsStore (settings.json)");
        string path = Path.Combine(temp, "settings.json");
        var store = new ApiSettingsStore(path);

        Check("missing file loads the built-in defaults",
            store.Load().BaseUrl.Length > 0 && store.Load().Model.Length > 0);

        var config = new ApiConfig
        {
            BaseUrl = "https://generativelanguage.googleapis.com/v1beta/openai",
            Model = "gemini-2.0-flash",
        };
        store.Save(config);
        Check("URL and model round-trip",
            store.Load().BaseUrl == config.BaseUrl && store.Load().Model == config.Model);
        string onDisk = File.ReadAllText(path);
        Check("settings file holds no key", !onDisk.Contains("sk-", StringComparison.Ordinal) && !onDisk.Contains(_key, StringComparison.Ordinal));

        File.WriteAllText(path, "{ this is not json");
        Check("corrupt file loads defaults instead of throwing", store.Load().BaseUrl.Length > 0);

        File.WriteAllText(path, "{\"BaseUrl\":\"not a url\",\"Model\":\"\"}");
        Check("invalid saved URL falls back to defaults",
            store.Load().BaseUrl.StartsWith("https://", StringComparison.Ordinal));

        bool rejected = false;
        try
        {
            store.Save(new ApiConfig { BaseUrl = "ftp://example.com", Model = "m" });
        }
        catch (ArgumentException)
        {
            rejected = true;
        }

        Check("Save refuses an invalid config", rejected);
    }

    private static void TestValidation()
    {
        Section("ApiConfig validation and presets");
        Check("rejects a relative URL", !new ApiConfig { BaseUrl = "api.example.com/v1", Model = "m" }.TryValidate(out _));
        Check("rejects an empty model", !new ApiConfig { BaseUrl = "https://api.example.com/v1", Model = "  " }.TryValidate(out _));
        Check("rejects a URL with a query", !new ApiConfig { BaseUrl = "https://api.example.com/v1?x=1", Model = "m" }.TryValidate(out _));
        Check("accepts a clean https URL", new ApiConfig { BaseUrl = "https://api.example.com/v1/", Model = "m" }.TryValidate(out _));

        var local = new ApiConfig { BaseUrl = "http://localhost:1234/v1", Model = "local-model" };
        Check("loopback counts as local (no key needed)", local.IsLocal);
        Check("trailing slash does not double up", local.ChatCompletionsUrl == "http://localhost:1234/v1/chat/completions");
        Check("Describe names model and host", local.Describe() == "local-model @ localhost");

        ApiPreset match = ApiPresets.Match("https://api.groq.com/openai/v1", "llama-3.3-70b-versatile");
        Check("preset match finds the provider", match.Name.StartsWith("Groq", StringComparison.Ordinal));
        Check("unknown values fall back to Custom", ApiPresets.Match("https://x.example/v1", "nope").Name == ApiPresets.CustomName);
    }

    private static void TestAttachments(string temp)
    {
        Section("Attachments: limits, images, documents");
        Check("per-file limit is 15 MB", AttachmentLoader.MaxFileBytes == 15L * 1024 * 1024);
        Check("per-message limit is 15 files", AttachmentLoader.MaxFilesPerMessage == 15);

        // Plain text / markdown / code documents.
        string txtPath = Path.Combine(temp, "notes.txt");
        File.WriteAllText(txtPath, "Hello document\r\nSecond line");
        ChatAttachment txt = AttachmentLoader.Load(txtPath);
        Check("TXT loads as a document with its text",
            txt.Kind == AttachmentKind.Document && txt.MediaType == "text/plain"
            && txt.DocumentText == "Hello document\nSecond line" && txt.SizeBytes > 0);

        string mdPath = Path.Combine(temp, "guide.md");
        File.WriteAllText(mdPath, "# Title\nbody");
        Check("Markdown is accepted as a document", AttachmentLoader.Load(mdPath).DocumentText!.Contains("Title"));

        // Images are validated by their content.
        byte[] png = { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 1, 2, 3, 4 };
        string pngPath = Path.Combine(temp, "photo.png");
        File.WriteAllBytes(pngPath, png);
        ChatAttachment image = AttachmentLoader.Load(pngPath);
        Check("PNG loads as an image with bytes and MIME",
            image.Kind == AttachmentKind.Image && image.MediaType == "image/png"
            && image.ImageBytes != null && image.ImageBytes.SequenceEqual(png) && image.DocumentText is null);

        byte[] jpeg = { 0xFF, 0xD8, 0xFF, 0xE0, 0, 0 };
        Check("JPEG magic is detected", AttachmentLoader.DetectImageMime(jpeg) == "image/jpeg");

        string fakePng = Path.Combine(temp, "fake.png");
        File.WriteAllText(fakePng, "this is not an image");
        Check("a .png whose content is not a PNG is refused", ThrowsAttachment(() => AttachmentLoader.Load(fakePng)));

        string exePath = Path.Combine(temp, "program.exe");
        File.WriteAllBytes(exePath, new byte[] { 0x4D, 0x5A, 1, 2, 3 });
        Check("an unsupported extension is refused", ThrowsAttachment(() => AttachmentLoader.Load(exePath)));

        // Oversized file: just over 15 MB.
        string bigPath = Path.Combine(temp, "big.txt");
        using (var fs = new FileStream(bigPath, FileMode.CreateNew, FileAccess.Write))
        {
            fs.SetLength(AttachmentLoader.MaxFileBytes + 1);
        }

        string bigMessage = ThrowsAttachmentMessage(() => AttachmentLoader.Load(bigPath));
        Check("a file over 15 MB is refused with a 15 MB message", bigMessage.Contains("15 MB", StringComparison.Ordinal));

        byte[] atLimit = png[..8];
        string atLimitPath = Path.Combine(temp, "edge.png");
        File.WriteAllBytes(atLimitPath, atLimit);
        Check("a small valid image at normal size loads", AttachmentLoader.Load(atLimitPath).Kind == AttachmentKind.Image);

        // DOCX: build a minimal valid archive with two paragraphs and a tab.
        string docxPath = Path.Combine(temp, "report.docx");
        WriteMinimalDocx(docxPath, "First paragraph", "Second\tparagraph");
        ChatAttachment docx = AttachmentLoader.Load(docxPath);
        Check("DOCX extracts paragraph text",
            docx.Kind == AttachmentKind.Document && docx.MediaType.Contains("wordprocessingml")
            && docx.DocumentText!.Contains("First paragraph")
            && docx.DocumentText.Contains("Second\tparagraph"));

        // PDF: build a minimal single-page PDF and let PdfPig read it.
        string pdfPath = Path.Combine(temp, "sample.pdf");
        File.WriteAllBytes(pdfPath, BuildMinimalPdf("Hello PDF document"));
        ChatAttachment pdf = AttachmentLoader.Load(pdfPath);
        Check("PDF extracts its text",
            pdf.Kind == AttachmentKind.Document && pdf.MediaType == "application/pdf"
            && pdf.DocumentText!.Contains("Hello PDF document", StringComparison.Ordinal));

        // RTF.
        string rtfPath = Path.Combine(temp, "letter.rtf");
        File.WriteAllText(rtfPath, @"{\rtf1\ansi Hello \b bold\b0\par Second line}");
        ChatAttachment rtf = AttachmentLoader.Load(rtfPath);
        Check("RTF extracts readable text",
            rtf.DocumentText!.Contains("Hello") && rtf.DocumentText.Contains("Second line")
            && !rtf.DocumentText.Contains(@"\rtf", StringComparison.Ordinal));

        // Truncation of very long documents.
        string longPath = Path.Combine(temp, "long.txt");
        File.WriteAllText(longPath, new string('a', AttachmentLoader.MaxDocumentChars + 5000));
        ChatAttachment longDoc = AttachmentLoader.Load(longPath);
        Check("very long documents are truncated and flagged",
            longDoc.WasTruncated && longDoc.DocumentText!.Length < AttachmentLoader.MaxDocumentChars + 200);

        // Total budget across several documents.
        var many = new List<ChatAttachment>();
        for (int i = 0; i < 3; i++)
        {
            many.Add(new ChatAttachment
            {
                FileName = $"d{i}.txt",
                Kind = AttachmentKind.Document,
                MediaType = "text/plain",
                DocumentText = new string((char)('a' + i), AttachmentLoader.MaxDocumentChars),
            });
        }

        IReadOnlyList<ChatAttachment> fitted = AttachmentLoader.ApplyTotalBudget(many);
        int totalText = fitted.Where(a => a.DocumentText != null).Sum(a => a.DocumentText!.Length);
        Check("total document text across a message is bounded", fitted.Count == 3 && totalText <= AttachmentLoader.MaxTotalDocumentChars + 200);
    }

    private static async Task TestAttachmentsInRequestAsync()
    {
        Section("Chat request with image + document attachments");
        string body = string.Empty;
        using var server = new MockServer(async (context, _, ct) =>
        {
            using var reader = new StreamReader(context.Request.InputStream, Encoding.UTF8);
            body = await reader.ReadToEndAsync(ct).ConfigureAwait(false);
            await Sse(context, Token("OK"), ct).ConfigureAwait(false);
            await Raw(context, "data: [DONE]\n\n", ct).ConfigureAwait(false);
        });

        byte[] png = { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 9, 8, 7, 6 };
        var attachments = new List<ChatAttachment>
        {
            new()
            {
                FileName = "photo.png",
                Kind = AttachmentKind.Image,
                MediaType = "image/png",
                SizeBytes = png.Length,
                ImageBytes = png,
            },
            new()
            {
                FileName = "notes.txt",
                Kind = AttachmentKind.Document,
                MediaType = "text/plain",
                SizeBytes = 42,
                DocumentText = "secret document text",
            },
        };

        var client = NewClient(server.BaseUrl);
        var reply = new StringBuilder();
        await foreach (string token in client.StreamAsync("summarize these", attachments, CancellationToken.None))
        {
            reply.Append(token);
        }

        Check("stream still delivers the reply", reply.ToString() == "OK" && server.Requests == 1);

        using JsonDocument document = JsonDocument.Parse(body);
        JsonElement content = document.RootElement.GetProperty("messages")[0].GetProperty("content");
        Check("content with attachments is an array of parts", content.ValueKind == JsonValueKind.Array);

        var parts = content.EnumerateArray().ToList();
        bool hasTextPart = parts.Any(p =>
            p.GetProperty("type").GetString() == "text"
            && p.GetProperty("text").GetString() == "summarize these");
        Check("prompt is sent as a text part", hasTextPart);

        string? docPart = parts
            .Where(p => p.GetProperty("type").GetString() == "text")
            .Select(p => p.GetProperty("text").GetString())
            .FirstOrDefault(t => t != null && t.Contains("notes.txt", StringComparison.Ordinal));
        Check("document text is sent with its file name",
            docPart != null && docPart.Contains("secret document text", StringComparison.Ordinal));

        JsonElement? imagePart = parts
            .Where(p => p.GetProperty("type").GetString() == "image_url")
            .Select(p => (JsonElement?)p)
            .FirstOrDefault();
        string? url = imagePart?.GetProperty("image_url").GetProperty("url").GetString();
        Check("image is sent as a PNG data URL", url != null && url.StartsWith("data:image/png;base64,", StringComparison.Ordinal));
        if (url != null)
        {
            byte[] decoded = Convert.FromBase64String(url[(url.IndexOf(',') + 1)..]);
            Check("data URL carries the original image bytes", decoded.SequenceEqual(png));
        }

        Check("attachments are not serialized into the prompt string",
            !body.Contains("\"content\":\"summarize these\"", StringComparison.Ordinal));
    }

    private static bool ThrowsAttachment(Action action) => ThrowsAttachmentMessage(action).Length > 0;

    private static string ThrowsAttachmentMessage(Action action)
    {
        try
        {
            action();
            return string.Empty;
        }
        catch (AttachmentException ex)
        {
            return ex.Message;
        }
    }

    private static void WriteMinimalDocx(string path, params string[] paragraphs)
    {
        using var stream = new FileStream(path, FileMode.Create, FileAccess.Write);
        using var archive = new ZipArchive(stream, ZipArchiveMode.Create);
        ZipArchiveEntry entry = archive.CreateEntry("word/document.xml");
        using StreamWriter writer = new(entry.Open(), new UTF8Encoding(false));
        var body = new StringBuilder();
        foreach (string paragraph in paragraphs)
        {
            body.Append("<w:p><w:r>");
            foreach (string piece in paragraph.Split('\t'))
            {
                body.Append("<w:t xml:space=\"preserve\">")
                    .Append(System.Security.SecurityElement.Escape(piece))
                    .Append("</w:t><w:tab/>");
            }

            // Remove the trailing tab added after the last piece.
            body.Length -= "<w:tab/>".Length;
            body.Append("</w:r></w:p>");
        }

        writer.Write(
            "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>" +
            "<w:document xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\">" +
            "<w:body>" + body + "</w:body></w:document>");
    }

    private static byte[] BuildMinimalPdf(string text)
    {
        string escaped = text.Replace("\\", "\\\\").Replace("(", "\\(").Replace(")", "\\)");
        string stream = $"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET";
        var objects = new[]
        {
            "<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            $"<< /Length {Encoding.ASCII.GetByteCount(stream)} >>\nstream\n{stream}\nendstream",
        };

        var pdf = new StringBuilder("%PDF-1.4\n");
        var offsets = new List<int>();
        for (int i = 0; i < objects.Length; i++)
        {
            offsets.Add(Encoding.ASCII.GetByteCount(pdf.ToString()));
            pdf.Append(i + 1).Append(" 0 obj\n").Append(objects[i]).Append("\nendobj\n");
        }

        int xrefOffset = Encoding.ASCII.GetByteCount(pdf.ToString());
        pdf.Append("xref\n0 ").Append(objects.Length + 1).Append('\n');
        pdf.Append("0000000000 65535 f \n");
        foreach (int offset in offsets)
        {
            pdf.Append(offset.ToString("D10")).Append(" 00000 n \n");
        }

        pdf.Append("trailer\n<< /Size ").Append(objects.Length + 1).Append(" /Root 1 0 R >>\nstartxref\n")
            .Append(xrefOffset).Append("\n%%EOF\n");
        return Encoding.ASCII.GetBytes(pdf.ToString());
    }

    private static async Task TestKeylessAsync()
    {
        Section("Keyless request (local server)");
        string auth = "sent";
        using var server = new MockServer(async (context, _, ct) =>
        {
            auth = context.Request.Headers["Authorization"] ?? string.Empty;
            await Sse(context, Token("OK"), ct).ConfigureAwait(false);
            await Raw(context, "data: [DONE]\n\n", ct).ConfigureAwait(false);
        });

        var client = NewClient(server.BaseUrl, withKey: false);
        var text = new StringBuilder();
        await foreach (string token in client.StreamAsync("hello", CancellationToken.None))
        {
            text.Append(token);
        }

        Check("stream works with no stored key", text.ToString() == "OK");
        Check("no Authorization header is sent", auth.Length == 0);
    }

    private static async Task TestStreamAsync()
    {
        Section("ChatClient streaming");
        string body = string.Empty;
        string auth = string.Empty;
        string accept = string.Empty;

        using var server = new MockServer(async (context, _, ct) =>
        {
            using var reader = new StreamReader(context.Request.InputStream, Encoding.UTF8);
            body = await reader.ReadToEndAsync(ct).ConfigureAwait(false);
            auth = context.Request.Headers["Authorization"] ?? string.Empty;
            accept = context.Request.Headers["Accept"] ?? string.Empty;

            await Sse(context, Token("Hel"), ct).ConfigureAwait(false);
            await Sse(context, "{\"choices\":[{\"delta\":{\"role\":\"assistant\"}}]}", ct).ConfigureAwait(false);
            await Sse(context, "this is not json", ct).ConfigureAwait(false);
            await Sse(context, "{}", ct).ConfigureAwait(false);
            await Raw(context, "data: [DONE]\n\n", ct).ConfigureAwait(false);
        });

        var client = NewClient(server.BaseUrl);
        var text = new StringBuilder();
        await foreach (string token in client.StreamAsync("hello", CancellationToken.None))
        {
            text.Append(token);
        }

        Check("request body says stream:true", body.Contains("\"stream\":true", StringComparison.Ordinal));
        Check("request body carries the model", body.Contains("\"model\":\"mock-model\"", StringComparison.Ordinal));
        Check("request body carries the prompt", body.Contains("\"content\":\"hello\"", StringComparison.Ordinal));
        Check("Authorization is Bearer <key>", auth == "Bearer " + _key);
        Check("Accept asks for SSE", accept.Contains("text/event-stream", StringComparison.Ordinal));
        Check("malformed frames are skipped and [DONE] stops the stream", text.ToString() == "Hel");
        Check("one HTTP request", server.Requests == 1);
    }

    private static async Task TestSessionHeadersAsync()
    {
        Section("Client identification headers (OpenCode Go)");
        var agents = new List<string>();
        var sessions = new List<string>();
        using var server = new MockServer(async (context, _, ct) =>
        {
            agents.Add(context.Request.Headers["User-Agent"] ?? string.Empty);
            sessions.Add(context.Request.Headers["x-opencode-session"] ?? string.Empty);
            await Sse(context, Token("OK"), ct).ConfigureAwait(false);
            await Raw(context, "data: [DONE]\n\n", ct).ConfigureAwait(false);
        });

        const string sessionId = "spencetron-test-session";
        var client = NewClient(server.BaseUrl, sessionId: sessionId);
        for (int turn = 0; turn < 2; turn++)
        {
            await foreach (string _ in client.StreamAsync("hello", CancellationToken.None))
            {
            }
        }

        Check("User-Agent identifies the app, not a generic SDK",
            agents.Count == 2 && agents.TrueForAll(a => a.StartsWith("IntersoenceSpencetron/", StringComparison.Ordinal)));
        Check("x-opencode-session is sent on every request",
            sessions.Count == 2 && sessions.TrueForAll(s => s == sessionId));
        Check("SessionId is exposed for reuse across turns", client.SessionId == sessionId);
        Check("a generated session id is never empty",
            NewClient(server.BaseUrl).SessionId.StartsWith("spencetron-", StringComparison.Ordinal));
    }

    private static async Task TestRetryAfterAsync()
    {
        Section("Retry: 429 + Retry-After");
        using var server = new MockServer(async (context, index, ct) =>
        {
            if (index == 1)
            {
                context.Response.StatusCode = 429;
                context.Response.Headers["Retry-After"] = "1";
                await Raw(context, "{\"error\":\"slow down\"}", ct).ConfigureAwait(false);
                return;
            }

            await Sse(context, Token("OK"), ct).ConfigureAwait(false);
            await Raw(context, "data: [DONE]\n\n", ct).ConfigureAwait(false);
        });

        var client = NewClient(server.BaseUrl);
        var watch = Stopwatch.StartNew();
        var text = new StringBuilder();
        await foreach (string token in client.StreamAsync("hello", CancellationToken.None))
        {
            text.Append(token);
        }

        watch.Stop();
        Check("retried once and got the token", text.ToString() == "OK" && server.Requests == 2);
        Check("honoured Retry-After: 1s", watch.Elapsed >= TimeSpan.FromMilliseconds(900));
    }

    private static async Task TestBackoffAsync()
    {
        Section("Retry: 500 without Retry-After (1s backoff)");
        using var server = new MockServer(async (context, index, ct) =>
        {
            if (index == 1)
            {
                context.Response.StatusCode = 500;
                await Raw(context, "{\"error\":\"boom\"}", ct).ConfigureAwait(false);
                return;
            }

            await Sse(context, Token("OK"), ct).ConfigureAwait(false);
            await Raw(context, "data: [DONE]\n\n", ct).ConfigureAwait(false);
        });

        var client = NewClient(server.BaseUrl);
        var watch = Stopwatch.StartNew();
        var text = new StringBuilder();
        await foreach (string token in client.StreamAsync("hello", CancellationToken.None))
        {
            text.Append(token);
        }

        watch.Stop();
        Check("retried a 500 and got the token", text.ToString() == "OK" && server.Requests == 2);
        Check("waited about one second", watch.Elapsed >= TimeSpan.FromMilliseconds(900));
    }

    private static async Task TestGiveUpAsync()
    {
        Section("Retry: gives up after 3 attempts");
        using var server = new MockServer(async (context, _, ct) =>
        {
            context.Response.StatusCode = 503;
            await Raw(context, "{\"error\":\"unavailable\"}", ct).ConfigureAwait(false);
        });

        var client = NewClient(server.BaseUrl);
        bool threw = false;
        string message = string.Empty;
        try
        {
            await foreach (string _ in client.StreamAsync("hello", CancellationToken.None))
            {
            }
        }
        catch (HttpRequestException ex)
        {
            threw = true;
            message = ex.Message;
        }

        Check("throws HttpRequestException after 3 attempts", threw && server.Requests == 3);
        Check("error mentions the status", message.Contains("503", StringComparison.Ordinal));
    }

    private static async Task TestCancelAsync()
    {
        Section("Cancellation mid-stream");
        using var cts = new CancellationTokenSource();
        using var server = new MockServer(async (context, _, ct) =>
        {
            for (int i = 0; i < 100 && !ct.IsCancellationRequested; i++)
            {
                await Sse(context, Token("t" + i), ct).ConfigureAwait(false);
                await Task.Delay(50, ct).ConfigureAwait(false);
            }
        });

        var client = NewClient(server.BaseUrl);
        var tokens = new List<string>();
        bool cancelled = false;
        var watch = Stopwatch.StartNew();

        try
        {
            await foreach (string token in client.StreamAsync("hello", cts.Token))
            {
                tokens.Add(token);
                if (tokens.Count == 2)
                {
                    cts.Cancel();
                }
            }
        }
        catch (OperationCanceledException)
        {
            cancelled = true;
        }

        watch.Stop();
        Check("cancellation surfaces as OperationCanceledException", cancelled);
        Check("stopped right after the second token", tokens.Count == 2);
        Check("stopped promptly (< 2 s)", watch.Elapsed < TimeSpan.FromSeconds(2));
    }

    private static ChatClient NewClient(string baseUrl, bool withKey = true, string? sessionId = null)
    {
        string path = Path.Combine(Path.GetTempPath(), "spencetron-chat-smoke-key.bin");
        var store = new ApiKeyStore(path);
        if (withKey)
        {
            store.Save(_key);
        }
        else if (store.Exists)
        {
            store.Delete();
        }

        return new ChatClient(new HttpClient { Timeout = Timeout.InfiniteTimeSpan },
            new ApiConfig { BaseUrl = baseUrl, Model = "mock-model" },
            store,
            sessionId);
    }

    private static string Token(string text) =>
        "{\"choices\":[{\"index\":0,\"delta\":{\"content\":" +
        System.Text.Json.JsonSerializer.Serialize(text) + "}}]}";

    private static async Task Sse(HttpListenerContext context, string payload, CancellationToken ct)
    {
        await Raw(context, "data: " + payload + "\n\n", ct).ConfigureAwait(false);
    }

    private static async Task Raw(HttpListenerContext context, string text, CancellationToken ct)
    {
        byte[] bytes = Encoding.UTF8.GetBytes(text);
        await context.Response.OutputStream.WriteAsync(bytes, ct).ConfigureAwait(false);
        await context.Response.OutputStream.FlushAsync(ct).ConfigureAwait(false);
    }

    private static bool ContainsBytes(byte[] haystack, byte[] needle)
    {
        if (needle.Length == 0 || haystack.Length < needle.Length)
        {
            return false;
        }

        for (int i = 0; i <= haystack.Length - needle.Length; i++)
        {
            int j = 0;
            while (j < needle.Length && haystack[i + j] == needle[j])
            {
                j++;
            }

            if (j == needle.Length)
            {
                return true;
            }
        }

        return false;
    }

    private static void Section(string name) => Console.WriteLine($"\n== {name}");

    private static void Check(string name, bool ok)
    {
        _checks++;
        if (!ok)
        {
            _failures++;
        }

        Console.WriteLine((ok ? "PASS  " : "FAIL  ") + name);
    }

    /// <summary>A tiny HTTP server that speaks SSE so the client can be tested without a provider.</summary>
    private sealed class MockServer : IDisposable
    {
        private readonly HttpListener _listener = new();
        private readonly CancellationTokenSource _stop = new();
        private int _requests;

        public MockServer(Func<HttpListenerContext, int, CancellationToken, Task> handler)
        {
            int port = FreePort();
            BaseUrl = $"http://localhost:{port}/v1";
            _listener.Prefixes.Add($"http://localhost:{port}/");
            _listener.Start();
            _ = AcceptLoopAsync(handler);
        }

        public string BaseUrl { get; }

        public int Requests => Volatile.Read(ref _requests);

        public void Dispose()
        {
            _stop.Cancel();
            try
            {
                _listener.Stop();
                _listener.Close();
            }
            catch (ObjectDisposedException)
            {
                // Already closed.
            }

            _stop.Dispose();
        }

        private async Task AcceptLoopAsync(Func<HttpListenerContext, int, CancellationToken, Task> handler)
        {
            while (!_stop.IsCancellationRequested)
            {
                HttpListenerContext context;
                try
                {
                    context = await _listener.GetContextAsync().ConfigureAwait(false);
                }
                catch (Exception ex) when (ex is HttpListenerException or ObjectDisposedException or InvalidOperationException)
                {
                    return;
                }

                int index = Interlocked.Increment(ref _requests);
                _ = Task.Run(async () =>
                {
                    try
                    {
                        context.Response.ContentType = "text/event-stream";
                        context.Response.SendChunked = true;
                        await handler(context, index, _stop.Token).ConfigureAwait(false);
                    }
                    catch (Exception ex) when (ex is IOException or HttpListenerException or OperationCanceledException or ObjectDisposedException)
                    {
                        // The client hung up (cancel test) or the server is shutting down.
                    }
                    finally
                    {
                        try
                        {
                            context.Response.Close();
                        }
                        catch (Exception ex) when (ex is ObjectDisposedException or HttpListenerException)
                        {
                            // Nothing to close.
                        }
                    }
                });
            }
        }

        private static int FreePort()
        {
            var probe = new TcpListener(IPAddress.Loopback, 0);
            probe.Start();
            int port = ((IPEndPoint)probe.LocalEndpoint).Port;
            probe.Stop();
            return port;
        }
    }
}
