# build-release.ps1 - reproducible LANflix dist builder (release-plan §6).
#
# Assembles a release-ready LANflix\ folder and zips it. Output goes to
# M:\PLEX\For Release\ by default (the shipping folder):
#
#   For Release\LANflix\               <- double-click LANflix.exe
#   For Release\LANflix-<ver>-win64.zip
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File build-release.ps1 [-EmbeddableZip <path>] [-RcloneExe <path>] [-SkipZip] [-KeepTree]
#
# NO DOWNLOADS ARE PERFORMED. The embeddable Python zip is a MANUAL input:
# download it yourself from https://www.python.org/downloads/windows/ and pass
# its path. Without it the dist falls back to an installed pythonw.exe.
#
# rclone.exe is bundled when one can be found locally (detect_rclone() prefers
# the bundled copy). Source order: -RcloneExe -> a running rclone.exe process ->
# WinGet Packages real-install dir -> Get-Command (PATH). WinGet shim stubs
# (…\WinGet\Links\, ~0-byte redirectors) are never bundled.
#
# PAYLOAD PRUNING (Phase 2): pyside6_deps ships the full PySide6 wheel (~1.3 GB
# locally, 648 MB without the nested duplicate — see $PruneDirs/$PruneFiles).
# LANflix imports only QtQuick, QtQuick.Controls.Basic and QtQuick.Layouts, so
# WebEngine, 3D, Charts, Designer and friends are stripped. Exclusions are
# applied to the STAGED COPY ONLY — never to the source tree — because the
# source pyside6_deps is shared with the running production app.

param(
    [string]$EmbeddableZip = "",
    [string]$RcloneExe = "",
    [string]$OutRoot = "M:\PLEX\For Release",
    [switch]$SkipZip,
    [switch]$KeepTree
)

$ErrorActionPreference = "Stop"
$devRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$stage   = Join-Path $OutRoot "LANflix"
$distDir = $OutRoot

function Step($m) { Write-Host "[build] $m" }

# ── 1. gates ─────────────────────────────────────────────────────────────
Step "compile gate: app/*.py"
$py = "C:\ProgramData\miniconda3\python.exe"
if (-not (Test-Path $py)) { $py = (Get-Command python.exe).Source }
& $py -m py_compile (Get-ChildItem (Join-Path $devRoot "app") -Filter *.py).FullName
if ($LASTEXITCODE -ne 0) { throw "py_compile FAILED - build aborted" }

