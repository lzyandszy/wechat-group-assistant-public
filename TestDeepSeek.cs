using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Runtime.Versioning;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;

[assembly: TargetFramework(".NETFramework,Version=v4.8")]

internal static class TestDeepSeek
{
    [STAThread]
    private static void Main()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        string name = Path.GetFileNameWithoutExtension(Application.ExecutablePath);
        bool groupMode = !name.Equals("CheckDeepSeek", StringComparison.OrdinalIgnoreCase)
            && !name.Equals("TestDeepSeek", StringComparison.OrdinalIgnoreCase);

        var form = new AssistantWindow(groupMode);
        string connectionFile = Path.Combine(DataDirectory, "connection.txt");
        try
        {
            if (File.Exists(connectionFile))
            {
                var values = File.ReadAllLines(connectionFile);
                if (values.Length == 2 && ModelConnection.ParseEndpoint(values[0]) != null
                    && !String.IsNullOrWhiteSpace(values[1]))
                {
                    form.ApiUrl.Text = values[0];
                    form.Model.Text = values[1];
                }
            }
        }
        catch (Exception) { form.Log("无法读取上次的接口设置。"); }

        SavedKey savedKey = null;
        Uri keyEndpoint = null;
        Action loadKey = delegate
        {
            var endpoint = ModelConnection.ParseEndpoint(form.ApiUrl.Text);
            if (endpoint == keyEndpoint)
                return;
            if (keyEndpoint != null)
                form.Model.Text = "";
            form.Model.Items.Clear();
            keyEndpoint = endpoint;
            form.Key.Clear();
            savedKey = endpoint == null ? null : new SavedKey(ModelConnection.KeyPath(DataDirectory, endpoint));
            form.ForgetButton.Enabled = savedKey != null;
            if (savedKey != null)
            {
                try { form.Key.Text = savedKey.Load(); }
                catch (Exception) { form.Log("此接口的已存密钥无法读取，请重新填写。"); }
            }
        };
        form.ApiUrl.TextChanged += delegate { loadKey(); };
        form.Key.TextChanged += delegate
        {
            string model = form.Model.Text;
            form.Model.Items.Clear();
            form.Model.Text = model;
        };
        Action<ModelConnection> rememberConnection = connection =>
        {
            try { WriteLocalFile(connectionFile, Encoding.UTF8.GetBytes(form.ApiUrl.Text.Trim() + "\n" + connection.Model)); }
            catch (Exception) { form.Log("接口设置未能保存，本次仍使用当前配置。"); }
            if (connection.Key.Length == 0)
                return;
            try { new SavedKey(ModelConnection.KeyPath(DataDirectory, connection.Endpoint)).Save(connection.Key); }
            catch (Exception) { form.Log("密钥未能保存到当前 Windows 账户。"); }
        };
        form.ForgetButton.Click += delegate
        {
            try
            {
                if (savedKey != null)
                    savedKey.Forget();
                form.Key.Clear();
                form.Log("已清除此接口在本机保存的密钥。");
            }
            catch (Exception) { form.Log("无法清除本机保存的密钥。"); }
        };

        form.PasteButton.Click += delegate
        {
            try
            {
                string text = Clipboard.GetText().Trim();
                if (text.Length == 0)
                {
                    form.Log("剪贴板没有文本，请先复制 API Key。");
                    return;
                }
                form.Key.Text = text;
                form.Key.Focus();
            }
            catch (System.Runtime.InteropServices.ExternalException)
            {
                form.Log("无法读取剪贴板，可以在密钥框里按 Ctrl+V。");
            }
        };
        if (groupMode)
        {
            WireGroupAssistant(form, rememberConnection);
        }

