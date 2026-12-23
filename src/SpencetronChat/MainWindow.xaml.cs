using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using SpencetronChat.Services;
using Microsoft.Win32;

namespace SpencetronChat;

public partial class MainWindow : Window
{
    // One client for the whole app: connection reuse, and no timeout cutting a long stream.
    // The cancellation token, not HttpClient.Timeout, ends a stream.
    private static readonly HttpClient Http = new() { Timeout = Timeout.InfiniteTimeSpan };

    private readonly ApiKeyStore _keys = new();
    private readonly ApiSettingsStore _settings = new();

    // Files waiting to be sent with the next message (images and documents).
    private readonly ObservableCollection<AttachmentItem> _attachments = new();

    // One id for this window's conversation: sent as x-opencode-session so OpenCode Go can route
    // and cache the turns together. Other providers ignore the header.
    private readonly string _sessionId = "spencetron-" + Guid.NewGuid().ToString("N");

    private ApiConfig _config;
    private CancellationTokenSource? _cts;

    public MainWindow()
    {
        InitializeComponent();
        AttachmentList.ItemsSource = _attachments;
        _config = _settings.Load();
        UpdateIdleStatus();
    }

    private void Settings_Click(object sender, RoutedEventArgs e)
    {
        var settings = new SettingsWindow(Http, _config, _keys, _settings) { Owner = this };
        settings.ShowDialog();

        // Whatever the dialog saved wins, so the next turn uses the new endpoint.
        _config = _settings.Load();
        UpdateIdleStatus();
    }

    private void Exit_Click(object sender, RoutedEventArgs e) => Close();