$version = (Select-String -Path (Join-Path $devRoot "app\__init__.py") -Pattern '__version__\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
Step "LANflix version $version"

# ── 2. assemble the tree ─────────────────────────────────────────────────
Step "staging -> $stage"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stage | Out-Null

Step "copying app/ (excluding __pycache__)"
robocopy (Join-Path $devRoot "app") (Join-Path $stage "app") /MIR /XD __pycache__ /NFL /NDL /NJH /NJS | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy app/ failed ($LASTEXITCODE)" }

# ── 2a. pyside6_deps with pruning (Phase 2) ──────────────────────────────
# The source tree is a symlink to the SHARED production copy. We copy it and
# strip the staged copy; the source is never modified, so the running app and
# the selftest keep working against the full wheel.
Step "copying pyside6_deps/ (large, one-time)"
robocopy (Join-Path $devRoot "pyside6_deps") (Join-Path $stage "pyside6_deps") /MIR /XD __pycache__ /NFL /NDL /NJH /NJS | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy pyside6_deps/ failed ($LASTEXITCODE)" }
$before = (Get-ChildItem (Join-Path $stage "pyside6_deps") -Recurse -File -ErrorAction SilentlyContinue |
    Measure-Object -Property Length -Sum).Sum / 1MB

$psd = Join-Path $stage "pyside6_deps"

# Directories removed wholesale. resources/ is 100% QtWebEngine payload
# (icudtl.dat, v8 snapshot, qtwebengine .pak files); the qml/ modules below are
# for Qt features LANflix never imports.
# NOTE (2026-10-21): these paths are relative to the pyside6_deps folder, and
# the real layout is pyside6_deps\{PySide6,bin,shiboken6,...} — the
# payload dirs live INSIDE PySide6\. The first version of this list shipped
# "resources"/"translations"/... without the PySide6\ prefix, so the biggest
# prunes silently no-op'd (Test-Path false → counted, never removed) and the
# dist kept shipping ~170 MB of WebEngine payload and locales. Verified
# against the shipped zip, not the claim.
$PruneDirs = @(
    # A full copy of pyside6_deps nested INSIDE itself (~648 MB). It is a
    # recursive-copy accident in the source tree, nothing imports it, and
    # robocopy /MIR faithfully duplicates it into every dist. Removing it from
    # the staged copy is the single largest win. (Not removed from the source:
    # that tree is shared with the running production app.)
    "pyside6_deps",
    "PySide6\resources",            # 100% WebEngine: icudtl.dat + v8 + pak
    "PySide6\translations",         # Qt/Designer/Assistant UI strings, all locales
    "PySide6\include",              # C/C++ headers for compiling against Qt
    "PySide6\typesystems",          # Qt for Python type descriptions
    "PySide6\glue",                 # signature-generation support
    "PySide6\scripts",              # Qt for Python helper scripts
    "PySide6\metatypes",            # build-time type descriptions
    "PySide6\doc",                  # bundled Qt documentation
    "PySide6\qml\QtWebEngine", "PySide6\qml\QtWebChannel", "PySide6\qml\QtWebView",
    "PySide6\qml\Qt3D", "PySide6\qml\QtQuick3D", "PySide6\qml\QtCharts",
    "PySide6\qml\QtDataVisualization", "PySide6\qml\QtGraphs",
    "PySide6\qml\QtLocation", "PySide6\qml\QtPositioning",
    "PySide6\qml\QtMultimedia", "PySide6\qml\QtTextToSpeech",
    "PySide6\qml\QtSensors", "PySide6\qml\QtScxml",
    "PySide6\qml\QtRemoteObjects", "PySide6\qml\QtWebSockets",
    "PySide6\qml\QtTest", "PySide6\qml\Qt5Compat",
    "PySide6\plugins\webview", "PySide6\plugins\designer",
    "PySide6\plugins\assetimporters", "PySide6\plugins\geometryloaders",
    "PySide6\plugins\geoservices", "PySide6\plugins\position",
    "PySide6\plugins\sceneparsers", "PySide6\plugins\sensors",
    "PySide6\plugins\texttospeech", "PySide6\plugins\scxmldatamodel",
    "PySide6\plugins\renderers", "PySide6\plugins\renderplugins",
    "PySide6\plugins\multimedia", "PySide6\plugins\canbus",
    "PySide6\plugins\qmllint", "PySide6\plugins\qmltooling",
    "PySide6\plugins\sqldrivers", "PySide6\plugins\imageformats",
    "PySide6\plugins\platforminputcontexts", "PySide6\plugins\tls"
)

# Individual files removed (largest first).
$PruneFiles = @(
    "PySide6\Qt6WebEngineCore.dll", "PySide6\Qt6WebEngineQuick.dll",
    "PySide6\Qt6WebEngineQuickDelegatesQml.dll", "PySide6\Qt6WebEngineWidgets.dll",
    "PySide6\Qt6Pdf.dll", "PySide6\Qt6PdfWidgets.dll", "PySide6\Qt6PdfQuick.dll",
    "PySide6\Qt6Designer.dll", "PySide6\Qt6DesignerComponents.dll",
    "PySide6\Qt6ShaderTools.dll", "PySide6\Qt6QmlCompiler.dll",
    "PySide6\Qt6Graphs.dll", "PySide6\Qt6Charts.dll", "PySide6\Qt6ChartsQml.dll",
    "PySide6\Qt6DataVisualization.dll", "PySide6\Qt6DataVisualizationQml.dll",
    "PySide6\Qt6Location.dll", "PySide6\Qt6Positioning.dll", "PySide6\Qt6PositioningQuick.dll",
    "PySide6\Qt6Multimedia.dll", "PySide6\Qt6MultimediaQuick.dll",
    "PySide6\Qt6TextToSpeech.dll", "PySide6\Qt6Sensors.dll", "PySide6\Qt6SensorsQuick.dll",
    "PySide6\Qt6Scxml.dll", "PySide6\Qt6ScxmlQml.dll", "PySide6\Qt6StateMachine.dll",
    "PySide6\Qt6StateMachineQml.dll", "PySide6\Qt6RemoteObjects.dll",
    "PySide6\Qt6RemoteObjectsQml.dll", "PySide6\Qt6WebSockets.dll",
    "PySide6\Qt6WebChannel.dll", "PySide6\Qt6WebChannelQuick.dll",
    "PySide6\Qt6WebView.dll", "PySide6\Qt6WebViewQuick.dll",
    "PySide6\Qt6Sql.dll", "PySide6\Qt6Test.dll", "PySide6\Qt6OpenGLWidgets.dll",
    "PySide6\Qt6Quick3D.dll", "PySide6\Qt63DCore.dll", "PySide6\Qt63DRender.dll",
    "PySide6\Qt63DExtras.dll", "PySide6\Qt63DAnimation.dll", "PySide6\Qt63DInput.dll",
    "PySide6\Qt63DLogic.dll", "PySide6\Qt63DQuick.dll",
    "PySide6\Qt6QuickControls2Imagine.dll", "PySide6\Qt6QuickControls2Material.dll",
    "PySide6\Qt6QuickControls2Universal.dll", "PySide6\Qt6QuickControls2Fusion.dll",
    "PySide6\Qt6QuickControls2FluentWinUI3.dll", "PySide6\Qt6QuickControls2WindowsStyleImpl.dll",
    "PySide6\Qt6QuickControls2FusionStyleImpl.dll", "PySide6\Qt6QuickControls2ImagineStyleImpl.dll",
    "PySide6\Qt6QuickControls2MaterialStyleImpl.dll",
    "PySide6\Qt6QuickControls2UniversalStyleImpl.dll",
    "PySide6\Qt6QuickControls2MacOSStyleImpl.dll",
    "PySide6\Qt6QuickControls2iOSStyleImpl.dll",
    "PySide6\Qt6QuickControls2FluentWinUI3StyleImpl.dll",
    "bin\pyside6-designer.exe", "bin\pyside6-assistant.exe", "bin\pyside6-linguist.exe",
    "bin\pyside6-lupdate.exe", "bin\pyside6-lrelease.exe", "bin\pyside6-deploy.exe",
    "bin\pyside6-genpyi.exe", "bin\pyside6-balsam.exe", "bin\pyside6-balsamui.exe",
    "bin\pyside6-metaobjectdump.exe", "bin\pyside6-qmlformat.exe",
    "bin\pyside6-qmltyperegistrar.exe", "bin\pyside6-qmllint.exe"
)

# Wildcard patterns (filename globs under PySide6\) — satellite families the
# exact-name list above missed (Qt6Quick3D*/Qt63D*/Qt6Graphs* satellites) and
# the ffmpeg libs that only back the already-pruned Multimedia modules.
$PrunePatterns = @(
    "Qt6Graphs*.dll", "Qt6Quick3D*.dll", "Qt63D*.dll",
    "Qt6Charts*.dll", "Qt6DataVisualization*.dll", "Qt6Multimedia*.dll",
    "Qt6TextToSpeech*.dll", "Qt6Pdf*.dll",
    # NOTE: Qt6QuickTimeline*, Qt6QuickEffects, Qt6QuickShapes and Qt6Svg are
    # deliberately NOT pruned — the Basic style's QML (QtQuick.Templates /
    # Controls.2) may import Shapes/Timeline at runtime, and the win is a few
    # MB. What IS listed here is provably dead for this app.
    "Qt6Labs*.dll", "Qt6Lottie*.dll", "Qt6QuickVectorImage*.dll",
    "Qt6QuickParticles.dll", "Qt6QuickWidgets.dll", "Qt6Bluetooth.dll",
    "Qt6Nfc.dll", "Qt6SerialBus.dll", "Qt6SerialPort.dll", "Qt6SpatialAudio.dll",
    "Qt6VirtualKeyboard*.dll", "Qt6Help.dll", "Qt6HttpServer.dll", "Qt6Xml.dll",
    "Qt6UiTools.dll",
    "Qt6QuickControls2Imagine*.dll", "Qt6QuickControls2Material*.dll",
    "Qt6QuickControls2Universal*.dll", "Qt6QuickControls2Fusion*.dll",
    "Qt6QuickControls2FluentWinUI3*.dll", "Qt6QuickControls2iOSStyleImpl.dll",
    "Qt6QuickControls2MacOSStyleImpl.dll",
    "avcodec-*.dll", "avformat-*.dll", "avutil-*.dll",
    "swresample-*.dll", "swscale-*.dll",
    "QtWebEngineProcess.exe", "assistant.exe", "balsam.exe", "balsamui.exe",
    "designer.exe", "linguist.exe", "lrelease.exe", "lupdate.exe"
)

$removed = 0
$missed = 0
foreach ($d in $PruneDirs) {
    $p = Join-Path $psd $d
    if (Test-Path -LiteralPath $p) { Remove-Item $p -Recurse -Force -ErrorAction SilentlyContinue; $removed++ }
    else { $missed++; Write-Host "[build] prune dir NOT FOUND (pattern wrong?): $d" }
}
foreach ($f in $PruneFiles) {
    $p = Join-Path $psd $f
    if (Test-Path -LiteralPath $p) { Remove-Item $p -Force -ErrorAction SilentlyContinue; $removed++ }
    else { $missed++; Write-Host "[build] prune file NOT FOUND (pattern wrong?): $f" }
}
# Loud, counted wildcard pass: every pattern must match at least one file.
foreach ($pat in $PrunePatterns) {
    $hits = @(Get-ChildItem -LiteralPath (Join-Path $psd "PySide6") -Filter $pat -File -ErrorAction SilentlyContinue)
    if ($hits.Count -eq 0) { $missed++; Write-Host "[build] prune pattern matched nothing (already gone via exact list?): $pat"; continue }
    foreach ($h in $hits) { Remove-Item -LiteralPath $h.FullName -Force -ErrorAction SilentlyContinue }
    $removed++
}
# Empirically-derived live set (tested against the staged tree): the app
# imports five modules (Core/Gui/Qml/Quick/Widgets), but the BINDINGS form a
# Python-level dependency chain — importing QtQml raises
# "libshiboken: could not import module 'PySide6.QtNetwork'" without
# QtNetwork.pyd, and QtQuick likewise needs QtOpenGL. Keep the closure.
$KeepPyd = @("QtCore", "QtGui", "QtQml", "QtQuick", "QtWidgets", "QtNetwork", "QtOpenGL")
$pydDir = Join-Path $psd "PySide6"
foreach ($pyd in @(Get-ChildItem -LiteralPath $pydDir -Filter "Qt*.pyd" -File -ErrorAction SilentlyContinue)) {
    $base = $pyd.BaseName
    if ($KeepPyd -contains $base) { continue }
    Remove-Item -LiteralPath $pyd.FullName -Force -ErrorAction SilentlyContinue
    $pyi = Join-Path $pydDir ($base + ".pyi")
    if (Test-Path -LiteralPath $pyi) { Remove-Item -LiteralPath $pyi -Force -ErrorAction SilentlyContinue }
    $removed++
}
# Corresponding leftover C++ DLLs for the same dead modules are already gone;
# but a few module DLLs (Network/Svg/etc.) have no kept importer either — leave
# those DLLs (cheap, and Qt links them transitively), only the bindings go.

# Remove now-empty plugin dirs so the tree stays tidy.
Get-ChildItem (Join-Path $psd "PySide6\plugins") -Directory -ErrorAction SilentlyContinue |
    Where-Object { @(Get-ChildItem $_.FullName -Recurse -File -ErrorAction SilentlyContinue).Count -eq 0 } |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

$after = (Get-ChildItem $psd -Recurse -File -ErrorAction SilentlyContinue |
    Measure-Object -Property Length -Sum).Sum / 1MB
Step ("pruned pyside6_deps: {0:N0} MB -> {1:N0} MB ({2} entries removed)" -f $before, $after, $removed)

# ── 2b. entry points + boot chain ────────────────────────────────────────
Step "entry points + boot chain"
foreach ($f in @("plex-controller.pyw", "launch-controller.vbs", "run.bat",
                 "run-watchdog.ps1", "start-rclone-mount.ps1")) {
    $src = Join-Path $devRoot $f
    if (-not (Test-Path $src)) { throw "missing boot-chain file: $f" }
    Copy-Item $src (Join-Path $stage $f)
}

# ── 2c. LANflix.exe launcher stub (Phase 1) ──────────────────────────────
# /target:winexe -> GUI subsystem, so double-clicking never flashes a console.
# Built with the in-box .NET Framework csc.exe (C# 5 only - keep the source
# free of newer syntax). NOTE: use '-' flags, not '/', so Git Bash does not
# rewrite them as paths.
Step "compiling LANflix.exe launcher stub"
$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) { $csc = "C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe" }
if (-not (Test-Path $csc)) { throw "no csc.exe found - cannot build LANflix.exe" }
$cs = Join-Path $devRoot "tools\LANflixLauncher.cs"
$exeOut = Join-Path $stage "LANflix.exe"
# /win32icon: gives the FILE an icon. Without it csc emits an icon-less exe, so
# Explorer, the taskbar and any shortcut showed a generic blank page — the app
# looked unbranded even though the in-app mark (app/tray.py::app_icon) was fine.
# assets/LANflix.ico is generated from that same painted design by
# tools/make_icon.py and committed, so a build needs no extra toolchain.
$ico = Join-Path $devRoot "assets\LANflix.ico"
$icoArg = @()
if (Test-Path $ico) { $icoArg = @("/win32icon:$ico") }
else { Write-Host "[build] WARNING: assets\LANflix.ico missing - exe will have no icon" }
& $csc -target:winexe -out:$exeOut -optimize+ -nologo @icoArg $cs
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $exeOut)) { throw "LANflix.exe compile FAILED" }
Step "  LANflix.exe ($([math]::Round((Get-Item $exeOut).Length / 1KB)) KB$(if ($icoArg) { ', icon embedded' }))"

