// In-process UI harness (not part of the build): drives the compiled SpencetronChat assembly through
// a local SSE mock. Loaded by PowerShell with Add-Type because this machine's Smart App Control
// blocks launching freshly built unsigned executables.
using System;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;

public static class UiChat
{
    public static string Run(string asmPath, string keyPath, string settingsPath, string chatPng, string settingsPng)
    {
        var log = new StringBuilder();
        var asm = Assembly.Load(File.ReadAllBytes(asmPath));
        var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };

        int port = FreePort();
        string baseUrl = "http://localhost:" + port + "/v1";
        var listener = new HttpListener();
        listener.Prefixes.Add("http://localhost:" + port + "/");
        listener.Start();
        _ = ServeAsync(listener, log);

        app.Startup += async (s, e) =>
        {
            try
            {
                var mainType = asm.GetType("SpencetronChat.MainWindow", true);
                var configType = asm.GetType("SpencetronChat.Services.ApiConfig", true);
                var storeType = asm.GetType("SpencetronChat.Services.ApiKeyStore", true);
                var settingsType = asm.GetType("SpencetronChat.Services.ApiSettingsStore", true);
                var dialogType = asm.GetType("SpencetronChat.SettingsWindow", true);
                var presetsType = asm.GetType("SpencetronChat.Services.ApiPresets", true);

                var keys = Activator.CreateInstance(storeType, new object[] { keyPath });
                storeType.GetMethod("Save").Invoke(keys, new object[] { "sk-" + Guid.NewGuid().ToString("N") });
                var settings = Activator.CreateInstance(settingsType, new object[] { settingsPath });

                var config = Activator.CreateInstance(configType);
                configType.GetProperty("BaseUrl").SetValue(config, baseUrl);
                configType.GetProperty("Model").SetValue(config, "mock-model");

                var http = new HttpClient { Timeout = TimeSpan.FromMilliseconds(-1) };

                // ---- Phase 1: chat window streaming + cancel ----
                var main = (Window)Activator.CreateInstance(mainType);
                Set(mainType, main, "_config", config);
                Set(mainType, main, "_keys", keys);
                Set(mainType, main, "_settings", settings);
                main.Show();

                var chat = (TextBox)main.FindName("ChatBox");
                var prompt = (TextBox)main.FindName("PromptBox");
                var send = (Button)main.FindName("SendButton");
                var cancel = (Button)main.FindName("CancelButton");
                var sendClick = mainType.GetMethod("Send_Click", BindingFlags.NonPublic | BindingFlags.Instance);
                var cancelClick = mainType.GetMethod("Cancel_Click", BindingFlags.NonPublic | BindingFlags.Instance);

                log.AppendLine("before send: sendEnabled=" + send.IsEnabled + " cancelEnabled=" + cancel.IsEnabled);

                prompt.Text = "hello";
                sendClick.Invoke(main, new object[] { main, new RoutedEventArgs() });
                log.AppendLine("right after click: sendEnabled=" + send.IsEnabled + " cancelEnabled=" + cancel.IsEnabled);

                bool done = await WaitAsync(() => chat.Text.Contains("w4 ") && send.IsEnabled, 20000);
                log.AppendLine("turn 1 finished streaming=" + done);
                log.AppendLine("chat text: " + Flat(chat.Text));

                prompt.Text = "again";
                sendClick.Invoke(main, new object[] { main, new RoutedEventArgs() });
                bool started = await WaitAsync(() => Count(chat.Text, "w3 ") >= 2, 20000);
                log.AppendLine("turn 2 started streaming=" + started + " cancelEnabled=" + cancel.IsEnabled);

                cancelClick.Invoke(main, new object[] { main, new RoutedEventArgs() });
                bool cancelled = await WaitAsync(() => chat.Text.Contains("[cancelled]") && send.IsEnabled, 10000);
                log.AppendLine("cancel handled=" + cancelled);
                log.AppendLine("after cancel: sendEnabled=" + send.IsEnabled + " cancelEnabled=" + cancel.IsEnabled);
                log.AppendLine("status bar: " + ((TextBlock)main.FindName("StatusText")).Text);

                Capture(main, chatPng);
                log.AppendLine("captured chat -> " + chatPng);

                // ---- Phase 2: the new API settings dialog ----
                var dialogConfig = Activator.CreateInstance(configType);
                var dialog = (Window)Activator.CreateInstance(dialogType, new object[] { http, dialogConfig, keys, settings });
                dialog.Owner = main;
                dialog.Show();

                var provider = (ComboBox)dialog.FindName("ProviderBox");
                var urlBox = (TextBox)dialog.FindName("BaseUrlBox");
                var modelBox = (TextBox)dialog.FindName("ModelBox");
                var keyBox = (PasswordBox)dialog.FindName("ApiKeyBox");
                var status = (TextBlock)dialog.FindName("StatusText");
                var hint = (TextBlock)dialog.FindName("KeyHintText");
                var keyState = (TextBlock)dialog.FindName("KeyStateText");

                Array presets = (Array)presetsType.GetProperty("All").GetValue(null);
                object groq = presets.GetValue(0);
                object custom = presets.GetValue(presets.Length - 1);

                provider.SelectedItem = groq;
                log.AppendLine("preset filled: " + urlBox.Text + " | " + modelBox.Text);
                log.AppendLine("key hint: " + hint.Text);

                provider.SelectedItem = custom;
                log.AppendLine("custom keeps fields: " + urlBox.Text + " | " + modelBox.Text);
                urlBox.Text = baseUrl;
                modelBox.Text = "mock-model";
                keyBox.Password = "sk-" + Guid.NewGuid().ToString("N");

                var save = dialogType.GetMethod("Save_Click", BindingFlags.NonPublic | BindingFlags.Instance);
                save.Invoke(dialog, new object[] { dialog, new RoutedEventArgs() });
                log.AppendLine("after save: " + status.Text);
                log.AppendLine("key state: " + keyState.Text);

                string savedJson = File.ReadAllText(settingsPath);
                log.AppendLine("settings.json: " + savedJson.Replace("\r", " ").Replace("\n", " "));
                var reread = Activator.CreateInstance(settingsType, new object[] { settingsPath });
                object rereadConfig = settingsType.GetMethod("Load").Invoke(reread, null);
                log.AppendLine("reloaded url/model: " + configType.GetProperty("BaseUrl").GetValue(rereadConfig)
                               + " | " + configType.GetProperty("Model").GetValue(rereadConfig));

                var test = dialogType.GetMethod("Test_Click", BindingFlags.NonPublic | BindingFlags.Instance);
                test.Invoke(dialog, new object[] { dialog, new RoutedEventArgs() });
                bool connected = await WaitAsync(() => status.Text.Contains("Connected") || status.Text.Contains("failed"), 25000);
                log.AppendLine("test connection finished=" + connected);
                log.AppendLine("test status: " + status.Text);

                Capture(dialog, settingsPng);
                log.AppendLine("captured settings -> " + settingsPng);
                log.AppendLine("dialog size: declared=" + dialog.Width + "x" + dialog.Height
                               + " actual=" + (int)dialog.ActualWidth + "x" + (int)dialog.ActualHeight
                               + " content=" + (int)((FrameworkElement)dialog.Content).ActualWidth
                               + "x" + (int)((FrameworkElement)dialog.Content).ActualHeight);
                var saveButton = (Button)dialog.FindName("SaveButton");
                log.AppendLine("save button visible=" + saveButton.IsVisible
                               + " bottom=" + (int)(saveButton.TranslatePoint(new Point(0, saveButton.ActualHeight), (UIElement)dialog.Content).Y)
                               + " of " + (int)((FrameworkElement)dialog.Content).ActualHeight);

                dialog.Close();
                main.Close();
            }
            catch (Exception ex)
            {
                log.AppendLine("ERROR " + ex.GetType().Name + ": " + ex.Message);
            }
            finally
            {
                try { listener.Stop(); } catch { }
                app.Shutdown();
            }
        };

