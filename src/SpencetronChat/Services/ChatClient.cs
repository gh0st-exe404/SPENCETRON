using System.IO;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;

namespace SpencetronChat.Services;

/// <summary>
/// Streams tokens from an OpenAI-compatible chat endpoint (Groq, OpenRouter, Cerebras, ...).
/// The <see cref="HttpClient"/> and the key store are injected so the client holds no state a
/// caller cannot replace.
/// </summary>
public sealed class ChatClient
{
    /// <summary>1 s, 2 s, 4 s — used when the server sends no usable Retry-After.</summary>
    private static readonly TimeSpan[] Backoff =
    {
        TimeSpan.FromSeconds(1),
        TimeSpan.FromSeconds(2),
        TimeSpan.FromSeconds(4),
    };

    private const int MaxAttempts = 3;

    /// <summary>How the app names itself to providers (OpenCode Go asks clients not to look like generic SDKs).</summary>
    public const string UserAgent = "IntersoenceSpencetron/1.0";

    private readonly HttpClient _http;
    private readonly ApiConfig _config;
    private readonly ApiKeyStore _keys;
    private readonly string _sessionId;

    /// <param name="sessionId">
    /// Stable id for the conversation, sent as <c>x-opencode-session</c>. OpenCode Go routes and
    /// caches per session and rejects requests without it; other providers ignore the header.
    /// A fresh id is generated when omitted.
    /// </param>
    public ChatClient(HttpClient http, ApiConfig config, ApiKeyStore keys, string? sessionId = null)
    {
        _http = http ?? throw new ArgumentNullException(nameof(http));
        _config = config ?? throw new ArgumentNullException(nameof(config));
        _keys = keys ?? throw new ArgumentNullException(nameof(keys));
        _sessionId = string.IsNullOrWhiteSpace(sessionId)
            ? "spencetron-" + Guid.NewGuid().ToString("N")
            : sessionId.Trim();
    }

    /// <summary>The conversation id sent to the endpoint.</summary>
    public string SessionId => _sessionId;

    /// <summary>
    /// Sends <paramref name="prompt"/> and yields the reply text as it arrives. Retries a 429 or a
    /// 5xx up to three attempts in total, before the first token is yielded.
    /// </summary>
    /// <remarks>
    /// The key is optional: when none is stored (or the user deliberately keeps one for a local
    /// server), the request is sent without an Authorization header, which is what Ollama,
    /// LM Studio and llama.cpp expect.
    /// </remarks>
    /// <exception cref="HttpRequestException">The endpoint refused the request.</exception>
    /// <exception cref="OperationCanceledException"><paramref name="ct"/> was cancelled.</exception>
    public IAsyncEnumerable<string> StreamAsync(string prompt, CancellationToken ct) =>
        StreamAsync(prompt, attachments: null, ct);

    /// <summary>
    /// Sends <paramref name="prompt"/> together with optional attachments and yields the reply
    /// text as it arrives. Images go as <c>image_url</c> data URLs (vision models); documents go
    /// as their extracted text, so any text model can read them.
    /// </summary>
    public async IAsyncEnumerable<string> StreamAsync(
        string prompt,
        IReadOnlyList<ChatAttachment>? attachments,
        [EnumeratorCancellation] CancellationToken ct)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(prompt);

        string? apiKey = _keys.Load();
        IReadOnlyList<ChatAttachment>? prepared = attachments is { Count: > 0 }
            ? AttachmentLoader.ApplyTotalBudget(attachments)
            : null;

        using HttpResponseMessage response = await SendWithRetryAsync(prompt, prepared, apiKey, ct).ConfigureAwait(false);

        await using Stream stream = await response.Content.ReadAsStreamAsync(ct).ConfigureAwait(false);
        using var reader = new StreamReader(stream, Encoding.UTF8);

