using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

internal sealed class KeyCaps : Canvas
{
    readonly Dictionary<int,Point> positions = new Dictionary<int,Point>();
    static readonly Brush Cream = new SolidColorBrush(Color.FromRgb(255,240,214));
    static readonly Brush Ink = new SolidColorBrush(Color.FromRgb(69,52,65));
    static readonly Brush Edge = new SolidColorBrush(Color.FromRgb(137,89,68));
    internal KeyCaps() { Width=520; Height=476; IsHitTestVisible=false; }
    internal void SetPosition(int key, int x, int y) { positions[key]=new Point(x,y); }
    internal void ShowKey(int key, string caption, long now)
    {
        Point p;
        if (!positions.TryGetValue(key,out p)) return;
        if (Children.Count>=8) Children.RemoveAt(0);
        var cap = new Border { Width=32, Height=31, Background=Cream, BorderBrush=Edge,
            BorderThickness=new Thickness(0,0,0,3), CornerRadius=new CornerRadius(7),
            Tag=now, RenderTransform=new TranslateTransform(),
            Child=new TextBlock { Text=caption, Foreground=Ink, FontSize=20, FontWeight=FontWeights.Bold,
                HorizontalAlignment=HorizontalAlignment.Center, VerticalAlignment=VerticalAlignment.Center } };
        SetLeft(cap,p.X-16); SetTop(cap,p.Y-32); Children.Add(cap);
    }
    internal void Advance(long now)
    {
        for (int i=Children.Count-1;i>=0;i--) {
            var cap=(Border)Children[i];
            double t=(now-(long)cap.Tag)/620.0;
            if (t>=1) { Children.RemoveAt(i); continue; }
            cap.Opacity=Math.Min(1,3*(1-t));
            ((TranslateTransform)cap.RenderTransform).Y=-37*t*(2-t);
        }
    }
    [DllImport("user32.dll")] internal static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr handle,out uint pid);
    [DllImport("user32.dll")] static extern IntPtr GetKeyboardLayout(uint thread);
    [DllImport("user32.dll")] static extern short GetKeyState(int key);
    [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int ToUnicodeEx(uint key,uint scan,
        byte[] state,StringBuilder output,int size,uint flags,IntPtr layout);
    [DllImport("user32.dll")] static extern uint MapVirtualKeyEx(uint key,uint mode,IntPtr layout);

    internal static string Caption(int key, IntPtr window)
    {
        if ((GetAsyncKeyState(17)&0x8000)!=0 || (GetAsyncKeyState(18)&0x8000)!=0 ||
            (GetAsyncKeyState(91)&0x8000)!=0 || (GetAsyncKeyState(92)&0x8000)!=0) return null;
        switch(key) {
            case 8:return "⌫"; case 9:return "⇥"; case 13:return "↵"; case 32:return "␣";
            case 37:return "←"; case 38:return "↑"; case 39:return "→"; case 40:return "↓";
        }
        uint pid;
        var layout=GetKeyboardLayout(GetWindowThreadProcessId(window,out pid));
        var state=new byte[256];
        state[16]=(byte)((GetAsyncKeyState(16)&0x8000)!=0?128:0);
        state[20]=(byte)(GetKeyState(20)&1);
        var result=new StringBuilder(8);
        // Flag 4 leaves the foreground application's dead-key buffer untouched.
        int n=ToUnicodeEx((uint)key,MapVirtualKeyEx((uint)key,0,layout),state,result,result.Capacity,4,layout);
        return n==1 && !Char.IsControl(result[0]) ? result.ToString(0,1) : null;
    }
}