    private void Cancel_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            _cts?.Cancel();
        }
        catch (ObjectDisposedException)
        {
            // The run finished between the click and this call; nothing to cancel.
        }
    }

    private void PromptBox_PreviewKeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter && !Keyboard.Modifiers.HasFlag(ModifierKeys.Shift))
        {
            e.Handled = true;
            _ = StartSendAsync();
        }
    }

    private void Send_Click(object sender, RoutedEventArgs e) => _ = StartSendAsync();

    // ---- Attachments: pick, drag-drop, remove ----

    private void Attach_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog
        {
            Title = "Attach images or documents",
            Multiselect = true,
            CheckFileExists = true,
            Filter = AttachmentLoader.FileDialogFilter,
        };

        if (dialog.ShowDialog(this) == true)
        {
            AddFiles(dialog.FileNames);
        }
    }

    private void Window_DragOver(object sender, DragEventArgs e)
    {
        e.Effects = e.Data.GetDataPresent(DataFormats.FileDrop)
            ? DragDropEffects.Copy
            : DragDropEffects.None;
        e.Handled = true;
    }

    private void Window_Drop(object sender, DragEventArgs e)
    {
        if (e.Data.GetData(DataFormats.FileDrop) is string[] files && files.Length > 0)
        {
            AddFiles(files);
        }

        e.Handled = true;
    }

    private void RemoveAttachment_Click(object sender, RoutedEventArgs e)
    {
        if (sender is Button { Tag: AttachmentItem item } && _attachments.Remove(item))
        {
            UpdateAttachmentBar();
            SetStatus(_attachments.Count == 0
                ? "Attachment removed."
                : $"{_attachments.Count} file(s) attached. Up to {AttachmentLoader.MaxFilesPerMessage} files per message, 15 MB each.");
        }
    }

    /// <summary>Validates each dropped/picked file and adds it; reports skipped files in the status bar.</summary>
    private void AddFiles(IEnumerable<string> paths)
    {
        var errors = new List<string>();
        int added = 0;

        foreach (string path in paths)
        {
            if (_attachments.Count >= AttachmentLoader.MaxFilesPerMessage)
            {
                errors.Add($"Only {AttachmentLoader.MaxFilesPerMessage} files can be attached to one message; \"{Path.GetFileName(path)}\" was skipped.");
                continue;
            }

            // Do not attach the exact same file twice: saves tokens and space.
            string fullPath = SafeFullPath(path);
            if (_attachments.Any(a => string.Equals(a.FullPath, fullPath, StringComparison.OrdinalIgnoreCase)))
            {
                errors.Add($"\"{Path.GetFileName(path)}\" is already attached.");
                continue;
            }

            try
            {
                ChatAttachment attachment = AttachmentLoader.Load(path);
                _attachments.Add(new AttachmentItem(attachment, fullPath));
                added++;
            }
            catch (AttachmentException ex)
            {
                errors.Add(ex.Message);
            }
        }

        UpdateAttachmentBar();

        if (errors.Count > 0)
        {
            string skipped = string.Join(" ", errors.Take(3));
            if (errors.Count > 3)
            {
                skipped += $" (+{errors.Count - 3} more)";
            }

            SetStatus(added > 0
                ? $"Attached {_attachments.Count} file(s). Skipped: {skipped}"
                : $"Could not attach: {skipped}");
        }
        else if (added > 0)
        {
            SetStatus($"{_attachments.Count} file(s) attached (max {AttachmentLoader.MaxFilesPerMessage} per message, 15 MB each).");
        }
    }

    private void UpdateAttachmentBar()
    {
        AttachmentBar.Visibility = _attachments.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
    }

    private static string SafeFullPath(string path)
    {
        try
        {
            return Path.GetFullPath(path);
        }
        catch (Exception)
        {
            return path;
        }
    }

    /// <summary>Runs one turn: send, stream tokens into the chat box, always re-enable the UI.</summary>
    private async Task StartSendAsync()
    {
        if (_cts is not null)
        {
            return; // a turn is already running
        }

        string prompt = PromptBox.Text.Trim();
        bool hasAttachments = _attachments.Count > 0;
        if (prompt.Length == 0 && !hasAttachments)
        {
            SetStatus("Type a message or attach an image/document first.");
            return;
        }

        if (prompt.Length == 0)
        {
            prompt = "Analyze the attached file(s).";
        }

        if (!hasAttachments && !_keys.Exists && !_config.IsLocal)
        {
            SetStatus("No API key saved. Use File > Settings to add one.");
            return;
        }

        // Snapshot the attachments: clearing the list for the next message must not affect this one.
        List<ChatAttachment> attachments = _attachments.Select(a => a.Attachment).ToList();

        // A fresh client per turn, with a snapshot of the config: saving settings mid-stream
        // cannot change the endpoint a running request is using.
        var client = new ChatClient(Http, _config.Copy(), _keys, _sessionId);

        _cts = new CancellationTokenSource();
        CancellationToken ct = _cts.Token;

        SetBusy(true);
        string shownPrompt = attachments.Count == 0
            ? prompt
            : $"[{string.Join(", ", attachments.Select(a => a.FileName))}] {prompt}";
        AppendText($"{Environment.NewLine}You: {shownPrompt}{Environment.NewLine}AI: ");
        PromptBox.Clear();
        _attachments.Clear();
        UpdateAttachmentBar();

        try
        {
            await foreach (string token in client.StreamAsync(prompt, attachments, ct))
            {
                await Dispatcher.InvokeAsync(() => AppendText(token));
            }

            await Dispatcher.InvokeAsync(() => AppendText(Environment.NewLine));
        }
        catch (OperationCanceledException)
        {
            await Dispatcher.InvokeAsync(() => AppendText($" [cancelled]{Environment.NewLine}"));
        }
        catch (Exception ex)
        {
            await Dispatcher.InvokeAsync(() => AppendText($"[error] {ex.Message}{Environment.NewLine}"));
        }
        finally
        {
            _cts.Dispose();
            _cts = null;
            SetBusy(false);
        }
    }

    private void AppendText(string text)
    {
        ChatBox.AppendText(text);
        ChatBox.ScrollToEnd();
    }

    private void SetBusy(bool busy)
    {
        SendButton.IsEnabled = !busy;
        CancelButton.IsEnabled = busy;
        PromptBox.IsEnabled = !busy;
        AttachButton.IsEnabled = !busy;
        AttachmentList.IsEnabled = !busy;
        SendButton.Content = busy ? "_Sending..." : "_Send";

        if (busy)
        {
            SetStatus($"Streaming from {_config.Describe()}...");
        }
        else
        {
            UpdateIdleStatus();
        }
    }

    /// <summary>Shows the endpoint that the next message will use, and what is missing if anything is.</summary>
    private void UpdateIdleStatus()
    {
        if (_keys.Exists)
        {
            SetStatus($"Ready - {_config.Describe()}");
        }
        else if (_config.IsLocal)
        {
            SetStatus($"Ready, no key needed - {_config.Describe()}");
        }
        else
        {
            SetStatus($"No API key for {_config.Describe()}. Use File > Settings to add one.");
        }
    }

    private void SetStatus(string text) => StatusText.Text = text;

    /// <summary>One pending attachment shown as a removable chip above the prompt box.</summary>
    private sealed class AttachmentItem
    {
        public AttachmentItem(ChatAttachment attachment, string fullPath)
        {
            Attachment = attachment;
            FullPath = fullPath;
        }

        public ChatAttachment Attachment { get; }

        public string FullPath { get; }

        public string Display =>
            (Attachment.Kind == AttachmentKind.Image ? "🖼 " : "📄 ") +
            $"{Attachment.FileName} ({Attachment.SizeText})";

        public string Tooltip => Attachment.Kind == AttachmentKind.Image
            ? "Image - sent to the model as a picture (needs a vision-capable model)."
            : $"Document ({Attachment.MediaType}) - text is extracted and sent with your message" +
              (Attachment.WasTruncated ? " (truncated to fit the context)." : ".");
    }
}