        Func<bool, Task> run = async checkKey =>
        {
            var connection = ReadConnection(form);
            if (connection == null)
            {
                return;
            }

            bool checkBalance = checkKey && ModelConnection.IsOfficialDeepSeek(connection.Endpoint);
            EnableConnectionFields(form, false);
            form.StartButton.Enabled = false;
            form.SetState("测试中", true);
            form.Log(checkBalance ? "正在验证 DeepSeek 密钥。" : "正在用当前接口和模型测试回答。");
            try
            {
                var result = await RunTestAsync(connection, checkBalance);
                if (!form.IsDisposed)
                {
                    form.Log(result.Item2);
                    form.SetState(result.Item1 ? "测试完成" : "测试失败", false);
                    if (result.Item1)
                        rememberConnection(connection);
                }
            }
            catch (Exception)
            {
                if (!form.IsDisposed)
                {
                    form.SetState("测试失败", false);
                    form.Log("本地测试程序未能启动，请检查安装目录和 Python 运行环境。");
                }
            }
            finally
            {
                if (!form.IsDisposed)
                {
                    EnableConnectionFields(form, true);
                    form.StartButton.Enabled = true;
                }
            }
        };
        if (!groupMode)
            form.StartButton.Click += async delegate { await run(true); };
        form.TestButton.Click += async delegate { await run(false); };
        WireModelLookup(form);

