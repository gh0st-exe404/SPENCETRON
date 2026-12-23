using System;
using System.Collections.Generic;
using System.Linq;

namespace SpencetronChat.Services;

/// <summary>One entry of the provider dropdown: a name plus the two values it fills in.</summary>
public sealed record ApiPreset(string Name, string BaseUrl, string Model, bool NeedsKey, string Hint);

/// <summary>
/// Known OpenAI-compatible endpoints. The list only fills the form; every field stays editable,
/// so a provider that is not listed still works through the Custom entry.
/// </summary>
public static class ApiPresets
{
    public const string CustomName = "Custom";

    public static IReadOnlyList<ApiPreset> All { get; } = new ApiPreset[]
    {
        new("Groq (free tier)",
            "https://api.groq.com/openai/v1",
            "llama-3.3-70b-versatile",
            NeedsKey: true,
            "Key from console.groq.com, starts with gsk_"),

        new("Google Gemini (free tier)",
            "https://generativelanguage.googleapis.com/v1beta/openai",
            "gemini-2.0-flash",
            NeedsKey: true,
            "Key from aistudio.google.com, starts with AIza"),

        new("OpenRouter",
            "https://openrouter.ai/api/v1",
            "openrouter/auto",
            NeedsKey: true,
            "Key from openrouter.ai/keys, starts with sk-or-"),

        new("Cerebras",
            "https://api.cerebras.ai/v1",
            "llama3.3-70b",
            NeedsKey: true,
            "Key from cloud.cerebras.ai"),

        new("OpenCode Go",
            "https://opencode.ai/inference/go/v1",
            "glm-5.4",
            NeedsKey: true,
            "Key from opencode.ai/console, starts with oc_sk_"),

        new("Local server (Ollama / LM Studio / llama.cpp)",
            "http://localhost:1234/v1",
            "local-model",
            NeedsKey: false,
            "No key needed. Use the model name your local server reports."),

        new(CustomName,
            "",
            "",
            NeedsKey: false,
            "Any OpenAI-compatible endpoint. Set the URL, the model and (if required) a key."),
    };

    /// <summary>The entry whose URL and model match, otherwise <see cref="CustomName"/>.</summary>
    public static ApiPreset Match(string baseUrl, string model) =>
        All.FirstOrDefault(p =>
            p.Name != CustomName
            && string.Equals(p.BaseUrl, baseUrl.Trim(), StringComparison.OrdinalIgnoreCase)
            && string.Equals(p.Model, model.Trim(), StringComparison.OrdinalIgnoreCase))
        ?? All[^1];
}
