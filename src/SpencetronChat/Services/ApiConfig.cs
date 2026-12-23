using System;

namespace SpencetronChat.Services;

/// <summary>
/// Endpoint and model for an OpenAI-compatible chat API. Both values are editable from the
/// Settings window and persisted by <see cref="ApiSettingsStore"/>, so switching providers
/// never requires a rebuild.
/// </summary>
public sealed class ApiConfig
{
    /// <summary>Root of the OpenAI-compatible API, without a trailing slash.</summary>
    public string BaseUrl { get; set; } = "https://api.groq.com/openai/v1";

    /// <summary>Model name exactly as the endpoint serves it.</summary>
    public string Model { get; set; } = "llama-3.3-70b-versatile";

    /// <summary>Full URL of the streaming chat endpoint.</summary>
    public string ChatCompletionsUrl => BaseUrl.TrimEnd('/') + "/chat/completions";

    /// <summary>True for a loopback endpoint (Ollama, LM Studio, llama.cpp), which needs no key.</summary>
    public bool IsLocal =>
        Uri.TryCreate(BaseUrl.Trim(), UriKind.Absolute, out Uri? uri) && uri.IsLoopback;

    /// <summary>Independent copy, so a running turn is not affected by a settings change.</summary>
    public ApiConfig Copy() => new() { BaseUrl = BaseUrl, Model = Model };

    /// <summary>Checks the two fields and returns a message suitable for a status label.</summary>
    public bool TryValidate(out string error)
    {
        if (string.IsNullOrWhiteSpace(BaseUrl))
        {
            error = "Enter a base URL, for example https://api.groq.com/openai/v1";
            return false;
        }

        if (!Uri.TryCreate(BaseUrl.Trim(), UriKind.Absolute, out Uri? uri)
            || (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps))
        {
            error = "The base URL must be an absolute http or https address.";
            return false;
        }

        if (!string.IsNullOrEmpty(uri.Query) || !string.IsNullOrEmpty(uri.Fragment))
        {
            error = "The base URL must not contain a query or fragment.";
            return false;
        }

        if (string.IsNullOrWhiteSpace(Model))
        {
            error = "Enter a model name, for example llama-3.3-70b-versatile";
            return false;
        }

        error = string.Empty;
        return true;
    }

    /// <summary>Short form for the status bar, e.g. "llama-3.3-70b-versatile @ api.groq.com".</summary>
    public string Describe() =>
        Uri.TryCreate(BaseUrl.Trim(), UriKind.Absolute, out Uri? uri)
            ? $"{Model.Trim()} @ {uri.Host}"
            : Model.Trim();
}
