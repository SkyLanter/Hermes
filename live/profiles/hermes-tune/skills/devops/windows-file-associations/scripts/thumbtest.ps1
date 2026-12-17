param([Parameter(ValueFromRemainingArguments=$true)][string[]]$Files)
# Probe real Explorer thumbnails through IShellItemImageFactory (the same path thumbcache uses).
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File thumbtest.ps1 <file> [<file> ...]
# Prints "<name>  OK <w>x<h>" or "<name>  FAIL <hr/exception>".

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

public static class ShellThumb {
  [StructLayout(LayoutKind.Sequential)] public struct SIZE { public int cx; public int cy; }
  [Flags] public enum SIIGBF { RESIZETOFIT=0, BIGGERSIZEOK=1, MEMORYONLY=2, ICONONLY=4, THUMBNAILONLY=8, INCACHEONLY=16 }

  [ComImport, Guid("bcc18b79-ba16-442f-80c4-8a59c30c463b"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IShellItemImageFactory { int GetImage(SIZE size, SIIGBF flags, out IntPtr phbm); }

  [DllImport("shell32.dll", CharSet=CharSet.Unicode, PreserveSig=false)]
  static extern void SHCreateItemFromParsingName(string path, IntPtr pbc, ref Guid riid, [MarshalAs(UnmanagedType.Interface)] out object shellItem);

  [StructLayout(LayoutKind.Sequential)] public struct BITMAP { public int bmType, bmWidth, bmHeight, bmWidthBytes; public ushort bmPlanes, bmBitsPixel; public IntPtr bmBits; }
  [DllImport("gdi32.dll")] static extern int GetObject(IntPtr hgdiobj, int cbBuffer, out BITMAP lpvObject);
  [DllImport("gdi32.dll")] static extern bool DeleteObject(IntPtr hObject);

  public static string Probe(string path, int size) {
    try {
      Guid iid = new Guid("bcc18b79-ba16-442f-80c4-8a59c30c463b");
      object o;
      SHCreateItemFromParsingName(path, IntPtr.Zero, ref iid, out o);
      var f = (IShellItemImageFactory)o;
      IntPtr hbm;
      int hr = f.GetImage(new SIZE{cx=size,cy=size}, SIIGBF.THUMBNAILONLY | SIIGBF.BIGGERSIZEOK, out hbm);
      if (hr != 0) return "FAIL hr=0x" + hr.ToString("X8");
      if (hbm == IntPtr.Zero) return "FAIL null-hbitmap";
      BITMAP bm;
      GetObject(hbm, Marshal.SizeOf(typeof(BITMAP)), out bm);
      DeleteObject(hbm);
      if (bm.bmWidth <= 0) return "FAIL zero-size";
      return "OK " + bm.bmWidth + "x" + bm.bmHeight;
    } catch (Exception e) {
      return "FAIL " + e.GetType().Name + ": " + e.Message.Replace("\r"," ").Replace("\n"," ");
    }
  }
}
"@

foreach ($f in $Files) {
  if (-not (Test-Path $f)) { Write-Output ("{0,-46} MISSING" -f (Split-Path $f -Leaf)); continue }
  $r = [ShellThumb]::Probe((Resolve-Path $f).Path, 256)
  Write-Output ("{0,-46} {1}" -f (Split-Path $f -Leaf), $r)
}