        loadKey();
        Application.Run(form);
    }

    private static void EnableConnectionFields(AssistantWindow form, bool enabled)
    {
        form.ApiUrl.Enabled = form.Model.Enabled = form.Key.Enabled = form.PasteButton.Enabled = form.TestButton.Enabled = enabled;
        form.FetchModelsButton.Enabled = enabled;
        form.ForgetButton.Enabled = enabled && ModelConnection.ParseEndpoint(form.ApiUrl.Text) != null;
    }

    private static ModelConnection ReadConnection(AssistantWindow form, bool requireModel = true, bool focusErrors = true)
    {
        var endpoint = ModelConnection.ParseEndpoint(form.ApiUrl.Text);
        if (endpoint == null)
            return ConnectionError(form, form.ApiUrl, focusErrors,
                "请输入 Chat Completions 的 Base URL 或完整地址。远程接口使用 HTTPS，本机接口可以使用 HTTP。");
        string model = form.Model.Text.Trim();
        if (requireModel && model.Length == 0)
            return ConnectionError(form, form.Model, focusErrors, "请先选择模型，或填写服务商提供的模型 ID。");
        string key = NormalizeKey(form.Key.Text);
        if (key.Length == 0 && !ModelConnection.IsLocal(endpoint))
            return ConnectionError(form, form.Key, focusErrors, "API Key 为空。请填写当前接口的密钥。");
        if (Array.Exists(key.ToCharArray(), c => c < '!' || c > '~'))
            return ConnectionError(form, form.Key, focusErrors,
                "API Key 中含有空格、换行、不可见字符或非英文符号。请重新复制完整密钥。");
        return new ModelConnection(endpoint, model, key);
    }

    private static ModelConnection ConnectionError(AssistantWindow form, Control field, bool focusErrors, string message)
    {
        form.Log(message);
        if (focusErrors)
            field.Focus();
        return null;
    }

    internal static string NormalizeKey(string raw)
    {
        const string bearer = @"^(?:Authorization\s*:\s*)?Bearer(?:\s+|$)";
        return UnwrapKey(Regex.Replace(UnwrapKey(raw), bearer, "", RegexOptions.IgnoreCase));
    }

    private static string UnwrapKey(string raw)
    {
        const string edges = @"^[\s\u200B\u2060\uFEFF]+|[\s\u200B\u2060\uFEFF]+$";
        string key = Regex.Replace(raw, edges, "");
        if (key.Length > 1)
        {
            char first = key[0], last = key[key.Length - 1];
            if ((first == last && (first == '\'' || first == '"'))
                || (first == '“' && last == '”') || (first == '‘' && last == '’'))
                key = Regex.Replace(key.Substring(1, key.Length - 2), edges, "");
        }
        return key;
    }

    internal static void WireModelLookup(AssistantWindow form)
    {
        var debounce = new Timer { Interval = 850 };
        int revision = 0;
        int requested = -1;
        bool querying = false;

        EventHandler schedule = delegate
        {
            revision++;
            debounce.Stop();
            if (form.Visible && form.ApiUrl.Enabled && form.Key.TextLength != 0)
                debounce.Start();
        };
        form.ApiUrl.TextChanged += schedule;
        form.Key.TextChanged += schedule;
        form.Shown += schedule;
        form.FormClosed += delegate { debounce.Dispose(); };

        Func<bool, Task> query = async manual =>
        {
            if (querying || !form.ApiUrl.Enabled || (!manual && requested == revision))
                return;
            var connection = ReadConnection(form, requireModel: false, focusErrors: manual);
            if (connection == null)
                return;
            int snapshot = revision;
            requested = snapshot;
            querying = true;
            form.FetchModelsButton.Text = "获取中…";
            try
            {
                await FetchModelsAsync(form, connection, manual,
                    () => !form.IsDisposed && revision == snapshot && form.ApiUrl.Enabled);
            }
            finally
            {
                querying = false;
                if (!form.IsDisposed)
                    form.FetchModelsButton.Text = "获取模型";
            }
        };
        debounce.Tick += async delegate
        {
            if (querying)
                return;
            debounce.Stop();
            await query(false);
        };
        form.FetchModelsButton.Click += async delegate
        {
            if (!querying)
                debounce.Stop();
            await query(true);
        };
    }

    private static async Task FetchModelsAsync(AssistantWindow form, ModelConnection connection, bool manual,
                                               Func<bool> isCurrent)
    {
        form.Log("正在查询当前接口的模型列表。");
        try
        {
            var result = await RunModelCommandAsync(connection, "--list-models");
            if (!isCurrent())
                return;
            if (!result.Item1)
            {
                form.Log(Redact(result.Item2, connection.Key));
                return;
            }
            var models = result.Item2.Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
            UpdateModelChoices(form.Model, models);
            if (models.Length == 0)
            {
                form.Log("接口没有返回可选模型。可以手动填写服务商提供的模型 ID。");
                return;
            }
            form.Log(models.Length == 1 ? "已获取并选中模型。" : "已获取 " + models.Length + " 个模型，请从下拉列表选择。");
            if (manual && models.Length > 1 && Form.ActiveForm == form)
            {
                form.Model.Focus();
                form.Model.DroppedDown = true;
            }
        }
        catch (Exception)
        {
            if (isCurrent())
                form.Log("本地查询程序未能启动，请检查安装目录和 Python 运行环境。");
        }
    }

    internal static void UpdateModelChoices(ComboBox model, string[] choices)
    {
        string previous = model.Text.Trim();
        model.BeginUpdate();
        try
        {
            model.Items.Clear();
            model.Items.AddRange(choices);
            int selected = Array.IndexOf(choices, previous);
            if (selected < 0 && choices.Length == 1)
                selected = 0;
            if (selected < 0)
            {
                var matches = Array.FindAll(choices, id => String.Equals(id, previous, StringComparison.OrdinalIgnoreCase));
                if (matches.Length == 1)
                    selected = Array.IndexOf(choices, matches[0]);
                if (matches.Length > 1)
                    previous = "";
            }
            model.SelectedIndex = selected;
            if (selected < 0)
                model.Text = previous;
        }
        finally { model.EndUpdate(); }
    }

    private static string DataDirectory
    {
        get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "XiaoqAssistant"); }
    }

    private static void WireGroupAssistant(AssistantWindow form, Action<ModelConnection> rememberConnection)
    {
        var start = form.StartButton;
        var stop = form.StopButton;
        var output = form.Output;
        Process running = null;
        bool closing = false;
        bool stopping = false;
        stop.Enabled = false;
        form.Log("在电脑微信中打开目标群，然后启动自动回复。");
        string targetFile = Path.Combine(DataDirectory, "target.txt");
        try
        {
            if (File.Exists(targetFile))
            {
                var lines = File.ReadAllLines(targetFile);
                if (lines.Length == 2 && !Array.Exists(lines, String.IsNullOrWhiteSpace))
                {
                    form.GroupName.Text = lines[0];
                    form.Nickname.Text = lines[1];
                }
            }
        }
        catch (Exception) { form.Log("无法读取上次的群设置，请检查下方配置。"); }

        Action<bool> enableSettings = enabled =>
        {
            EnableConnectionFields(form, enabled);
            start.Enabled = enabled;
            form.GroupName.Enabled = form.Nickname.Enabled = enabled;
        };

        start.Click += async delegate
        {
            var connection = ReadConnection(form);
            if (connection == null)
                return;
            string group = form.GroupName.Text.Trim();
            string nickname = form.Nickname.Text.Trim();
            if (group.Length == 0 || nickname.Length == 0)
            {
                form.Log("请填写目标群聊和群内昵称。");
                (group.Length == 0 ? form.GroupName : form.Nickname).Focus();
                return;
            }
            var process = new Process();
            DataReceivedEventHandler show = delegate(object sender, DataReceivedEventArgs eventArgs)
            {
                if (eventArgs.Data == null || form.IsDisposed)
                    return;
                try
                {
                    form.BeginInvoke(new Action(() =>
                    {
                        if (running != process || form.IsDisposed)
                            return;
                        string line = eventArgs.Data;
                        if (line == "XIAOQ_STATE listening" || line == "XIAOQ_STATE waiting")
                        {
                            if (!stopping)
                                form.SetState(line.EndsWith("listening") ? "监听中" : "等待群窗口", line.EndsWith("listening"));
                            return;
                        }
                        int offset = line.IndexOf(" - INFO - ", StringComparison.Ordinal);
                        form.Log(Redact(offset < 0 ? line : line.Substring(offset + " - INFO - ".Length), connection.Key));
                    }));
                }
                catch (InvalidOperationException) { }
            };
            process.OutputDataReceived += show;
            process.ErrorDataReceived += show;
            try
            {
                var info = PythonStart("test_xiaoq.py", "--answer --stop-on-stdin", connection);
                info.EnvironmentVariables["XIAOQ_GROUP"] = group;
                info.EnvironmentVariables["XIAOQ_NICKNAME"] = nickname;
                info.EnvironmentVariables["XIAOQ_STATUS_EVENTS"] = "1";
                info.EnvironmentVariables["XIAOQ_LOG_DIR"] = DataDirectory;
                info.RedirectStandardInput = true;
                process.StartInfo = info;
                enableSettings(false);
                rememberConnection(connection);
                try { WriteLocalFile(targetFile, Encoding.UTF8.GetBytes(group + "\n" + nickname)); }
                catch (Exception) { form.Log("无法保存群设置，本次仍使用当前配置。"); }
                form.Log("等待「" + group + "」群窗口。");
                form.SetState("等待群窗口", false);
                process.Start();
                running = process;
                stop.Enabled = true;
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                await Task.Run(() => process.WaitForExit());
                form.SetState(process.ExitCode == 0 || stopping ? "已停止" : "启动或运行失败", false);
            }
            catch (Exception exc)
            {
                if (!form.IsDisposed)
                {
                    form.SetState("启动失败", false);
                    form.Log(exc is FileNotFoundException ? exc.Message : "本地监听程序启动或运行失败，请检查运行环境。");
                }
            }
            finally
            {
                running = null;
                stopping = false;
                process.Dispose();
                if (!form.IsDisposed)
                {
                    enableSettings(true);
                    stop.Enabled = false;
                    if (closing)
                        form.Close();
                }
            }
        };

        Func<Task> requestStop = async delegate
        {
            Process process = running;
            if (process == null || stopping)
                return;
            stopping = true;
            stop.Enabled = false;
            form.SetState("正在停止", false);
            output.AppendText("正在停止监听，尚未发出的回复会丢弃。\r\n");
            try { process.StandardInput.Close(); }
            catch (IOException) { }
            await Task.Delay(TimeSpan.FromSeconds(4));
            if (running != process)
                return;
            try
            {
                if (!process.HasExited)
                    process.Kill();
            }
            catch (InvalidOperationException) { }
            catch (System.ComponentModel.Win32Exception)
            {
                stopping = false;
                stop.Enabled = true;
                output.AppendText("Windows 暂未能结束本次助手进程，可以再点一次停止。\r\n");
            }
        };
        stop.Click += async delegate { await requestStop(); };
        form.FormClosing += async delegate(object sender, FormClosingEventArgs args)
        {
            if (running == null)
                return;
            args.Cancel = true;
            closing = true;
            await requestStop();
        };
    }

    internal static ProcessStartInfo PythonStart(string scriptName, string action, ModelConnection connection)
    {
        string directory = AppDomain.CurrentDomain.BaseDirectory;
        string python = Array.Find(new[] {
            Path.Combine(directory, @"runtime\python.exe"),
            Path.Combine(directory, @".venv\Scripts\python.exe"),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
                         @".cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe")
        }, File.Exists);
        if (python == null)
            throw new FileNotFoundException("缺少 Python 运行环境。请按使用说明配置应用目录内的 .venv 或 runtime。");
        string script = Path.Combine(directory, scriptName);
        if (!File.Exists(script))
            throw new FileNotFoundException("助手文件不完整，缺少 " + scriptName + "。");
        Directory.CreateDirectory(DataDirectory);
        var start = new ProcessStartInfo
        {
            FileName = python,
            Arguments = "-B -X utf8 \"" + script + "\" " + action,
            WorkingDirectory = DataDirectory,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
        };
        start.EnvironmentVariables["WECHAT_BOT_API_BASE_URL"] = connection.Endpoint.AbsoluteUri;
        start.EnvironmentVariables["WECHAT_BOT_MODEL"] = connection.Model;
        start.EnvironmentVariables["WECHAT_BOT_API_KEY"] = connection.Key;
        return start;
    }

    internal static void WriteLocalFile(string path, byte[] contents)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(path));
        string temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            File.WriteAllBytes(temp, contents);
            try { File.Move(temp, path); }
            catch (IOException) { if (!File.Exists(path)) throw; File.Replace(temp, path, null); }
        }
        finally { File.Delete(temp); }
    }

    private static string Redact(string text, string key)
    {
        return key.Length == 0 ? text : text.Replace(key, "[已隐藏]");
    }

    private static async Task<Tuple<bool, string>> RunTestAsync(ModelConnection connection, bool checkKey)
    {
        string action = checkKey
            ? "--check-deepseek-key"
            : "--ask \"Why is the sky blue? Reply in two short Chinese sentences.\"";
        var result = await RunModelCommandAsync(connection, action);
        return Tuple.Create(result.Item1, Redact(result.Item2, connection.Key));
    }

    private static async Task<Tuple<bool, string>> RunModelCommandAsync(ModelConnection connection, string action)
    {
        var start = PythonStart("group_bot.py", action, connection);
        using (var process = Process.Start(start))
        {
            Task<string> stdout = process.StandardOutput.ReadToEndAsync();
            Task<string> stderr = process.StandardError.ReadToEndAsync();
            await Task.WhenAll(stdout, stderr);
            process.WaitForExit();
            string result = process.ExitCode == 0 ? stdout.Result : stderr.Result;
            return Tuple.Create(process.ExitCode == 0, result.Trim());
        }
    }
}

