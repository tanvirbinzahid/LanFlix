// LANflixLauncher.cs — the LANflix.exe entry point.
//
// This is a deliberately tiny window-less stub. It does no application work
// of its own: it resolves its own folder and hands off to the existing, already
// tested boot chain (run.bat -> run-watchdog.ps1 -> portable pythonw). Keeping
// the logic in the scripts means there is exactly one boot path to maintain,
// and this stub cannot drift from it.
//
// Why a stub instead of a frozen bundle: the app needs Python + PySide6 on
// disk (~450 MB after pruning). Bundling that into a single file would mean
// unpacking it on every launch, which docs/release-plan.md §2 already rejected.
// A stub gives the double-clickable exe with no QML-plugin risk and no new
// toolchain.
//
// Build (done by build-release.ps1):
//   csc.exe /target:winexe /out:LANflix.exe /optimize+ LANflixLauncher.cs
//
// Compiled with C# 5 (the in-box csc.exe), so this file must stay free of
// string interpolation, expression-bodied members, and other newer syntax.

using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

static class LANflixLauncher
{
    [STAThread]
    static int Main(string[] args)
    {
        string root;
        try
        {
            root = Path.GetDirectoryName(
                System.Reflection.Assembly.GetExecutingAssembly().Location);
            if (string.IsNullOrEmpty(root) || !Directory.Exists(root))
            {
                root = AppDomain.CurrentDomain.BaseDirectory;
            }
        }
        catch (Exception)
        {
            root = AppDomain.CurrentDomain.BaseDirectory;
        }

        // Preferred path: the watchdog chain. run.bat brings up the hidden
        // PowerShell supervisor, which finds the portable pythonw, auto-restarts
        // the GUI after a crash, and treats exit 0/2 as "clean, do not restart".
        string bat = Path.Combine(root, "run.bat");
        if (File.Exists(bat))
        {
            return Launch("cmd.exe", "/c \"" + bat + "\"", root);
        }

        // Fallback: no watchdog present (e.g. a stripped build). Start the GUI
        // directly with whichever pythonw we can find, mirroring the probe order
        // in launch-controller.vbs.
        string shim = Path.Combine(root, "plex-controller.pyw");
        if (!File.Exists(shim))
        {
            Fail("LANflix could not find its application files.\r\n\r\n" +
                 "Expected run.bat or plex-controller.pyw next to LANflix.exe.\r\n" +
                 "Folder: " + root);
            return 2;
        }

        string pyw = FindPythonw(root);
        if (pyw == null)
        {
            Fail("LANflix could not find a Python runtime.\r\n\r\n" +
                 "Expected runtime\\python\\pythonw.exe inside this folder, or an " +
                 "installed Python 3.12/3.13.\r\nFolder: " + root);
            return 2;
        }
        return Launch(pyw, "\"" + shim + "\"", root);
    }

    // First hit wins. Both in-folder layouts are probed because the portable
    // dist has shipped the runtime at the folder ROOT (pythonw.exe beside
    // run.bat), while build-release.ps1 can also stage it under runtime\python.
    // Probing both keeps a single launcher correct for either layout.
    static string FindPythonw(string root)
    {
        string[] candidates = new string[]
        {
            Path.Combine(root, "pythonw.exe"),
            Path.Combine(root, @"runtime\python\pythonw.exe"),
            @"C:\ProgramData\miniconda3\pythonw.exe",
            @"C:\Program Files\Python313\pythonw.exe",
            @"C:\Program Files\Python312\pythonw.exe",
            @"C:\Python313\pythonw.exe",
            @"C:\Python312\pythonw.exe",
        };
        for (int i = 0; i < candidates.Length; i++)
        {
            if (File.Exists(candidates[i]))
            {
                return candidates[i];
            }
        }
        return null;
    }

    // Launch detached with no console window, so double-clicking the exe never
    // flashes a cmd box. The child outlives this stub.
    static int Launch(string exe, string arguments, string workingDir)
    {
        try
        {
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = exe;
            psi.Arguments = arguments;
            psi.WorkingDirectory = workingDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            Process.Start(psi);
            return 0;
        }
        catch (Exception ex)
        {
            Fail("LANflix failed to start.\r\n\r\n" + ex.Message);
            return 1;
        }
    }

    static void Fail(string message)
    {
        try
        {
            MessageBox.Show(message, "LANflix",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
        catch (Exception)
        {
            // No interactive session (e.g. launched by a service): nothing more
            // we can do, and we must not throw from a startup stub.
        }
    }
}