# ── 2d. bundle rclone.exe (release-plan §3) ──────────────────────────────
# detect_rclone() prefers <dist>\rclone\rclone.exe, so bundling makes the dist
# self-contained. No downloads: the source is a LOCAL exe, verified with
# `rclone version` (same trust rule as the app).
function Test-RcloneCandidate([string]$exe) {
    if (-not $exe -or -not (Test-Path $exe)) { return $false }
    if ("$exe" -like "*\Microsoft\WinGet\Links\*") { return $false }   # ~0-byte stub
    try {
        # Read $LASTEXITCODE immediately after the native call: reading it after
        # a `| Select-Object` pipeline leaves it empty and silently rejects a
        # perfectly good exe.
        $out = & $exe version 2>&1
        $code = $LASTEXITCODE
        $first = ($out | Select-Object -First 1)
        return ($code -eq 0 -and "$first" -match "rclone v")
    } catch { return $false }
}

$rcloneSrc = ""
if ($RcloneExe -ne "" -and (Test-RcloneCandidate $RcloneExe)) { $rcloneSrc = $RcloneExe }
if (-not $rcloneSrc) {
    $live = Get-CimInstance Win32_Process -Filter "Name='rclone.exe'" -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty ExecutablePath
    if ($live -and (Test-RcloneCandidate $live)) { $rcloneSrc = $live }
}
if (-not $rcloneSrc) {
    $pkgRoot = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
    if (Test-Path $pkgRoot) {
        foreach ($pd in (Get-ChildItem -Path $pkgRoot -Directory -Filter "Rclone*" -ErrorAction SilentlyContinue)) {
            $cand = Get-ChildItem -Path $pd.FullName -Filter "rclone.exe" -Recurse -File -ErrorAction SilentlyContinue |
                Where-Object { $_.FullName -notlike "*\WinGet\Links\*" } |
                Select-Object -First 1 -ExpandProperty FullName
            if ($cand -and (Test-RcloneCandidate $cand)) { $rcloneSrc = $cand; break }
        }
    }
}
if (-not $rcloneSrc) {
    $cmd = Get-Command rclone.exe -ErrorAction SilentlyContinue
    if ($cmd -and (Test-RcloneCandidate $cmd.Source)) { $rcloneSrc = $cmd.Source }
}

