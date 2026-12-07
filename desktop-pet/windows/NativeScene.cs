using System;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;

internal sealed class NativeScene : IDisposable
{
    internal const int Width = 520, Height = 476;
    [DllImport("kernel32", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern IntPtr LoadLibraryW(string path);
    [DllImport("kernel32", CharSet=CharSet.Ansi, ExactSpelling=true)]
    static extern IntPtr GetProcAddress(IntPtr library,string function);
    [DllImport("kernel32")] static extern bool FreeLibrary(IntPtr library);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate void Init();
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate IntPtr Pixels();
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int Active();
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int Step(float dt,float x,float y,int drag,int shield,int key);
    readonly string file = Path.Combine(Path.GetTempPath(),"TTK-Goat-"+Guid.NewGuid().ToString("N")+".dll");
    IntPtr library;
    Pixels pixels;
    Active active;
    Step step;
    internal readonly WriteableBitmap Image = new WriteableBitmap(Width,Height,96,96,PixelFormats.Pbgra32,null);
    internal int ActiveKey { get { return active(); } }
    T Bind<T>(string name) where T:class
    {
        var address = GetProcAddress(library,name);
        if (address==IntPtr.Zero) throw new EntryPointNotFoundException(name);
        return (T)(object)Marshal.GetDelegateForFunctionPointer(address,typeof(T));
    }
    internal NativeScene()
    {
        try {
            using (var stream=Assembly.GetExecutingAssembly().GetManifestResourceStream("TTKScene.dll"))
            using (var output=new FileStream(file,FileMode.CreateNew,FileAccess.Write,FileShare.None))
                stream.CopyTo(output);
            library=LoadLibraryW(file);
            if(library==IntPtr.Zero) throw new System.ComponentModel.Win32Exception();
            pixels=Bind<Pixels>("pet_pixels"); active=Bind<Active>("pet_active_key");
            step=Bind<Step>("pet_step"); Bind<Init>("pet_init")(); Present();
        } catch { Dispose(); throw; }
    }
    void Present()
    {
        Image.WritePixels(new Int32Rect(0,0,Width,Height),pixels(),Width*Height*4,Width*4);
    }
    internal bool Update(float dt,Point pointer,bool drag,bool shield,int key)
    {
        int result=step(dt,(float)pointer.X,(float)pointer.Y,drag?1:0,shield?1:0,key);
        Present(); return result!=0;
    }
    public void Dispose()
    {
        if(library!=IntPtr.Zero){ FreeLibrary(library); library=IntPtr.Zero; }
        if(File.Exists(file)) File.Delete(file);
    }
}