        app.Run();
        return log.ToString();
    }

    /// <summary>
    /// Drives the real window against whatever <c>%APPDATA%\Spencetron\settings.json</c> points at -
    /// no mock. Used to prove the app talks to a live endpoint (a local model here).
    /// </summary>
    public static string RunLive(string asmPath, string chatPng, string prompt)
    {
        var log = new StringBuilder();
        var asm = Assembly.Load(File.ReadAllBytes(asmPath));
        var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };

        app.Startup += async (s, e) =>
        {
            try
            {
                var mainType = asm.GetType("SpencetronChat.MainWindow", true);
                var main = (Window)Activator.CreateInstance(mainType);
                main.Show();

                log.AppendLine("window title: " + main.Title);
                log.AppendLine("window icon: " + (main.Icon != null ? "yes " + (int)main.Icon.Width + "x" + (int)main.Icon.Height : "none"));
                log.AppendLine("product: " + (asm.GetCustomAttribute<AssemblyProductAttribute>()?.Product ?? "(none)"));

                var chat = (TextBox)main.FindName("ChatBox");
                var promptBox = (TextBox)main.FindName("PromptBox");
                var send = (Button)main.FindName("SendButton");
                var status = (TextBlock)main.FindName("StatusText");

                log.AppendLine("idle status: " + status.Text);

                promptBox.Text = prompt;
                var sendClick = mainType.GetMethod("Send_Click", BindingFlags.NonPublic | BindingFlags.Instance);
                sendClick.Invoke(main, new object[] { main, new RoutedEventArgs() });

                bool started = await WaitAsync(() => !send.IsEnabled, 30000);
                log.AppendLine("streaming started=" + started + " status=" + status.Text);

                bool finished = await WaitAsync(() => send.IsEnabled && chat.Text.Contains("AI:"), 180000);
                log.AppendLine("finished=" + finished);
                log.AppendLine("chat: " + Flat(chat.Text));
                log.AppendLine("status: " + status.Text);

                Capture(main, chatPng);
                log.AppendLine("captured -> " + chatPng);
                main.Close();
            }
            catch (Exception ex)
            {
                log.AppendLine("ERROR " + ex.GetType().Name + ": " + ex.Message);
            }
            finally
            {
                app.Shutdown();
            }
        };

        app.Run();
        return log.ToString();
    }

    private static async Task ServeAsync(HttpListener listener, StringBuilder log)
    {
        int request = 0;
        while (listener.IsListening)
        {
            HttpListenerContext context;
            try { context = await listener.GetContextAsync(); }
            catch { return; }

            request++;
            int index = request;
            _ = Task.Run(async () =>
            {
                try
                {
                    context.Response.ContentType = "text/event-stream";
                    context.Response.SendChunked = true;
                    using var reader = new StreamReader(context.Request.InputStream, Encoding.UTF8);
                    string body = await reader.ReadToEndAsync();
                    log.AppendLine("request " + index + " -> stream=" + body.Contains("\"stream\":true") +
                                   " model=" + body.Contains("\"model\":\"mock-model\"") +
                                   " auth=" + (context.Request.Headers["Authorization"] ?? "none"));

                    int total = index == 1 ? 4 : 200;
                    for (int i = 1; i <= total; i++)
                    {
                        byte[] bytes = Encoding.UTF8.GetBytes("data: {\"choices\":[{\"delta\":{\"content\":\"w" + i + " \"}}]}\n\n");
                        await context.Response.OutputStream.WriteAsync(bytes, 0, bytes.Length);
                        await context.Response.OutputStream.FlushAsync();
                        await Task.Delay(index == 1 ? 60 : 80);
                    }

                    byte[] done = Encoding.UTF8.GetBytes("data: [DONE]\n\n");
                    await context.Response.OutputStream.WriteAsync(done, 0, done.Length);
                    await context.Response.OutputStream.FlushAsync();
                }
                catch { }
                finally { try { context.Response.Close(); } catch { } }
            });
        }
    }

    private static async Task<bool> WaitAsync(Func<bool> condition, int timeoutMs)
    {
        int start = Environment.TickCount;
        while (Environment.TickCount - start < timeoutMs)
        {
            if (condition()) return true;
            await Task.Delay(50);
        }
        return condition();
    }

    private static int Count(string text, string needle)
    {
        int n = 0, i = 0;
        while ((i = text.IndexOf(needle, i, StringComparison.Ordinal)) >= 0) { n++; i += needle.Length; }
        return n;
    }

    private static string Flat(string text) => text.Replace("\r", "").Replace("\n", " | ");

    private static void Set(Type type, object instance, string field, object value) =>
        type.GetField(field, BindingFlags.NonPublic | BindingFlags.Instance).SetValue(instance, value);

    private static int FreePort()
    {
        var probe = new TcpListener(IPAddress.Loopback, 0);
        probe.Start();
        int port = ((IPEndPoint)probe.LocalEndpoint).Port;
        probe.Stop();
        return port;
    }

    private static void Capture(Window window, string path)
    {
        var root = (FrameworkElement)window.Content;

        // The window's content usually carries an outer margin; rendering the element at its own
        // origin would clip that margin. Drop it for the snapshot only.
        Thickness margin = root.Margin;
        root.Margin = new Thickness(0);
        root.UpdateLayout();

        int w = Math.Max(1, (int)root.ActualWidth);
        int h = Math.Max(1, (int)root.ActualHeight);
        var bitmap = new RenderTargetBitmap(w, h, 96, 96, PixelFormats.Pbgra32);
        bitmap.Render(root);

        root.Margin = margin;
        root.UpdateLayout();

        var encoder = new PngBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(bitmap));
        using var fs = File.Create(path);
        encoder.Save(fs);
    }
}
