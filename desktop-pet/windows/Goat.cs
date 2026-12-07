using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Media;
using System.Linq;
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
using Microsoft.Win32;

[assembly: AssemblyTitle("Огненный козлёнок")]
[assembly: AssemblyProduct("Огненный козлёнок")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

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
    readonly SoundPlayer click = new SoundPlayer();
    readonly KeyCaps caps = new KeyCaps();
    // Hold only the current frame's candidates until the accessibility worker confirms focus.
    sealed class KeyPreview { public int Key; public string Label; public IntPtr Window; public long Time; }
    readonly List<KeyPreview> previews = new List<KeyPreview>();
    volatile AutomationElement plainField;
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
                while (!reader.EndOfStream) {
                    var parts=reader.ReadLine().Split(' ');
                    int key=int.Parse(parts[0]);
                    keys.Add(key); caps.SetPosition(key,int.Parse(parts[2]),int.Parse(parts[3]));
                }
            voice.Stream = Asset(zip,"voice.wav");
            voice.Load();
            click.Stream=Asset(zip,"key.wav"); click.Load();
        }
        Width = 360; Height = Width * NativeScene.Height / NativeScene.Width;
        Title = "Огненная коза · Транстехком";
        WindowStyle = WindowStyle.None; ResizeMode = ResizeMode.NoResize;
        AllowsTransparency = true; Background = System.Windows.Media.Brushes.Transparent;
        Topmost = true; ShowInTaskbar = false; ShowActivated = false; Focusable = false;
        Left = SystemParameters.WorkArea.Right - Width - 12;
        Top = SystemParameters.WorkArea.Bottom - Height - 8;
        var layers = new Grid { Width=NativeScene.Width, Height=NativeScene.Height };
        layers.Children.Add(sprite); layers.Children.Add(caps);
        Content = new Viewbox { Child=layers };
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
        AddAction(menu, "Битрикс24", "https://crm.transtehcom.ru/");
        AddAction(menu, "Календарь Битрикса", "https://crm.transtehcom.ru/calendar/");
        AddAction(menu, "Калькулятор", Path.Combine(Environment.SystemDirectory,"calc.exe"));
        var codex = new MenuItem { Header = "Добавить в Codex" };
        codex.Click += delegate {
            try {
                InstallCodexPet();
                MessageBox.Show("Откройте настройки питомцев в Codex и выберите «Огненный козлёнок».", "Козлёнок добавлен");
            } catch (Exception error) {
                MessageBox.Show("Не удалось добавить козлёнка. " + error.Message, "Codex");
            }
        };
        menu.Items.Add(codex);
        menu.Items.Add(new Separator());
        var sound = new MenuItem { Header = "Звук", IsCheckable = true, IsChecked = true };
        sound.ToolTip = "Baby Goat Bleating · OBXJohn (Freesound) · CC BY 4.0 · моно, уровень и плавные края";
        sound.Click += delegate { muted = !sound.IsChecked; if (muted) {voice.Stop(); click.Stop();} };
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
        Closed += delegate { stopping = true; timer.Stop(); click.Dispose(); voice.Stop(); voice.Dispose(); scene.Dispose(); };
    }

    static void Launch(string target)
    {
        try { Process.Start(new ProcessStartInfo(target) { UseShellExecute = true }); }
        catch (System.ComponentModel.Win32Exception) {
            MessageBox.Show("Не удалось открыть выбранное приложение.", "Огненный козлёнок");
        }
    }

    static void InstallCodexPet()
    {
        string home = Environment.GetEnvironmentVariable("CODEX_HOME");
        if (String.IsNullOrWhiteSpace(home))
            home = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".codex");
        string parent = Path.Combine(home, "pets");
        string destination = Path.Combine(parent, "ttk-fire-goat");
        string stage = Path.Combine(parent, ".ttk-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(stage);
        try {
            using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("goat.zip"))
            using (var zip = new ZipArchive(stream)) {
                foreach (string name in new[] {"pet.json", "spritesheet.webp"}) {
                    using (var input = zip.GetEntry("codex/" + name).Open())
                    using (var output = File.Create(Path.Combine(stage, name))) input.CopyTo(output);
                }
            }
            if (!Directory.Exists(destination)) { Directory.Move(stage, destination); return; }
            foreach (string path in Directory.GetFiles(stage)) {
                var existing = Path.Combine(destination, Path.GetFileName(path));
                if (!File.Exists(existing) || !File.ReadAllBytes(existing).SequenceEqual(File.ReadAllBytes(path)))
                    throw new IOException("В папке ttk-fire-goat уже есть другая версия питомца.");
            }
        } finally { if (Directory.Exists(stage)) Directory.Delete(stage, true); }
    }

    static void AddAction(ContextMenu menu, string title, string target)
    {
        var item = new MenuItem { Header = title };
        item.Click += delegate { Launch(target); };
        menu.Items.Add(item);
    }

    static readonly Dictionary<string,string> Providers = new Dictionary<string,string> {
        {"Google","https://www.google.com/search?q="},
        {"DuckDuckGo","https://duckduckgo.com/?q="},
        {"Bing","https://www.bing.com/search?q="}
    };
    const string SettingsKey = @"HKEY_CURRENT_USER\Software\Transtehcom\FireGoat";
    string searchProvider;

    void SearchWeb()
    {
        var panel = new StackPanel { Margin = new Thickness(16) };
        var query = new TextBox { MaxLength = 1024, Padding = new Thickness(6) };
        if (searchProvider == null) {
            try { searchProvider = Registry.GetValue(SettingsKey,"SearchProvider",null) as string; }
            catch (System.Security.SecurityException) { }
        }
        var provider = new ComboBox { ItemsSource = Providers.Keys, SelectedItem = searchProvider };
        var submit = new Button { Content = "Найти", IsDefault = true, IsEnabled = false,
            Margin = new Thickness(0,12,0,0), Padding = new Thickness(10,4,10,4) };
        var prompt = new Window { Title = "Поиск в интернете", Content = panel, Owner = this,
            Width = 350, SizeToContent = SizeToContent.Height, ResizeMode = ResizeMode.NoResize,
            WindowStartupLocation = WindowStartupLocation.CenterScreen, ShowInTaskbar = false };
        panel.Children.Add(new Label { Content = "Поисковая система", Target = provider });
        panel.Children.Add(provider);
        panel.Children.Add(new Label { Content = "Поисковый запрос", Target = query });
        panel.Children.Add(query);
        panel.Children.Add(submit);
        Action validate = delegate {
            submit.IsEnabled = provider.SelectedItem != null && !String.IsNullOrWhiteSpace(query.Text);
        };
        query.TextChanged += delegate { validate(); };
        provider.SelectionChanged += delegate {
            searchProvider = (string)provider.SelectedItem;
            if (searchProvider != null) {
                try { Registry.SetValue(SettingsKey,"SearchProvider",searchProvider); }
                catch (UnauthorizedAccessException) { }
                catch (System.Security.SecurityException) { }
            }
            validate();
        };
        submit.Click += delegate { prompt.DialogResult = true; };
        prompt.Loaded += delegate { if (provider.SelectedItem == null) provider.Focus(); else query.Focus(); };
        prompt.PreviewKeyDown += delegate(object sender, KeyEventArgs e) {
            if (e.Key == Key.Escape) prompt.DialogResult = false;
        };
        if (prompt.ShowDialog() != true) return;
        Launch(Providers[(string)provider.SelectedItem] + Uri.EscapeDataString(query.Text.Trim()));
    }

    void WatchFocus()
    {
        var cache=new CacheRequest();
        cache.Add(AutomationElement.IsPasswordProperty);
        cache.Add(AutomationElement.ControlTypeProperty);
        cache.Add(AutomationElement.FrameworkIdProperty);
        cache.Add(AutomationElement.ClassNameProperty);
        while (!stopping)
        {
            KeyPreview[] batch;
            lock (previews) { batch=previews.ToArray(); previews.Clear(); }
            try
            {
                AutomationElement element;
                using (cache.Activate()) element=AutomationElement.FocusedElement;
                var value = element == null ? null :
                    element.GetCachedPropertyValue(AutomationElement.IsPasswordProperty,true);
                shield = value is bool && (bool)value;
                var previous=plainField;
                bool plain=false;
                if (element!=null && !shield) {
                    var type=element.Cached.ControlType;
                    // The standard WPF TextBox omits the default false IsPassword property.
                    bool ordinaryTextBox=type==ControlType.Edit && element.Cached.FrameworkId=="WPF" &&
                        element.Cached.ClassName=="TextBox" && !element.Cached.IsPassword;
                    plain=ordinaryTextBox || (value is bool && (type==ControlType.Edit || type==ControlType.Document));
                }
                bool same=plain && previous!=null && Automation.Compare(previous,element);
                if (!same && previous!=null) Dispatcher.BeginInvoke(new Action(caps.Children.Clear));
                plainField=same ? previous : plain ? element : null;
                if (same && batch.Length>0) {
                    var verified=plainField;
                    Dispatcher.BeginInvoke(new Action(delegate {
                        if (stopping || shield || plainField==null || !Object.ReferenceEquals(plainField,verified)) return;
                        var foreground=KeyCaps.GetForegroundWindow();
                        foreach (var item in batch) if (foreground==item.Window && clock.ElapsedMilliseconds-item.Time<620) {
                            caps.ShowKey(item.Key,item.Label,item.Time);
                            if (!muted) click.Play();
                        }
                    }));
                }
                // Providers without IsPassword may be ordinary, non-editable controls.
                focusKnown = element != null;
            }
            catch (Exception) { focusKnown = false; shield = false; plainField=null; }
            Thread.Sleep(40);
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
            else if (held.Add(key)) {
                keyPressed = key;
                if (plainField!=null) {
                    var window=KeyCaps.GetForegroundWindow();
                    var label=KeyCaps.Caption(key,window);
                    if (label!=null) lock(previews) {
                        if(previews.Count<12) previews.Add(new KeyPreview {Key=key,Label=label,Window=window,Time=now});
                    }
                }
            }
        }
        if (protectedField || plainField==null) caps.Children.Clear(); else caps.Advance(now);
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
