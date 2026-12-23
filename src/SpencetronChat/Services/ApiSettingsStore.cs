using System;
using System.IO;
using System.Text.Json;

namespace SpencetronChat.Services;

/// <summary>
/// Keeps the chosen base URL and model in <c>%APPDATA%\Spencetron\settings.json</c>.
/// The API key is never stored here; it lives encrypted in <see cref="ApiKeyStore"/>.
/// </summary>
public sealed class ApiSettingsStore
{
    private static readonly JsonSerializerOptions Options = new()
    {
        WriteIndented = true,
        PropertyNameCaseInsensitive = true,
    };

    private readonly string _path;

    /// <summary>Uses <c>%APPDATA%\Spencetron\settings.json</c> unless another path is given (tests).</summary>
    public ApiSettingsStore(string? path = null)
    {
        _path = string.IsNullOrWhiteSpace(path) ? DefaultPath() : path;
    }

    public string FilePath => _path;

    public static string DefaultPath() => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
        "Spencetron",
        "settings.json");

    /// <summary>
    /// The saved endpoint, or the built-in defaults when the file is missing, unreadable,
    /// corrupt, or does not validate. Never throws because of a bad file.
    /// </summary>
    public ApiConfig Load()
    {
        var fallback = new ApiConfig();
        if (!File.Exists(_path))
        {
            return fallback;
        }

        try
        {
            SettingsFile? saved = JsonSerializer.Deserialize<SettingsFile>(File.ReadAllText(_path), Options);
            if (saved is null)
            {
                return fallback;
            }

            var config = new ApiConfig
            {
                BaseUrl = string.IsNullOrWhiteSpace(saved.BaseUrl) ? fallback.BaseUrl : saved.BaseUrl.Trim(),
                Model = string.IsNullOrWhiteSpace(saved.Model) ? fallback.Model : saved.Model.Trim(),
            };
            return config.TryValidate(out _) ? config : fallback;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        {
            return fallback;
        }
    }

    /// <exception cref="ArgumentException">The config does not validate.</exception>
    public void Save(ApiConfig config)
    {
        ArgumentNullException.ThrowIfNull(config);
        if (!config.TryValidate(out string error))
        {
            throw new ArgumentException(error, nameof(config));
        }

        string? directory = Path.GetDirectoryName(_path);
        if (!string.IsNullOrEmpty(directory))
        {
            Directory.CreateDirectory(directory);
        }

        var file = new SettingsFile { BaseUrl = config.BaseUrl.Trim(), Model = config.Model.Trim() };
        File.WriteAllText(_path, JsonSerializer.Serialize(file, Options));
    }

    public void Delete()
    {
        if (File.Exists(_path))
        {
            File.Delete(_path);
        }
    }

    /// <summary>Shape of the file on disk. Deliberately holds no key.</summary>
    private sealed class SettingsFile
    {
        public string? BaseUrl { get; set; }

        public string? Model { get; set; }
    }
}