if ($rcloneSrc) {
    Step "bundling rclone: $rcloneSrc"
    $rd = Join-Path $stage "rclone"
    New-Item -ItemType Directory -Force -Path $rd | Out-Null
    Copy-Item $rcloneSrc (Join-Path $rd "rclone.exe") -Force
    $rcloneDst = Join-Path $rd "rclone.exe"
    $sz = [math]::Round((Get-Item $rcloneDst).Length / 1MB)
    $ver = (& $rcloneDst version 2>&1 | Select-Object -First 1)
    if (-not ("$ver" -match "rclone v")) { throw "bundled rclone failed its version check" }
    Step "  bundled rclone.exe ($sz MB) - $ver"
} else {
    Step "NO local rclone found to bundle - dist will rely on the target machine's rclone (see README)"
}

# ── 2e. portable Python runtime (manual input, or copy the dev layout) ───
if ($EmbeddableZip -ne "") {
    if (-not (Test-Path $EmbeddableZip)) { throw "EmbeddableZip not found: $EmbeddableZip" }
    Step "embedding python runtime from $EmbeddableZip"
    $rt = Join-Path $stage "runtime\python"
    New-Item -ItemType Directory -Force -Path $rt | Out-Null
    Expand-Archive -Path $EmbeddableZip -DestinationPath $rt -Force
    if (-not (Test-Path (Join-Path $rt "pythonw.exe"))) {
        throw "embedded runtime has no pythonw.exe - wrong zip?"
    }
} else {
    # Fall back to the dev machine's portable layout (pythonw.exe + Lib + DLLs
    # at the folder root, as LANflix-Portable ships it) so the dist is
    # self-contained on a machine with no installed Python. Without this the
    # launcher would depend on miniconda being present.
    $srcPyw = Join-Path $devRoot "..\LANflix-Portable\pythonw.exe"
    $srcPyw = [System.IO.Path]::GetFullPath($srcPyw)
    if (Test-Path $srcPyw) {
        Step "copying portable Python runtime from the dev portable layout"
        $srcDir = Split-Path -Parent $srcPyw
        # Files use Copy-Item (robocopy rejects a single file as its source with
        # exit 16); directories use robocopy to skip __pycache__.
        #
        # The full root payload matters: the C extensions in DLLs\ link against
        # DLLs that live HERE, not in DLLs\. Copying only the python* files makes
        # the dist fail at import time (e.g. _ctypes -> ffi-8.dll), which the
        # smoke test catches but a partial copy would otherwise ship.
        foreach ($f in @(
                "pythonw.exe", "python.exe", "python3.dll", "python313.dll",
                "ffi.dll", "ffi-8.dll", "zlib.dll", "ucrtbase.dll",
                "vcruntime140.dll", "vcruntime140_1.dll", "concrt140.dll")) {
            $s = Join-Path $srcDir $f
            if (Test-Path $s) { Copy-Item $s (Join-Path $stage $f) -Force }
            else { Step "  WARN: runtime file not found: $f" }
        }
        foreach ($d in @("Lib", "DLLs")) {
            $s = Join-Path $srcDir $d
            if (Test-Path $s) {
                robocopy $s (Join-Path $stage $d) /E /XD __pycache__ /NFL /NDL /NJH /NJS | Out-Null
                if ($LASTEXITCODE -ge 8) { throw "robocopy $d failed ($LASTEXITCODE)" }
            }
        }
        Step "  runtime staged at the folder root (pythonw.exe + Lib + DLLs)"
    } else {
        Step "NO portable runtime found - launcher will fall back to an installed pythonw.exe (see README)"
    }
}

