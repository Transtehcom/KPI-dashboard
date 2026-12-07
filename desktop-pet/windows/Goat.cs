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

    readonly Dictionary<string, BitmapImage> frames = new Dictionary<string, BitmapImage>();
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
    long lastSound = -1200, petUntil, keyUntil;
    string keyFrame, current;
    Point? press;
    Point lastStroke;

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
            foreach (var entry in zip.Entries)
            {
                if (!entry.Name.EndsWith(".png")) continue;
                var bitmap = new BitmapImage();
                using (var stream = Asset(zip,entry.Name))
                {
                    bitmap.BeginInit();
                    bitmap.CacheOption = BitmapCacheOption.OnLoad;
                    bitmap.StreamSource = stream;
                    bitmap.EndInit();
                }
                bitmap.Freeze();
                frames.Add(Path.GetFileNameWithoutExtension(entry.Name), bitmap);
            }
            using (var reader = new StreamReader(Asset(zip,"keys.txt")))
                while (!reader.EndOfStream) keys.Add(int.Parse(reader.ReadLine().Split(' ')[0]));
            voice.Stream = Asset(zip,"voice.wav");
            voice.Load();
        }
        Width = 324; Height = 246;
        Title = "Огненная коза · Транстехком";
        WindowStyle = WindowStyle.None; ResizeMode = ResizeMode.NoResize;
        AllowsTransparency = true; Background = System.Windows.Media.Brushes.Transparent;
        Topmost = true; ShowInTaskbar = false; ShowActivated = false; Focusable = false;
        Left = SystemParameters.WorkArea.Right - Width - 12;
        Top = SystemParameters.WorkArea.Bottom - Height - 8;
        Content = sprite;
        Display("idle");
        SourceInitialized += delegate {
            var handle = new WindowInteropHelper(this).Handle;
            SetWindowLong(handle,-20,GetWindowLong(handle,-20) | 0x08000000 | 0x80);
        };
        var menu = new ContextMenu();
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
        Closed += delegate { stopping = true; timer.Stop(); voice.Stop(); voice.Dispose(); };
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
        if (p.X < 90 || p.X > 232 || p.Y < 44 || p.Y > 143 || (p-lastStroke).Length < 4) return;
        lastStroke = p;
        petUntil = clock.ElapsedMilliseconds + 550;
        if (!muted && !shield && clock.ElapsedMilliseconds-lastSound > 1150)
        {
            lastSound = clock.ElapsedMilliseconds;
            voice.Play();
        }
    }

    void Display(string frame)
    {
        if (frame == current) return;
        sprite.Source = frames[frame];
        current = frame;
    }

    void Tick()
    {
        long now = clock.ElapsedMilliseconds;
        if (shield || !focusKnown)
        {
            held.Clear(); keyUntil = 0;
            Display(shield ? "hide" : now < petUntil ? "pet" : "idle");
            return;
        }
        foreach (int key in keys)
        {
            bool down = (GetAsyncKeyState(key) & 0x8000) != 0;
            if (!down) held.Remove(key);
            else if (held.Add(key)) { keyFrame = "k"+key; keyUntil = now+130; }
        }
        Display(now < petUntil ? "pet" : now < keyUntil ? keyFrame :
                now % 4100 < 145 ? "blink" : now % 1600 < 800 ? "breathe" : "idle");
    }

    [STAThread] public static int Main(string[] args)
    {
        var app = new Application();
        var pet = new Goat();
        if (Array.IndexOf(args,"--check-assets") >= 0)
        {
            foreach (int key in pet.keys) pet.Display("k"+key);
            foreach (string pose in new[]{"idle","blink","hide","breathe","pet"}) pet.Display(pose);
            pet.Close();
            return 0;
        }
        return app.Run(pet);
    }
}