        while (true)
        {
            ct.ThrowIfCancellationRequested();

            string? line = await reader.ReadLineAsync(ct).ConfigureAwait(false);
            if (line is null)
            {
                yield break;
            }

            string trimmed = line.TrimStart();
            if (trimmed.Length == 0 || !trimmed.StartsWith("data:", StringComparison.Ordinal))
            {
                continue;
            }

            string payload = trimmed.AsSpan(5).Trim().ToString();
            if (payload.Length == 0)
            {
                continue;
            }

            if (string.Equals(payload, "[DONE]", StringComparison.Ordinal))
            {
                yield break;
            }

            if (TryReadToken(payload, out string? token) && token is not null)
            {
                yield return token;
            }
        }
    }

    private HttpRequestMessage CreateRequest(
        string prompt,
        IReadOnlyList<ChatAttachment>? attachments,
        string? apiKey)
    {
        object content;
        if (attachments is null || attachments.Count == 0)
        {
            // Plain string content: the shape every OpenAI-compatible endpoint accepts.
            content = prompt;
        }
        else
        {
            var parts = new List<object> { new { type = "text", text = prompt } };

            // Documents first, as extracted text: works with models that have no vision/file input.
            foreach (ChatAttachment document in attachments)
            {
                if (document.Kind == AttachmentKind.Document
                    && !string.IsNullOrWhiteSpace(document.DocumentText))
                {
                    string header = $"--- Attached document: {document.FileName} ({document.MediaType}, {document.SizeText}) ---";
                    parts.Add(new
                    {
                        type = "text",
                        text = $"{header}\n{document.DocumentText}\n--- End of document: {document.FileName} ---",
                    });
                }
            }

            // Then images as data URLs (OpenAI vision format, also understood by OpenRouter,
            // Groq vision models, Gemini's OpenAI-compatible endpoint, Ollama, etc.).
            foreach (ChatAttachment image in attachments)
            {
                if (image.Kind == AttachmentKind.Image && image.ImageBytes is { Length: > 0 })
                {
                    string dataUrl = $"data:{image.MediaType};base64,{Convert.ToBase64String(image.ImageBytes)}";
                    parts.Add(new
                    {
                        type = "image_url",
                        image_url = new { url = dataUrl },
                    });
                }
            }

            content = parts;
        }

        var body = new
        {
            model = _config.Model,
            messages = new[] { new { role = "user", content } },
            stream = true,
        };

        var request = new HttpRequestMessage(HttpMethod.Post, _config.ChatCompletionsUrl)
        {
            Content = new StringContent(JsonSerializer.Serialize(body), Encoding.UTF8, "application/json"),
        };

        if (!string.IsNullOrWhiteSpace(apiKey))
        {
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", apiKey);
        }

        request.Headers.Accept.Add(new MediaTypeWithQualityHeaderValue("text/event-stream"));
        request.Headers.TryAddWithoutValidation("User-Agent", UserAgent);
        request.Headers.TryAddWithoutValidation("x-opencode-session", _sessionId);
        return request;
    }

    private async Task<HttpResponseMessage> SendWithRetryAsync(
        string prompt,
        IReadOnlyList<ChatAttachment>? attachments,
        string? apiKey,
        CancellationToken ct)
    {
        for (int attempt = 0; attempt < MaxAttempts; attempt++)
        {
            ct.ThrowIfCancellationRequested();

            // A request message can be sent only once, so every attempt gets its own.
            using HttpRequestMessage request = CreateRequest(prompt, attachments, apiKey);
            HttpResponseMessage response = await _http
                .SendAsync(request, HttpCompletionOption.ResponseHeadersRead, ct)
                .ConfigureAwait(false);

            if (response.IsSuccessStatusCode)
            {
                return response;
            }

            HttpStatusCode status = response.StatusCode;
            string reason = response.ReasonPhrase ?? string.Empty;
            bool retryable = (int)status == 429 || (int)status >= 500;
            if (!retryable || attempt == MaxAttempts - 1)
            {
                string detail = await ReadErrorAsync(response, ct).ConfigureAwait(false);
                response.Dispose();
                throw new HttpRequestException(
                    $"The chat endpoint returned {(int)status} {reason}." +
                    (detail.Length > 0 ? " " + detail : string.Empty),
                    inner: null,
                    statusCode: status);
            }

            TimeSpan delay = RetryDelay(response, attempt);
            response.Dispose();
            await Task.Delay(delay, ct).ConfigureAwait(false);
        }

        // Unreachable: the loop either returns or throws.
        throw new InvalidOperationException("Retry loop ended without a response.");
    }

    private static TimeSpan RetryDelay(HttpResponseMessage response, int attempt)
    {
        RetryConditionHeaderValue? retryAfter = response.Headers.RetryAfter;
        if (retryAfter is not null)
        {
            if (retryAfter.Delta is TimeSpan delta && delta > TimeSpan.Zero)
            {
                return delta;
            }

            if (retryAfter.Date is DateTimeOffset date)
            {
                TimeSpan wait = date - DateTimeOffset.UtcNow;
                if (wait > TimeSpan.Zero)
                {
                    return wait;
                }
            }
        }

        return Backoff[Math.Min(attempt, Backoff.Length - 1)];
    }

    /// <summary>Reads a short body for the error message; never lets a read failure hide the status.</summary>
    private static async Task<string> ReadErrorAsync(HttpResponseMessage response, CancellationToken ct)
    {
        try
        {
            string body = await response.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
            body = body.Trim();
            return body.Length <= 300 ? body : body[..300] + "...";
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex) when (ex is HttpRequestException or IOException or OperationCanceledException)
        {
            return string.Empty;
        }
    }

    /// <summary>choices[0].delta.content, or false for anything else (blank, malformed, keep-alive).</summary>
    private static bool TryReadToken(string json, out string? token)
    {
        token = null;
        try
        {
            using JsonDocument document = JsonDocument.Parse(json);
            if (document.RootElement.ValueKind != JsonValueKind.Object)
            {
                return false;
            }

            if (!document.RootElement.TryGetProperty("choices", out JsonElement choices)
                || choices.ValueKind != JsonValueKind.Array
                || choices.GetArrayLength() == 0)
            {
                return false;
            }

            JsonElement first = choices[0];
            if (first.ValueKind != JsonValueKind.Object
                || !first.TryGetProperty("delta", out JsonElement delta)
                || delta.ValueKind != JsonValueKind.Object
                || !delta.TryGetProperty("content", out JsonElement content)
                || content.ValueKind != JsonValueKind.String)
            {
                return false;
            }

            string? text = content.GetString();
            if (string.IsNullOrEmpty(text))
            {
                return false;
            }

            token = text;
            return true;
        }
        catch (JsonException)
        {
            return false;
        }
    }
}