# ── 3. version + readme ──────────────────────────────────────────────────
Set-Content -Path (Join-Path $stage "VERSION.txt") -Value "LANflix $version`r`nBuilt $(Get-Date -Format 'yyyy-MM-dd HH:mm')" -Encoding UTF8
Copy-Item (Join-Path $devRoot "docs\DIST-README.md") (Join-Path $stage "README.md")

# ── 4. smoke test ────────────────────────────────────────────────────────
# Runs under PLEXCTRL_SELFTEST=1, which the app already honors: it skips the
# single-instance mutex (so the test never collides with the production GUI),
# makes every rclone/Plex lifecycle call a no-op, and stops the poller and
# startup-heal threads. The QML load path is untouched, so the gui-debug.log
# gate is still a real test of the staged Qt payload. Because of that this
# always runs, instead of being skipped whenever the production GUI is up.
Step "smoke test (sandboxed: PLEXCTRL_SELFTEST=1)"
$pyw = Join-Path $stage "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = Join-Path $stage "runtime\python\pythonw.exe" }
if (-not (Test-Path $pyw)) { $pyw = "C:\ProgramData\miniconda3\pythonw.exe" }
$shim = Join-Path $stage "plex-controller.pyw"
$log = Join-Path $stage "gui-debug.log"
if (Test-Path $log) { Remove-Item $log -Force }

