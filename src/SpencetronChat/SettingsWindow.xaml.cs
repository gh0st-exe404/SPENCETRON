using System;
using System.IO;
using System.Net.Http;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using SpencetronChat.Services;

namespace SpencetronChat;

/// <summary>
/// Edits the API section: provider preset, base URL, model and key. The URL and model are saved
/// as JSON next to the app's data; the key goes through DPAPI. Nothing here is compiled in, so a
/// new provider never needs a rebuild.
/// </summary>
public partial class SettingsWindow : Window
{
    private const string TestPrompt = "Reply with the single word: OK";

    private readonly HttpClient _http;
    private readonly ApiConfig _config;
    private readonly ApiKeyStore _keys;
    private readonly ApiSettingsStore _settings;

    private bool _loading;

    public SettingsWindow(HttpClient http, ApiConfig config, ApiKeyStore keys, ApiSettingsStore settings)
    {
        InitializeComponent();
        _http = http ?? throw new ArgumentNullException(nameof(http));
        _config = config ?? throw new ArgumentNullException(nameof(config));
        _keys = keys ?? throw new ArgumentNullException(nameof(keys));
        _settings = settings ?? throw new ArgumentNullException(nameof(settings));

        LoadForm();
    }

    private void LoadForm()
    {
        _loading = true;
        ProviderBox.ItemsSource = ApiPresets.All;
        ProviderBox.DisplayMemberPath = nameof(ApiPreset.Name);
        ProviderBox.SelectedItem = ApiPresets.Match(_config.BaseUrl, _config.Model);
        BaseUrlBox.Text = _config.BaseUrl;
        ModelBox.Text = _config.Model;
        _loading = false;

        UpdateHint();
        ShowKeyState();
        ApiKeyBox.Focus();
    }

    private void Provider_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_loading || ProviderBox.SelectedItem is not ApiPreset preset)
        {
            return;
        }

        UpdateHint();
        if (preset.Name == ApiPresets.CustomName)
        {
            return;
        }

        BaseUrlBox.Text = preset.BaseUrl;
        ModelBox.Text = preset.Model;
        if (preset.NeedsKey)
        {
            ApiKeyBox.Focus();
        }
        else
        {
            ShowKeyState();
        }
    }

    private void UpdateHint()
    {
        KeyHintText.Text = ProviderBox.SelectedItem is ApiPreset preset ? preset.Hint : string.Empty;
    }

    private void ShowKeyState()
    {
        ApiConfig current = ReadForm();
        if (_keys.Exists)
        {
            KeyStateText.Text = "A key is stored for this Windows account. Paste a new one to replace it.";
        }
        else if (current.IsLocal)
        {
            KeyStateText.Text = "No key stored. This is a local address, so the request goes out without one.";
        }
        else
        {
            KeyStateText.Text = "No key stored yet. Paste the key you got from the provider.";
        }
    }

    private ApiConfig ReadForm() => new()
    {
        BaseUrl = BaseUrlBox.Text.Trim(),
        Model = ModelBox.Text.Trim(),
    };

    /// <summary>Validates the form, writes the key (if one was typed) and the endpoint. Returns false on error.</summary>
    private bool TryPersist()
    {
        ApiConfig form = ReadForm();
        if (!form.TryValidate(out string error))
        {
            SetStatus(error, isError: true);
            return false;
        }

        string typed = ApiKeyBox.Password.Trim();
        try
        {
            if (typed.Length > 0)
            {
                _keys.Save(typed);
            }

            _settings.Save(form);
        }
        catch (Exception ex) when (ex is ArgumentException or IOException or UnauthorizedAccessException)
        {
            SetStatus("Could not save: " + ex.Message, isError: true);
            return false;
        }

        _config.BaseUrl = form.BaseUrl;
        _config.Model = form.Model;

        if (typed.Length > 0)
        {
            ApiKeyBox.Clear();
            KeyHintText.Text = ProviderBox.SelectedItem is ApiPreset preset ? preset.Hint : string.Empty;
        }

        ShowKeyState();
        return true;
    }

    private void Save_Click(object sender, RoutedEventArgs e)
    {
        if (TryPersist())
        {
            SetStatus($"Saved. Chatting with {_config.Describe()}.");
        }
    }

    private async void Test_Click(object sender, RoutedEventArgs e)
    {
        if (!TryPersist())
        {
            return;
        }

        if (_keys.Load() is null && !_config.IsLocal)
        {
            SetStatus("No key saved. Paste the key for this endpoint first.", isError: true);
            return;
        }

        SetBusy(true);
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(30));
        var client = new ChatClient(_http, _config.Copy(), _keys);
        var reply = new StringBuilder();

        try
        {
            await foreach (string token in client.StreamAsync(TestPrompt, cts.Token))
            {
                reply.Append(token);
                if (reply.Length >= 40)
                {
                    break; // enough to prove the stream works
                }
            }

            string preview = reply.ToString().Trim();
            SetStatus(preview.Length > 0
                ? $"Saved. Connected — {_config.Model} replied: {Truncate(preview, 60)}"
                : "Saved. Connected, but the model sent no text.");
        }
        catch (OperationCanceledException)
        {
            SetStatus("Saved, but the request timed out after 30 seconds.", isError: true);
        }
        catch (Exception ex)
        {
            SetStatus("Saved, but the test failed: " + ex.Message, isError: true);
        }
        finally
        {
            SetBusy(false);
        }
    }

    private void RemoveKey_Click(object sender, RoutedEventArgs e)
    {
        if (!_keys.Exists)
        {
            SetStatus("There is no saved key to remove.", isError: true);
            return;
        }

        try
        {
            _keys.Delete();
            ShowKeyState();
            SetStatus("Key removed.");
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            SetStatus("Could not remove the key: " + ex.Message, isError: true);
        }
    }

    private void Close_Click(object sender, RoutedEventArgs e) => Close();

    private void SetBusy(bool busy)
    {
        SaveButton.IsEnabled = !busy;
        TestButton.IsEnabled = !busy;
        RemoveKeyButton.IsEnabled = !busy;
        CloseButton.IsEnabled = !busy;
        ProviderBox.IsEnabled = !busy;
        BaseUrlBox.IsEnabled = !busy;
        ModelBox.IsEnabled = !busy;
        ApiKeyBox.IsEnabled = !busy;
        TestButton.Content = busy ? "Testing..." : "_Test Connection";
    }

    private void SetStatus(string text, bool isError = false)
    {
        StatusText.Text = text;
        StatusText.Foreground = isError
            ? System.Windows.Media.Brushes.Firebrick
            : System.Windows.Media.Brushes.SteelBlue;
    }

    private static string Truncate(string value, int max) =>
        value.Length <= max ? value : value[..max] + "...";
}