internal sealed class ModelConnection
{
    internal const string DefaultUrl = "https://api.deepseek.com";
    internal const string DefaultModel = "deepseek-flash";
    private const string CompletionPath = "/chat/completions";
    internal readonly Uri Endpoint;
    internal readonly string Model;
    internal readonly string Key;

    internal ModelConnection(Uri endpoint, string model, string key)
    {
        Endpoint = endpoint;
        Model = model;
        Key = key;
    }

    internal static bool IsLocal(Uri uri)
    {
        string host = uri.IdnHost.Trim('[', ']');
        IPAddress address;
        return host == "localhost" || host == "127.0.0.1"
            || (uri.HostNameType == UriHostNameType.IPv6 && IPAddress.TryParse(host, out address)
                && address.Equals(IPAddress.IPv6Loopback));
    }

    internal static bool IsOfficialDeepSeek(Uri uri)
    {
        return uri.Scheme == Uri.UriSchemeHttps && uri.IsDefaultPort && uri.IdnHost == "api.deepseek.com";
    }

    internal static Uri ParseEndpoint(string text)
    {
        string address = text.Trim();
        Uri uri;
        if (address.IndexOfAny(new[] { '?', '#', '\\' }) >= 0
            || Array.Exists(address.ToCharArray(), Char.IsWhiteSpace)
            || !Uri.TryCreate(address, UriKind.Absolute, out uri) || !uri.IsWellFormedOriginalString()
            || uri.UserInfo.Length != 0
            || (uri.Scheme != Uri.UriSchemeHttps && !(uri.Scheme == Uri.UriSchemeHttp && IsLocal(uri))))
            return null;
        int authorityStart = address.IndexOf("://", StringComparison.Ordinal) + 3;
        int authorityEnd = address.IndexOf('/', authorityStart);
        if (address.Substring(authorityStart, (authorityEnd < 0 ? address.Length : authorityEnd) - authorityStart).Contains("@"))
            return null;
        string path = uri.AbsolutePath.TrimEnd('/');
        if (IsOfficialDeepSeek(uri) && (path == "" || path == "/anthropic" || path == "/v1"))
            path = CompletionPath;
        if (Array.Exists(new[] { "/messages", "/responses", "/models" },
                         suffix => path.EndsWith(suffix, StringComparison.Ordinal)))
            return null;
        if (path.Length == 0)
            path = "/v1";
        if (!path.EndsWith(CompletionPath, StringComparison.Ordinal))
            path += CompletionPath;
        var builder = new UriBuilder(uri) { Path = path };
        if (uri.HostNameType == UriHostNameType.Dns)
            builder.Host = uri.IdnHost;
        return builder.Uri;
    }

