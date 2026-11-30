using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Windows.Forms;

internal sealed class AssistantWindow : Form
{
    internal readonly TextBox GroupName = new TextBox();
    internal readonly TextBox Nickname = new TextBox();
    internal readonly TextBox ApiUrl = new TextBox();
    internal readonly ComboBox Model = new ComboBox();
    internal readonly TextBox Key = new TextBox();
    internal readonly TextBox Output = new TextBox();
    internal readonly Button StartButton, StopButton, PasteButton, ForgetButton, TestButton, FetchModelsButton;
    private readonly Label status;
    private static readonly Color Ink = Color.FromArgb(22, 46, 41);
    private static readonly Color Teal = Color.FromArgb(15, 104, 82);
    private static readonly Color Muted = Color.FromArgb(60, 83, 75);
    private static readonly Color Mist = Color.FromArgb(240, 245, 242);

    internal AssistantWindow(bool groupMode)
    {
        SuspendLayout();
        Text = groupMode ? "群聊助手" : "模型连接测试";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        Font = new Font("Microsoft YaHei UI", 11);
        ForeColor = Ink;
        BackColor = Mist;
        AutoScaleMode = AutoScaleMode.Dpi;
        AutoScaleDimensions = new SizeF(96, 96);
        ClientSize = new Size(920, groupMode ? 612 : 510);
        MinimumSize = new Size(760, 440);
        StartPosition = FormStartPosition.CenterScreen;

        var frame = new TableLayoutPanel { Dock = DockStyle.Fill, RowCount = 2, ColumnCount = 1 };
        frame.RowStyles.Add(new RowStyle(SizeType.Absolute, 80));
        frame.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        frame.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        Controls.Add(frame);

        var header = new TableLayoutPanel { Dock = DockStyle.Fill, BackColor = Ink,
            Padding = new Padding(24, 14, 24, 14), Margin = Padding.Empty, ColumnCount = 3, RowCount = 1 };
        header.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 65));
        header.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        header.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        frame.Controls.Add(header, 0, 0);
        var mark = new Panel { Size = new Size(48, 48), Anchor = AnchorStyles.Left };
        mark.Paint += DrawMark;
        header.Controls.Add(mark, 0, 0);
        var title = MakeLabel(Text, 20, Color.White, true);
        title.Anchor = AnchorStyles.Left;
        header.Controls.Add(title, 1, 0);
        status = MakeLabel("待启动", 10, Color.White, true);
        status.Anchor = AnchorStyles.Right;
        status.Padding = new Padding(12, 5, 12, 5);
        header.Controls.Add(status, 2, 0);
        SetState(groupMode ? "待启动" : "待测试", false);

        var body = new TableLayoutPanel { Dock = DockStyle.Fill, Margin = Padding.Empty,
            Padding = new Padding(18), ColumnCount = 2, RowCount = 1 };
        body.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 48));
        body.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 52));
        body.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        frame.Controls.Add(body, 0, 1);
        var settingsCard = new TableLayoutPanel { Dock = DockStyle.Fill, BackColor = Color.White,
            Margin = new Padding(0, 0, 8, 0), ColumnCount = 1, RowCount = 2 };
        settingsCard.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        settingsCard.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        settingsCard.RowStyles.Add(new RowStyle(SizeType.Absolute, 62));
        body.Controls.Add(settingsCard, 0, 0);
        var settingsViewport = new Panel { AutoScroll = true, Dock = DockStyle.Fill, Margin = Padding.Empty };
        settingsCard.Controls.Add(settingsViewport, 0, 0);

        var settings = new TableLayoutPanel { Dock = DockStyle.Top, AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink, Padding = new Padding(18, 15, 18, 6),
            ColumnCount = 1, RowCount = groupMode ? 11 : 9 };
        settings.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        settingsViewport.Controls.Add(settings);
        foreach (var box in new[] { GroupName, Nickname, ApiUrl, Key })
            box.BorderStyle = BorderStyle.FixedSingle;
        int row = 0;
        AddRow(settings, MakeLabel(groupMode ? "自动回复设置" : "连接设置", 14, Ink, true), row++, 38);
        if (groupMode)
        {
            var target = new TableLayoutPanel { Dock = DockStyle.Fill, Margin = Padding.Empty,
                ColumnCount = 2, RowCount = 2 };
            target.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 52));
            target.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 48));
            target.RowStyles.Add(new RowStyle(SizeType.Absolute, 26));
            target.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            target.Controls.Add(MakeLabel("目标群聊", 10, Muted, true), 0, 0);
            target.Controls.Add(MakeLabel("我的群内昵称", 10, Muted, true), 1, 0);
            if (!System.IO.File.Exists(System.IO.Path.Combine(AppDomain.CurrentDomain.BaseDirectory, @"runtime\python.exe")))
            {
                GroupName.Text = "示例群";
                Nickname.Text = "示例助手";
            }
            GroupName.AccessibleName = "目标群聊";
            Nickname.AccessibleName = "我的群内昵称";
            GroupName.MaxLength = Nickname.MaxLength = 128;
            GroupName.Dock = Nickname.Dock = DockStyle.Top;
            GroupName.Margin = new Padding(0, 0, 10, 0);
            Nickname.Margin = Padding.Empty;
            target.Controls.Add(GroupName, 0, 1);
            target.Controls.Add(Nickname, 1, 1);
            AddRow(settings, target, row++, 57);
            AddRow(settings, MakeLabel("群成员在消息开头 @ 此昵称即可提问。", 10, Muted, false), row++, 31);
        }
        AddConnectionField(settings, ApiUrl, "请求地址（Base URL）", ModelConnection.DefaultUrl, ref row);
        AddRow(settings, MakeLabel("模型 ID", 10, Muted, true), row++, 25);
        var modelEntry = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, Margin = Padding.Empty };
        modelEntry.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        modelEntry.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 92));
        Model.AccessibleName = "模型 ID";
        Model.DropDownStyle = ComboBoxStyle.DropDown;
        Model.Text = ModelConnection.DefaultModel;
        Model.MaxDropDownItems = 12;
        Model.Dock = DockStyle.Top;
        Model.Margin = new Padding(0, 3, 7, 0);
        FetchModelsButton = MakeButton("获取模型", false, 92);
        FetchModelsButton.Margin = Padding.Empty;
        modelEntry.Controls.Add(Model, 0, 0);
        modelEntry.Controls.Add(FetchModelsButton, 1, 0);
        AddRow(settings, modelEntry, row++, 38);
        AddRow(settings, MakeLabel("填写密钥后自动查询，也可手动输入 ID。", 10, Muted, false), row++, 28);
        AddRow(settings, MakeLabel("API Key", 10, Ink, true), row++, 27);
        var entry = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, Margin = Padding.Empty };
        entry.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        entry.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 65));
        Key.AccessibleName = "API Key";
        Key.UseSystemPasswordChar = true;
        Key.Dock = DockStyle.Top;
        Key.Margin = new Padding(0, 4, 8, 0);
        PasteButton = MakeButton("粘贴", false, 60);
        entry.Controls.Add(Key, 0, 0);
        entry.Controls.Add(PasteButton, 1, 0);
        AddRow(settings, entry, row++, 43);
        var storage = new FlowLayoutPanel { Dock = DockStyle.Fill, WrapContents = false, Margin = Padding.Empty };
        var storageLabel = MakeLabel("密钥按接口加密保存", 10, Muted, false);
        storageLabel.Margin = new Padding(0, 5, 6, 0);
        storage.Controls.Add(storageLabel);
        ForgetButton = MakeButton("清除密钥", false, 78);
        ForgetButton.FlatAppearance.BorderSize = 0;
        ForgetButton.ForeColor = Teal;
        storage.Controls.Add(ForgetButton);
        AddRow(settings, storage, row, 36);

        var actions = new TableLayoutPanel { Dock = DockStyle.Fill, Margin = Padding.Empty,
            Padding = new Padding(18, 7, 18, 15), ColumnCount = groupMode ? 3 : 2, RowCount = 1 };
        actions.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        actions.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, groupMode ? 43 : 50));
        actions.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, groupMode ? 23 : 50));
        StartButton = MakeButton(groupMode ? "启动自动回复" : "验证连接", true, 126);
        StopButton = MakeButton(groupMode ? "停止" : "测试回答", false, groupMode ? 68 : 100);
        TestButton = groupMode ? MakeButton("测试连接", false, 96) : StopButton;
        StartButton.Dock = StopButton.Dock = DockStyle.Fill;
        actions.Controls.Add(StartButton, 0, 0);
        actions.Controls.Add(StopButton, 1, 0);
        if (groupMode)
        {
            actions.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 34));
            TestButton.Dock = DockStyle.Fill;
            actions.Controls.Add(TestButton, 2, 0);
        }
        TestButton.Margin = Padding.Empty;
        settingsCard.Controls.Add(actions, 0, 1);
        AcceptButton = StartButton;

        var activity = new TableLayoutPanel { Dock = DockStyle.Fill, BackColor = Color.White,
            Margin = new Padding(8, 0, 0, 0), Padding = new Padding(18, 15, 18, 16), ColumnCount = 1, RowCount = 2 };
        activity.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        AddRow(activity, MakeLabel(groupMode ? "运行记录" : "测试结果", 14, Ink, true), 0, 46);
        activity.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        Output.AccessibleName = groupMode ? "运行记录" : "测试结果";
        Output.ReadOnly = Output.Multiline = true;
        Output.BorderStyle = BorderStyle.None;
        Output.BackColor = Color.White;
        Output.ForeColor = Ink;
        Output.Font = Font;
        Output.Dock = DockStyle.Fill;
        Output.ScrollBars = ScrollBars.Vertical;
        Output.TabStop = true;
        activity.Controls.Add(Output, 0, 1);
        body.Controls.Add(activity, 1, 0);
        ResumeLayout(true);
    }

    protected override void OnLoad(EventArgs e)
    {
        base.OnLoad(e);
        Rectangle work = Screen.FromHandle(Handle).WorkingArea;
        if (Width > work.Width || Height > work.Height)
        {
            Size = new Size(Math.Min(Width, work.Width), Math.Min(Height, work.Height));
            Location = new Point(work.Left + Math.Max(0, (work.Width - Width) / 2),
                                 work.Top + Math.Max(0, (work.Height - Height) / 2));
        }
    }

    internal void SetState(string text, bool active)
    {
        status.Text = "●   " + text;
        status.BackColor = active ? Teal : Color.FromArgb(52, 76, 68);
    }

    internal void Log(string line)
    {
        if (Output.TextLength > 32000)
        {
            int end = Output.Text.IndexOf('\n', 12000);
            if (end >= 0) Output.Text = Output.Text.Substring(end + 1);
        }
        Output.AppendText(DateTime.Now.ToString("HH:mm:ss") + "    " + line + Environment.NewLine);
    }

    private static void AddRow(TableLayoutPanel panel, Control control, int row, int height)
    {
        panel.RowStyles.Add(new RowStyle(SizeType.Absolute, height));
        panel.Controls.Add(control, 0, row);
    }

    private static void AddConnectionField(TableLayoutPanel panel, TextBox box, string label, string initial, ref int row)
    {
        box.AccessibleName = label;
        box.Text = initial;
        box.Dock = DockStyle.Top;
        box.Margin = Padding.Empty;
        AddRow(panel, MakeLabel(label, 10, Muted, true), row++, 25);
        AddRow(panel, box, row++, 32);
    }

    private static Label MakeLabel(string text, float size, Color color, bool bold)
    {
        return new Label { Text = text, AutoSize = true, ForeColor = color, Margin = Padding.Empty,
            Font = new Font("Microsoft YaHei UI", size, bold ? FontStyle.Bold : FontStyle.Regular) };
    }

    private static Button MakeButton(string text, bool primary, int width)
    {
        var button = new Button { Text = text, Size = new Size(width, 32), FlatStyle = FlatStyle.Flat,
            Cursor = Cursors.Hand, BackColor = primary ? Teal : Color.White, ForeColor = primary ? Color.White : Ink,
            UseVisualStyleBackColor = false, Margin = new Padding(0, 0, 8, 0), Font = new Font("Microsoft YaHei UI", 10) };
        button.FlatAppearance.BorderColor = primary ? Teal : Color.FromArgb(202, 214, 207);
        return button;
    }

    private static void DrawMark(object sender, PaintEventArgs e)
    {
        var box = (Panel)sender;
        e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
        e.Graphics.ScaleTransform(box.ClientSize.Width / 48f, box.ClientSize.Height / 48f);
        using (var pen = new Pen(Color.FromArgb(156, 235, 187), 2.7f))
        using (var path = new GraphicsPath())
        {
            path.AddArc(6, 6, 14, 14, 180, 90);
            path.AddArc(28, 6, 14, 14, 270, 90);
            path.AddArc(28, 22, 14, 14, 0, 90);
            path.AddLine(25, 36, 15, 43);
            path.AddLine(15, 43, 15, 36);
            path.AddArc(6, 22, 14, 14, 90, 90);
            path.CloseFigure();
            e.Graphics.DrawPath(pen, path);
            e.Graphics.DrawLine(pen, 14, 17, 33, 17);
            e.Graphics.DrawLine(pen, 14, 24, 27, 24);
        }
    }
}