$env:PLEXCTRL_SELFTEST = "1"
try {
    Step "launching staged tree with $pyw"
    $p = Start-Process -FilePath $pyw -ArgumentList "`"$shim`"" -WindowStyle Hidden -PassThru
    $ok = $false
    foreach ($i in 1..45) {
        Start-Sleep -Seconds 1
        if ($p.HasExited) {
            Step "  test instance exited early (code $($p.ExitCode))"
            break
        }
        if ((Test-Path $log) -and
            (Select-String -Path $log -Pattern "Root objects: 1" -Quiet) -and
            (Select-String -Path $log -Pattern "Window shown" -Quiet) -and
            (Select-String -Path $log -Pattern "warnings: 0" -Quiet)) { $ok = $true; break }
    }
    # Kill ONLY the pid we started - never the production GUI.
    Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
} finally {
    Remove-Item Env:\PLEXCTRL_SELFTEST -ErrorAction SilentlyContinue
}

if (-not $ok) {
    if (Test-Path $log) {
        Step "  --- last gui-debug.log lines ---"
        Get-Content $log -Tail 25 | ForEach-Object { Step "  $_" }
    }
    throw "smoke test FAILED - gui-debug.log gate not met in 45 s"
}
Step "smoke test PASSED (Root objects: 1 / Window shown / warnings: 0; test instance stopped)"
if (-not $KeepTree) { Remove-Item $log -Force -ErrorAction SilentlyContinue }

# ── 5. clean build artifacts, then report + zip ──────────────────────────
# The smoke test (and any manual launch of the staged tree) creates runtime
# state that must NOT ship: a fresh install has to reach the welcome screen, so
# settings.json / mount-links.json are deliberately absent, and the logs and
# crash dumps are per-machine noise.
Step "cleaning build artifacts from the staged tree"
foreach ($junk in @("gui-debug.log", "run-watchdog.log", "rclone-mount.log",
                    "crash-stack.log", "settings.json", "mount-links.json",
                    "rclone-startup.log")) {
    $p = Join-Path $stage $junk
    if (Test-Path $p) { Remove-Item $p -Force -ErrorAction SilentlyContinue }
}
Get-ChildItem $stage -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

$total = (Get-ChildItem $stage -Recurse -File -ErrorAction SilentlyContinue |
    Measure-Object -Property Length -Sum).Sum / 1MB
Step ("dist folder: {0:N0} MB" -f $total)
$r = Get-ChildItem $stage -File | Sort-Object Name | Select-Object -ExpandProperty Name
Step ("  root: " + ($r -join ", "))

if (-not $SkipZip) {
    New-Item -ItemType Directory -Force -Path $distDir | Out-Null
    $zip = Join-Path $distDir "LANflix-$version-win64.zip"
    if (Test-Path $zip) { Remove-Item $zip -Force }
    Step "zipping -> $zip (this can take a few minutes)"
    Compress-Archive -Path $stage -DestinationPath $zip -CompressionLevel Optimal
    Step "zip done ($([math]::Round((Get-Item $zip).Length / 1MB)) MB)"
}

Step "BUILD COMPLETE: $stage"