    internal static string KeyPath(string directory, Uri endpoint)
    {
        if (IsOfficialDeepSeek(endpoint) && endpoint.AbsolutePath == CompletionPath)
            return Path.Combine(directory, "deepseek-key.dpapi");
        using (var sha = SHA256.Create())
        {
            byte[] hash = sha.ComputeHash(Encoding.UTF8.GetBytes(endpoint.AbsoluteUri));
            return Path.Combine(directory, "model-keys", BitConverter.ToString(hash).Replace("-", "") + ".dpapi");
        }
    }
}

internal sealed class SavedKey
{
    private readonly string path;

    internal SavedKey(string path)
    {
        this.path = path;
    }

    internal string Load()
    {
        if (!File.Exists(path))
            return "";
        byte[] clear = ProtectedData.Unprotect(File.ReadAllBytes(path), null, DataProtectionScope.CurrentUser);
        try { return Encoding.UTF8.GetString(clear); }
        finally { Array.Clear(clear, 0, clear.Length); }
    }

    internal void Save(string key)
    {
        if (File.Exists(path))
        {
            try { if (Load() == key) return; }
            catch (CryptographicException) { }
        }
        byte[] clear = Encoding.UTF8.GetBytes(key);
        try
        {
            TestDeepSeek.WriteLocalFile(path, ProtectedData.Protect(clear, null, DataProtectionScope.CurrentUser));
        }
        finally
        {
            Array.Clear(clear, 0, clear.Length);
        }
    }

    internal void Forget()
    {
        if (File.Exists(path))
            File.Delete(path);
    }
}
