using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Threading.Tasks;
using System.Windows;
using Microsoft.Web.WebView2.Core;

namespace SpencetronDesktop;

/// <summary>
/// Desktop shell around the SPENCETRON web application: the whole SPENCETRON UI
/// (programs, chat with attachments, brain, resources, live desktop) in its own Windows window,
/// exactly as served at <c>http://localhost:7717</c> from the Spencetron WSL distribution.
///
/// If the control server is not answering, the shell starts <c>spencetron.service</c> inside the
/// WSL distribution and waits for it before loading the page. <c>SPENCETRON_URL</c> overrides the
/// address for a grid on another machine.
/// </summary>
public partial class MainWindow : Window
{
    private static readonly string AppUrl =
        Environment.GetEnvironmentVariable("SPENCETRON_URL") is { Length: > 0 } custom ? custom
        : Environment.GetEnvironmentVariable("SPENCETRON_URL") is { Length: > 0 } legacy ? legacy
        : "http://localhost:7717/";

    private readonly HttpClient _probe = new() { Timeout = TimeSpan.FromSeconds(2) };
    private bool _starting;

    public MainWindow()
    {
        InitializeComponent();
        Icon = (System.Windows.Media.ImageSource)FindResource("SpencetronMark");
        Loaded += async (_, _) => await StartAsync();
        Closed += (_, _) => _probe.Dispose();
    }

    private async Task StartAsync()
    {
        if (_starting)
        {
            return;
        }

        _starting = true;
        RetryButton.Visibility = Visibility.Collapsed;
        ShowSplash("Connecting to SPENCETRON...", canRetry: false);
        Splash.Visibility = Visibility.Visible;
        if (WindowState == WindowState.Normal)
        {
            WindowState = WindowState.Maximized;   // Start-Process / shortcuts can pass SW_SHOWNORMAL
        }

        if (!await WaitForServerAsync())
        {
            ShowSplash("SPENCETRON is not reachable at " + AppUrl +
                       "\n\nStart SPENCETRON's background WSL service, then click Retry.",
                canRetry: true);
            _starting = false;
            return;
        }

        try
        {
            ShowSplash("Loading SPENCETRON...", canRetry: false);

            if (Web.CoreWebView2 is null)
            {
                string userData = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "SPENCETRON", "WebView2");
                Directory.CreateDirectory(userData);
                CoreWebView2Environment environment = await CoreWebView2Environment.CreateAsync(userDataFolder: userData);
                await Web.EnsureCoreWebView2Async(environment);

                CoreWebView2? core = Web.CoreWebView2;
                if (core is null)
                {
                    throw new InvalidOperationException("WebView2 did not initialise.");
                }

                core.Settings.IsStatusBarEnabled = false;
                core.Settings.IsZoomControlEnabled = true;
                core.Settings.AreDefaultContextMenusEnabled = true;
                core.Settings.AreDevToolsEnabled = false;
                // Links that want a new window (documentation, a page opened from a program's
                // desktop) go to the normal browser instead of a second window we do not track.
                core.NewWindowRequested += (_, e) =>
                {
                    e.Handled = true;
                    OpenExternal(e.Uri);
                };
                core.NavigationCompleted += OnNavigationCompleted;
                core.ProcessFailed += (_, _) =>
                    ShowSplash("The SPENCETRON page stopped responding. Click Retry.", canRetry: true);
            }

            CoreWebView2? ready = Web.CoreWebView2;
            if (ready is null)
            {
                throw new InvalidOperationException("WebView2 did not initialise.");
            }

            Web.Visibility = Visibility.Visible;
            ready.Navigate(AppUrl);
        }
        catch (Exception ex)
        {
            ShowSplash("Could not open the SPENCETRON window: " + ex.Message +
                       "\n\nMicrosoft Edge WebView2 Runtime is required on this PC.", canRetry: true);
            _starting = false;
        }
    }

    private void OnNavigationCompleted(object? sender, CoreWebView2NavigationCompletedEventArgs e)
    {
        if (e.IsSuccess)
        {
            Splash.Visibility = Visibility.Collapsed;
            _starting = false;
            return;
        }

        // A navigation can fail because the service was restarted; say so and offer Retry.
        ShowSplash("Could not load " + AppUrl + " (" + e.WebErrorStatus +
                   ").\n\nIs the SPENCETRON service running? Click Retry.", canRetry: true);
        _starting = false;
    }

    private async void Retry_Click(object sender, RoutedEventArgs e)
    {
        if (_starting)
        {
            return;
        }

        RetryButton.Visibility = Visibility.Collapsed;
        Web.Visibility = Visibility.Hidden;
        ShowSplash("Connecting to SPENCETRON...", canRetry: false);

        if (!await WaitForServerAsync())
        {
            ShowSplash("SPENCETRON is still not reachable at " + AppUrl + ".", canRetry: true);
            return;
        }

        _starting = false;
        await StartAsync();
    }

    private void ShowSplash(string text, bool canRetry)
    {
        SplashText.Text = text;
        RetryButton.Visibility = canRetry ? Visibility.Visible : Visibility.Collapsed;
    }

    /// <summary>Waits for the control server, starting the WSL service first if it is down.</summary>
    private async Task<bool> WaitForServerAsync()
    {
        if (await IsServerUpAsync())
        {
            return true;
        }

        StartSpencetronService();
        for (int second = 0; second < 60; second++)
        {
            await Task.Delay(1000);
            if (await IsServerUpAsync())
            {
                return true;
            }

            if (second % 5 == 4 && _starting)
            {
                ShowSplash(second < 30 ? "Starting SPENCETRON in WSL..." : "Still waiting for SPENCETRON at " + AppUrl + "...",
                    canRetry: false);
            }
        }

        return false;
    }

    private async Task<bool> IsServerUpAsync()
    {
        try
        {
            using HttpResponseMessage response = await _probe.GetAsync(AppUrl, HttpCompletionOption.ResponseHeadersRead);
            return (int)response.StatusCode < 500;
        }
        catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException or OperationCanceledException)
        {
            return false;
        }
    }

    /// <summary>Starts the Spencetron systemd service (and the distribution with it) without a console.</summary>
    private static void StartSpencetronService()
    {
        try
        {
            var info = new ProcessStartInfo
            {
                FileName = "wsl.exe",
                Arguments = "-d Spencetron -u root -e systemctl start spencetron",
                CreateNoWindow = true,
                UseShellExecute = false,
                WindowStyle = ProcessWindowStyle.Hidden,
            };
            Process.Start(info)?.Dispose();
        }
        catch (Exception ex) when (ex is Win32Exception or InvalidOperationException or IOException)
        {
            // WSL is not installed or not on PATH: the probe keeps trying and the splash says so.
        }
    }

    private static void OpenExternal(string uri)
    {
        try
        {
            if (Uri.TryCreate(uri, UriKind.Absolute, out Uri? parsed)
                && (parsed.Scheme == Uri.UriSchemeHttp || parsed.Scheme == Uri.UriSchemeHttps))
            {
                Process.Start(new ProcessStartInfo(parsed.AbsoluteUri) { UseShellExecute = true })?.Dispose();
            }
        }
        catch (Exception ex) when (ex is Win32Exception or InvalidOperationException)
        {
            // A link that cannot be opened changes nothing in the app.
        }
    }
}
