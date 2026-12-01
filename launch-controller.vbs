' launch-controller.vbs -- Silent startup chain: mount rclone, wait, then launch GUI
' Runs start-rclone-mount.ps1 via hidden PowerShell, waits for mount to complete,
' then launches run.bat (the watchdog) via hidden shell.Run -- no cmd windows.
'
' This is the canonical launcher. Everything is derived from this script's own
' folder, and the interpreter is FOUND, never hardcoded (portable runtime ships
' first). NOTE: this file MUST stay ASCII-safe -- VBScript string quoting is
' fragile, so the launch command lines build their quotes with Chr(34) instead
' of embedded double-quote pairs.

Option Explicit

Dim fso, shell, root
Set fso   = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
root = fso.GetParentFolderName(WScript.ScriptFullName)

' -- Find a pythonw.exe, first hit wins -----------------------------------
' 1. portable runtime shipped inside the dist, at the folder ROOT
'    (the layout the portable dist actually ships: pythonw.exe beside run.bat)
' 2. portable runtime under runtime\python\ (build-release.ps1's layout)
' 3. known install locations (miniconda first -- this dev machine)
' Both in-folder layouts are probed because both have shipped; without the
' root probe the launcher quits silently on a machine with no installed Python.
Function FindPythonw()
    Dim cand, candidates, p
    FindPythonw = ""
    cand = root & "\pythonw.exe"
    If fso.FileExists(cand) Then
        FindPythonw = cand
        Exit Function
    End If
    cand = root & "\runtime\python\pythonw.exe"
    If fso.FileExists(cand) Then
        FindPythonw = cand
        Exit Function
    End If
    candidates = Array( _
        "C:\ProgramData\miniconda3\pythonw.exe", _
        "C:\Program Files\Python313\pythonw.exe", _
        "C:\Program Files\Python312\pythonw.exe", _
        "C:\Python313\pythonw.exe", _
        "C:\Python312\pythonw.exe")
    For Each p In candidates
        If fso.FileExists(p) Then
            FindPythonw = p
            Exit Function
        End If
    Next
End Function

' === Paths (relative to this script) ===
Dim ps1Script, runBat, pythonwExe
ps1Script   = root & "\start-rclone-mount.ps1"
runBat      = root & "\run.bat"
pythonwExe  = FindPythonw()

' No interpreter anywhere -> nothing to launch. Quit non-zero; in a Startup
' context this stays silent by design.
If pythonwExe = "" Then WScript.Quit 2

' === Step 1: Mount rclone + start Plex Media Server (silent, wait for completion) ===
' Build the quoted -File argument with Chr(34) (the " character) so the command
' line is "powershell.exe ... -File "M:\...\start-rclone-mount.ps1"".
Dim cmdLine, intExitCode
cmdLine = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File " & Chr(34) & ps1Script & Chr(34)
intExitCode = shell.Run(cmdLine, 0, True)

' === Step 2: Launch the GUI only if mount succeeded ===
' Launch run.bat HIDDEN (window style 0): it is a watchdog that starts
' pythonw itself and auto-restarts the GUI after a crash (any exit code other
' than 0 or 2). The Qt window is shown by the app itself (win.show/raise/
' requestActivate in app/main.py), so a hidden launcher window does not hide
' the GUI.
If intExitCode = 0 Then
    shell.Run Chr(34) & runBat & Chr(34), 0, False
End If
