using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Media;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

internal sealed class Goat : Window
{
    [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
    [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr window, int index);
    [DllImport("user32.dll")] static extern int SetWindowLong(IntPtr window, int index, int value);

    readonly NativeScene scene = new NativeScene();
    readonly List<int> keys = new List<int>();
    readonly HashSet<int> held = new HashSet<int>();
    readonly Image sprite = new Image();
    readonly SoundPlayer voice = new SoundPlayer();
    readonly Stopwatch clock = Stopwatch.StartNew();
    readonly DispatcherTimer timer = new DispatcherTimer();
    volatile bool stopping;
    volatile bool shield;
    volatile bool focusKnown;
    bool muted;
    long lastTick;
    string current;
    Point? press;
    [StructLayout(LayoutKind.Sequential)] struct CursorPoint { public int X, Y; }
    [DllImport("user32.dll")] static extern bool GetCursorPos(out CursorPoint p);

    static Stream Asset(ZipArchive zip, string name)
    {
        var buffer = new MemoryStream();
        using (var stream = zip.GetEntry(name).Open()) stream.CopyTo(buffer);
        buffer.Position = 0;
        return buffer;
    }

    internal Goat()
    {
        using (var resource = Assembly.GetExecutingAssembly().GetManifestResourceStream("goat.zip"))
        using (var zip = new ZipArchive(resource))
        {
            using (var reader = new StreamReader(Asset(zip,"keys.txt")))
                while (!reader.EndOfStream) keys.Add(int.Parse(reader.ReadLine().Split(' ')[0]));
            voice.Stream = Asset(zip,"voice.wav");
            voice.Load();
        }
        Width = 360; Height = Width * NativeScene.Height / NativeScene.Width;
        Title = "Огненная коза · Транстехком";
        WindowStyle = WindowStyle.None; ResizeMode = ResizeMode.NoResize;
        AllowsTransparency = true; Background = System.Windows.Media.Brushes.Transparent;
        Topmost = true; ShowInTaskbar = false; ShowActivated = false; Focusable = false;
        Left = SystemParameters.WorkArea.Right - Width - 12;
        Top = SystemParameters.WorkArea.Bottom - Height - 8;
        Content = sprite;
        sprite.Source = scene.Image;
        current = "idle";
        SourceInitialized += delegate {
            var handle = new WindowInteropHelper(this).Handle;
            SetWindowLong(handle,-20,GetWindowLong(handle,-20) | 0x08000000 | 0x80);
        };
        var menu = new ContextMenu();
        var search = new MenuItem { Header = "Поиск в интернете" };
        search.Click += delegate { Dispatcher.BeginInvoke(new Action(SearchWeb)); };
        menu.Items.Add(search);
        var sound = new MenuItem { Header = "Звук", IsCheckable = true, IsChecked = true };
        sound.Click += delegate { muted = !sound.IsChecked; if (muted) voice.Stop(); };
        var quit = new MenuItem { Header = "Закрыть питомца" };
        quit.Click += delegate { Close(); };
        menu.Items.Add(sound); menu.Items.Add(quit);
        ContextMenu = menu;
        MouseLeftButtonDown += delegate(object sender, MouseButtonEventArgs e) {
            press = e.GetPosition(this);
            CaptureMouse();
        };
        MouseLeftButtonUp += delegate { press = null; ReleaseMouseCapture(); };
        LostMouseCapture += delegate { press = null; };
        MouseMove += OnMove;
        timer.Interval = TimeSpan.FromMilliseconds(24);
        timer.Tick += delegate { Tick(); };
        Loaded += delegate {
            var worker = new Thread(WatchFocus) { IsBackground = true };
            worker.SetApartmentState(ApartmentState.MTA);
            worker.Start(); timer.Start();
        };
        Closed += delegate { stopping = true; timer.Stop(); voice.Stop(); voice.Dispose(); scene.Dispose(); };
    }

    void SearchWeb()
    {
        var panel = new StackPanel { Margin = new Thickness(16) };
        var query = new TextBox { MaxLength = 1024, Padding = new Thickness(6) };
        var submit = new Button { Content = "Найти", IsDefault = true, IsEnabled = false,
            Margin = new Thickness(0,12,0,0), Padding = new Thickness(10,4,10,4) };
        var prompt = new Window { Title = "Поиск в интернете", Content = panel, Owner = this,
            Width = 350, SizeToContent = SizeToContent.Height, ResizeMode = ResizeMode.NoResize,
            WindowStartupLocation = WindowStartupLocation.CenterScreen, ShowInTaskbar = false };
        panel.Children.Add(new Label { Content = "Запрос для Яндекса", Target = query });
        panel.Children.Add(query);
        panel.Children.Add(submit);
        query.TextChanged += delegate { submit.IsEnabled = !String.IsNullOrWhiteSpace(query.Text); };
        submit.Click += delegate { prompt.DialogResult = true; };
        prompt.Loaded += delegate { query.Focus(); };
        prompt.PreviewKeyDown += delegate(object sender, KeyEventArgs e) {
            if (e.Key == Key.Escape) prompt.DialogResult = false;
        };
        if (prompt.ShowDialog() != true) return;
        string url = "https://yandex.ru/search/?text=" + Uri.EscapeDataString(query.Text.Trim());
        try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); }
        catch (System.ComponentModel.Win32Exception) {
            MessageBox.Show("Не удалось открыть браузер по умолчанию.", "Поиск в интернете");
        }
    }

    void WatchFocus()
    {
        while (!stopping)
        {
            try
            {
                var element = AutomationElement.FocusedElement;
                var value = element == null ? null :
                    element.GetCurrentPropertyValue(AutomationElement.IsPasswordProperty,true);
                shield = value is bool && (bool)value;
                // Providers without IsPassword may be ordinary, non-editable controls.
                focusKnown = element != null;
            }
            catch (Exception) { focusKnown = false; shield = false; }
            Thread.Sleep(100);
        }
    }

    void OnMove(object sender, MouseEventArgs e)
    {
        Point p = e.GetPosition(this);
        if (press.HasValue && e.LeftButton == MouseButtonState.Pressed)
        {
            Vector delta = p - press.Value;
            if (delta.Length > 2) { Left += delta.X; Top += delta.Y; }
            return;
        }
    }

    void Tick()
    {
        long now = clock.ElapsedMilliseconds;
        bool protectedField = shield;
        int keyPressed = 0;
        if (protectedField || !focusKnown) held.Clear();
        else foreach (int key in keys)
        {
            bool down = (GetAsyncKeyState(key) & 0x8000) != 0;
            if (!down) held.Remove(key);
            else if (held.Add(key)) keyPressed = key;
        }
        CursorPoint cursor;
        Point local = GetCursorPos(out cursor) ? PointFromScreen(new Point(cursor.X,cursor.Y)) : new Point(-1000,-1000);
        Point pointer = new Point(local.X*NativeScene.Width/ActualWidth,local.Y*NativeScene.Height/ActualHeight);
        bool bleat = scene.Update((now-lastTick)*.001f,pointer,press.HasValue,protectedField,keyPressed);
        if (bleat && !muted) voice.Play();
        current = protectedField ? "hide" : scene.ActiveKey!=0 ? "k"+scene.ActiveKey : "idle";
        lastTick = now;
    }
    [STAThread] public static int Main(string[] args)
    {
        var app = new Application();
        var pet = new Goat();
        if (Array.IndexOf(args,"--check-assets") >= 0)
        {
            pet.scene.Update(.024f,new Point(-1000,-1000),false,false,65);
            if(pet.scene.ActiveKey!=65) return 1;
            pet.Close();
            return 0;
        }
        return app.Run(pet);
    }
}
