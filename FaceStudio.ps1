param(
    [string]$TestSetupMode = "",
    [string]$TestUpdateManifestUrl = "",
    [switch]$TestUpdateOnly,
    [switch]$SkipUpdateCheck,
    [switch]$NoBrowser,
    [switch]$NoRelaunch,
    [int]$UpdatePort = 0
)

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

# Enable TLS 1.2 (and TLS 1.3 where supported by .NET) for GitHub & Epic HTTPS downloads
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 -bor 12288
} catch {
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 } catch {}
}

# Win32 helper: hidden UE desktop + Kill-On-Close Job Object + lightweight window focusing/tracking (zero WMI)
if (-not ([System.Management.Automation.PSTypeName]'HiddenDesktopLauncher').Type) {
    Add-Type @"
using System;
using System.Text;
using System.Runtime.InteropServices;

public static class HiddenDesktopLauncher {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct STARTUPINFO {
        public int cb;
        public string lpReserved;
        public string lpDesktop;
        public string lpTitle;
        public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
        public short wShowWindow, cbReserved2;
        public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
    }
    [StructLayout(LayoutKind.Sequential)]
    public struct PROCESS_INFORMATION {
        public IntPtr hProcess, hThread;
        public int dwProcessId, dwThreadId;
    }
    [StructLayout(LayoutKind.Sequential)]
    public struct JOBOBJECT_BASIC_LIMIT_INFORMATION {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize;
        public UIntPtr MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }
    [StructLayout(LayoutKind.Sequential)]
    public struct IO_COUNTERS {
        public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
        public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
    }
    [StructLayout(LayoutKind.Sequential)]
    public struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }

    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern IntPtr CreateDesktopW(string lpszDesktop, IntPtr lpszDevice, IntPtr pDevmode, uint dwFlags, uint dwDesiredAccess, IntPtr lpsa);
    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool CloseDesktop(IntPtr hDesktop);
    [DllImport("user32.dll")]
    public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")]
    public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetWindowTextW(IntPtr hWnd, StringBuilder lpString, int nMaxCount);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetWindowTextLengthW(IntPtr hWnd);
    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
    [DllImport("user32.dll")]
    public static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll")]
    public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")]
    public static extern bool BringWindowToTop(IntPtr hWnd);
    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")]
    public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
    [DllImport("kernel32.dll")]
    public static extern uint GetCurrentThreadId();
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool CreateProcessW(string app, string cmd, IntPtr pa, IntPtr ta, bool inherit, uint flags, IntPtr env, string cwd, ref STARTUPINFO si, out PROCESS_INFORMATION pi);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern uint ResumeThread(IntPtr hThread);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern IntPtr CreateJobObjectW(IntPtr lpJobAttributes, string lpName);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool SetInformationJobObject(IntPtr hJob, int infoClass, IntPtr lpInfo, uint cbInfoLength);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool AssignProcessToJobObject(IntPtr hJob, IntPtr hProcess);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool TerminateJobObject(IntPtr hJob, uint uExitCode);

    public static bool FocusStudioWindow() {
        IntPtr found = IntPtr.Zero;
        EnumWindows((hWnd, lParam) => {
            if (!IsWindowVisible(hWnd)) return true;
            int len = GetWindowTextLengthW(hWnd);
            if (len <= 0 || len > 512) return true;
            StringBuilder sb = new StringBuilder(len + 1);
            GetWindowTextW(hWnd, sb, sb.Capacity);
            string title = sb.ToString();
            if (title.StartsWith("Canvas Face Studio", StringComparison.OrdinalIgnoreCase) &&
                title.IndexOf("Visual Studio", StringComparison.OrdinalIgnoreCase) < 0 &&
                title.IndexOf("Notepad", StringComparison.OrdinalIgnoreCase) < 0 &&
                title.IndexOf("PowerShell", StringComparison.OrdinalIgnoreCase) < 0 &&
                title.IndexOf("Command Prompt", StringComparison.OrdinalIgnoreCase) < 0) {
                found = hWnd;
                return false;
            }
            return true;
        }, IntPtr.Zero);

        if (found == IntPtr.Zero) return false;

        if (IsIconic(found)) {
            ShowWindow(found, 9); // SW_RESTORE
        }
        IntPtr fg = GetForegroundWindow();
        uint dummy;
        uint curTid = GetCurrentThreadId();
        uint fgTid = fg != IntPtr.Zero ? GetWindowThreadProcessId(fg, out dummy) : 0;
        bool attached = false;
        try {
            if (fgTid != 0 && fgTid != curTid) {
                attached = AttachThreadInput(curTid, fgTid, true);
            }
            BringWindowToTop(found);
            SetForegroundWindow(found);
        } finally {
            if (attached) {
                AttachThreadInput(curTid, fgTid, false);
            }
        }
        return true;
    }

    public static bool HasVisibleWindowForPid(int targetPid) {
        if (targetPid <= 0) return false;
        bool found = false;
        EnumWindows((hWnd, lParam) => {
            if (!IsWindowVisible(hWnd)) return true;
            uint pid;
            GetWindowThreadProcessId(hWnd, out pid);
            if ((int)pid == targetPid) {
                if (GetWindowTextLengthW(hWnd) > 0) {
                    found = true;
                    return false;
                }
            }
            return true;
        }, IntPtr.Zero);
        return found;
    }

    public static int StartHidden(string cmdLine, string workDir, out IntPtr deskHandle, out IntPtr jobHandle) {
        const uint DESKTOP_ALL = 0x01FF | 0x000F0000;
        const uint CREATE_SUSPENDED = 0x00000004;
        const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000;
        const int JobObjectExtendedLimitInformation = 9;

        deskHandle = CreateDesktopW("mhfs_hidden_ue", IntPtr.Zero, IntPtr.Zero, 0, DESKTOP_ALL, IntPtr.Zero);
        if (deskHandle == IntPtr.Zero) throw new Exception("CreateDesktopW failed: " + Marshal.GetLastWin32Error());

        jobHandle = CreateJobObjectW(IntPtr.Zero, null);
        if (jobHandle != IntPtr.Zero) {
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            int len = Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
            IntPtr ptr = Marshal.AllocHGlobal(len);
            try {
                Marshal.StructureToPtr(info, ptr, false);
                SetInformationJobObject(jobHandle, JobObjectExtendedLimitInformation, ptr, (uint)len);
            } finally {
                Marshal.FreeHGlobal(ptr);
            }
        }

        STARTUPINFO si = new STARTUPINFO();
        si.cb = Marshal.SizeOf(typeof(STARTUPINFO));
        si.lpDesktop = "WinSta0\\mhfs_hidden_ue";
        PROCESS_INFORMATION pi;
        if (!CreateProcessW(null, cmdLine, IntPtr.Zero, IntPtr.Zero, false, CREATE_SUSPENDED, IntPtr.Zero, workDir, ref si, out pi)) {
            int err = Marshal.GetLastWin32Error();
            if (jobHandle != IntPtr.Zero) { CloseHandle(jobHandle); jobHandle = IntPtr.Zero; }
            CloseDesktop(deskHandle);
            deskHandle = IntPtr.Zero;
            throw new Exception("CreateProcessW failed: " + err);
        }
        if (jobHandle != IntPtr.Zero) {
            AssignProcessToJobObject(jobHandle, pi.hProcess);
        }
        ResumeThread(pi.hThread);
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
        return pi.dwProcessId;
    }

    public static void TerminateAndCloseJob(IntPtr jobHandle) {
        if (jobHandle == IntPtr.Zero) return;
        try { TerminateJobObject(jobHandle, 0); } catch {}
        try { CloseHandle(jobHandle); } catch {}
    }
}
"@
}

function Show-TopMostMessageBox(
    [string]$Message,
    [string]$Title = "Canvas Face Studio",
    [System.Windows.Forms.MessageBoxButtons]$Buttons = [System.Windows.Forms.MessageBoxButtons]::OK,
    [System.Windows.Forms.MessageBoxIcon]$Icon = [System.Windows.Forms.MessageBoxIcon]::Information
) {
    $owner = $null
    try {
        $owner = New-Object System.Windows.Forms.Form
        $owner.TopMost = $true
        $owner.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
        $owner.Size = New-Object System.Drawing.Size(1, 1)
        $owner.ShowInTaskbar = $false
        $owner.Opacity = 0
        $owner.Show()
        $owner.Activate()
        return [System.Windows.Forms.MessageBox]::Show($owner, $Message, $Title, $Buttons, $Icon)
    } catch {
        return [System.Windows.Forms.MessageBox]::Show($Message, $Title, $Buttons, $Icon)
    } finally {
        if ($owner) {
            try { $owner.Close() } catch {}
            try { $owner.Dispose() } catch {}
        }
    }
}

# Single-instance Windows Mutex (prevents spawning two competing UE 5.9 editors on double-click)
$script:AppMutex = $null
$script:MutexOwned = $false

function Release-SingleInstanceMutex {
    if ($script:AppMutex) {
        if ($script:MutexOwned) {
            try { $script:AppMutex.ReleaseMutex() } catch {}
            $script:MutexOwned = $false
        }
        try { $script:AppMutex.Dispose() } catch {}
        $script:AppMutex = $null
    }
}

$createdNewMutex = $false
$script:AppMutex = New-Object System.Threading.Mutex($false, "Local\CanvasFaceStudio_SingleInstance", [ref]$createdNewMutex)
$mutexWaitMs = if ($SkipUpdateCheck) { 3000 } else { 0 }
try {
    $script:MutexOwned = $script:AppMutex.WaitOne($mutexWaitMs, $false)
} catch [System.Threading.AbandonedMutexException] {
    $script:MutexOwned = $true
}

if (-not $script:MutexOwned) {
    $focused = $false
    for ($tryFocus = 0; $tryFocus -lt 4; $tryFocus++) {
        try {
            if ([HiddenDesktopLauncher]::FocusStudioWindow()) {
                $focused = $true
                break
            }
        } catch {}
        if ($tryFocus -lt 3) { Start-Sleep -Milliseconds 350 }
    }
    if ((-not $focused) -and (-not $NoBrowser)) {
        Show-TopMostMessageBox `
            -Message "Canvas Face Studio is already running.`r`n`r`nCheck your taskbar for the open studio window." `
            -Title "Canvas Face Studio" `
            -Buttons ([System.Windows.Forms.MessageBoxButtons]::OK) `
            -Icon ([System.Windows.Forms.MessageBoxIcon]::Information) | Out-Null
    }
    Release-SingleInstanceMutex
    exit 0
}

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$ScriptPath = $MyInvocation.MyCommand.Path
$UProject = Join-Path $Root "MetaHumanFaceStudio.uproject"
$BootHtml = Join-Path $Root "UI\boot.html"
$SetupHtml = Join-Path $Root "UI\setup.html"
$UpdateHtml = Join-Path $Root "UI\update.html"
$VersionFile = Join-Path $Root "version.json"
$UpdateConfigFile = Join-Path $Root "update_config.json"
$TmpDir = Join-Path $Root "Saved\FaceStudioTmp"
$LogsDir = Join-Path $Root "Saved\Logs"
$PendingUpdateFile = Join-Path $TmpDir "pending_update.json"
$SkippedUpdateFile = Join-Path $TmpDir "skipped_update.json"
$SwitchFile = Join-Path $TmpDir "switch_native.json"
$RevealFile = Join-Path $TmpDir "reveal_export.txt"
$ConfigFile = Join-Path $Root "ue_path.txt"

if (-not (Test-Path -LiteralPath $TmpDir)) {
    New-Item -ItemType Directory -Path $TmpDir -Force | Out-Null
}
if (-not (Test-Path -LiteralPath $LogsDir)) {
    New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null
}
if (Test-Path -LiteralPath $SwitchFile) {
    Remove-Item -LiteralPath $SwitchFile -Force -ErrorAction SilentlyContinue
}
if (Test-Path -LiteralPath $RevealFile) {
    Remove-Item -LiteralPath $RevealFile -Force -ErrorAction SilentlyContinue
}

# Shared thread-safe state for 1-click Epic Games Launcher auto-download
$script:EpicDlState = [hashtable]::Synchronized(@{
    dl_state = "idle"
    dl_pct   = 0
    dl_msg   = ""
})
$script:EpicDlPs = $null
$script:EpicDlAsync = $null

# Shared thread-safe state for non-blocking STA UnrealEditor.exe file picker
$script:PickerState = [hashtable]::Synchronized(@{
    active = $false
    picked = ""
    error  = ""
})
$script:PickerRs = $null
$script:PickerPs = $null
$script:PickerAsync = $null

# Background update check state (non-blocking after UE/boot launch)
$script:BgUpdatePs = $null
$script:BgUpdateAsync = $null

function ConvertTo-SafeVersion([string]$VerStr) {
    if (-not $VerStr) { return $null }
    $clean = $VerStr.Trim().TrimStart('v', 'V')
    $clean = ($clean -split '[-+]')[0]
    if ($clean -match '^\d+(\.\d+){1,3}$') {
        try { return [version]$clean } catch { return $null }
    }
    if ($clean -match '^\d+$') {
        try { return [version]"$clean.0" } catch { return $null }
    }
    return $null
}

function Get-LocalVersionString {
    if (Test-Path -LiteralPath $VersionFile) {
        try {
            $vObj = Get-Content -LiteralPath $VersionFile -Raw | ConvertFrom-Json
            if ($vObj -and $vObj.version) { return "$($vObj.version)".Trim() }
        } catch {}
    }
    return "4.0.0"
}

function Test-ValidSha256([string]$Sha) {
    if ([string]::IsNullOrWhiteSpace($Sha)) { return $false }
    return ($Sha.Trim() -match '^[0-9a-fA-F]{64}$')
}

function Test-SafeHttpsUrl([string]$Url, [switch]$AllowLoopbackHttp) {
    if ([string]::IsNullOrWhiteSpace($Url)) { return $false }
    $uri = $null
    if (-not [System.Uri]::TryCreate($Url.Trim(), [System.UriKind]::Absolute, [ref]$uri)) {
        return $false
    }
    if ($uri.Scheme -eq 'https' -and (-not [string]::IsNullOrWhiteSpace($uri.Host))) {
        return $true
    }
    if ($AllowLoopbackHttp -and $uri.Scheme -eq 'http' -and $uri.IsLoopback) {
        return $true
    }
    return $false
}

function ConvertTo-FileUri([string]$Path) {
    $full = [System.IO.Path]::GetFullPath($Path)
    if ($full -match '^([A-Za-z]):\\(.*)$') {
        $drive = $Matches[1]
        $rest = $Matches[2]
        $segs = @()
        if ($rest) {
            foreach ($s in ($rest -split '\\')) {
                $segs += [System.Uri]::EscapeDataString($s)
            }
        }
        return "file:///$($drive):/$($segs -join '/')"
    }
    $u = ([System.Uri]$full).AbsoluteUri
    return $u.Replace('#', '%23').Replace('?', '%3F')
}

function Invoke-FastJsonGet([string]$Url, [int]$TimeoutMs = 1500, [switch]$AllowLoopbackHttp) {
    $result = [PSCustomObject]@{
        ok            = $false
        status        = 0
        network_error = $false
        data          = $null
    }
    if (-not (Test-SafeHttpsUrl $Url -AllowLoopbackHttp:$AllowLoopbackHttp)) { return $result }
    try {
        $ver = Get-LocalVersionString
        $req = [System.Net.HttpWebRequest]::Create($Url.Trim())
        $req.Method = "GET"
        $req.Timeout = $TimeoutMs
        $req.ReadWriteTimeout = $TimeoutMs
        $req.UserAgent = "CanvasFaceStudio/$ver"
        $req.Accept = "application/json"
        $req.AllowAutoRedirect = $true
        $resp = $req.GetResponse()
        try {
            $result.status = [int]$resp.StatusCode
            $sr = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
            try {
                $raw = $sr.ReadToEnd()
            } finally {
                $sr.Dispose()
            }
        } finally {
            $resp.Close()
        }
        if ($raw) {
            $result.data = ($raw | ConvertFrom-Json)
            $result.ok = ($null -ne $result.data)
        }
    } catch [System.Net.WebException] {
        if ($null -ne $_.Exception.Response) {
            try { $result.status = [int]$_.Exception.Response.StatusCode } catch {}
            $result.network_error = $false
        } else {
            $result.network_error = $true
        }
    } catch {
        $result.network_error = $true
    }
    return $result
}

function Get-UnrealExeValidation([string]$ExePath) {
    if ([string]::IsNullOrWhiteSpace($ExePath)) {
        return [PSCustomObject]@{ valid = $false; reason = "No file selected." }
    }
    $cleanPath = $ExePath.Trim().Trim('"')
    if (-not (Test-Path -LiteralPath $cleanPath -PathType Leaf)) {
        return [PSCustomObject]@{ valid = $false; reason = "The selected file does not exist." }
    }
    $fileName = [System.IO.Path]::GetFileName($cleanPath)
    if ($fileName -ine "UnrealEditor.exe") {
        return [PSCustomObject]@{ valid = $false; reason = "Please pick UnrealEditor.exe inside your Unreal Engine 5.9 folder (not $fileName)." }
    }
    try {
        $win64Dir = Split-Path -Parent $cleanPath
        $binDir = Split-Path -Parent $win64Dir
        $engineDir = Split-Path -Parent $binDir
        if (([System.IO.Path]::GetFileName($win64Dir) -ine "Win64") -or
            ([System.IO.Path]::GetFileName($binDir) -ine "Binaries") -or
            ([System.IO.Path]::GetFileName($engineDir) -ine "Engine")) {
            return [PSCustomObject]@{ valid = $false; reason = "UnrealEditor.exe must be inside UE_5.9\Engine\Binaries\Win64\." }
        }
        $buildVerFile = Join-Path $engineDir "Build\Build.version"
        if (Test-Path -LiteralPath $buildVerFile -PathType Leaf) {
            try {
                $bv = Get-Content -LiteralPath $buildVerFile -Raw | ConvertFrom-Json
                if ($null -ne $bv.MajorVersion -and $null -ne $bv.MinorVersion) {
                    if ([int]$bv.MajorVersion -eq 5 -and [int]$bv.MinorVersion -eq 9) {
                        return [PSCustomObject]@{ valid = $true; reason = "" }
                    }
                    return [PSCustomObject]@{
                        valid  = $false
                        reason = "That installation is Unreal Engine $($bv.MajorVersion).$($bv.MinorVersion), but Canvas Face Studio requires Unreal Engine 5.9."
                    }
                }
            } catch {}
        }
        # Fallback to PE FileVersionInfo if Build.version is absent
        try {
            $fvi = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($cleanPath)
            if (($fvi.ProductMajorPart -eq 5 -and $fvi.ProductMinorPart -eq 9) -or
                ($fvi.FileMajorPart -eq 5 -and $fvi.FileMinorPart -eq 9)) {
                return [PSCustomObject]@{ valid = $true; reason = "" }
            }
            if ($fvi.ProductMajorPart -gt 0) {
                return [PSCustomObject]@{
                    valid  = $false
                    reason = "That UnrealEditor.exe reports version $($fvi.ProductMajorPart).$($fvi.ProductMinorPart), but Unreal Engine 5.9 is required."
                }
            }
        } catch {}
        return [PSCustomObject]@{ valid = $false; reason = "Could not confirm this is an Unreal Engine 5.9 installation." }
    } catch {
        return [PSCustomObject]@{ valid = $false; reason = "Invalid Unreal Engine folder structure." }
    }
}

function Test-ValidUnreal59Exe([string]$ExePath) {
    return (Get-UnrealExeValidation $ExePath).valid
}

function Find-UnrealEditor {
    if (Test-Path -LiteralPath $ConfigFile) {
        $saved = ""
        try { $saved = (Get-Content -LiteralPath $ConfigFile -Raw -ErrorAction SilentlyContinue).Trim().Trim('"') } catch {}
        if ($saved -and (Test-ValidUnreal59Exe $saved)) {
            return $saved
        }
        # Auto-reset stale or invalid ue_path.txt so automatic detection can recover
        Remove-Item -LiteralPath $ConfigFile -Force -ErrorAction SilentlyContinue
    }
    # 1. Epic LauncherInstalled.dat
    $datPath = Join-Path $env:ProgramData "Epic\UnrealEngineLauncher\LauncherInstalled.dat"
    if (Test-Path -LiteralPath $datPath) {
        try {
            $dat = Get-Content -LiteralPath $datPath -Raw | ConvertFrom-Json
            foreach ($item in $dat.InstallationList) {
                if ($item.AppName -eq "UE_5.9" -and $item.InstallLocation) {
                    $exe = Join-Path $item.InstallLocation "Engine\Binaries\Win64\UnrealEditor.exe"
                    if (Test-ValidUnreal59Exe $exe) { return $exe }
                }
            }
        } catch {}
    }
    # 2. Windows Registry (64-bit, WOW6432Node, HKCU)
    foreach ($rp in @(
        "HKLM:\SOFTWARE\EpicGames\Unreal Engine\5.9",
        "HKLM:\SOFTWARE\WOW6432Node\EpicGames\Unreal Engine\5.9",
        "HKCU:\SOFTWARE\EpicGames\Unreal Engine\5.9"
    )) {
        try {
            $inst = (Get-ItemProperty -Path $rp -ErrorAction SilentlyContinue).InstalledDirectory
            if ($inst) {
                $exe = Join-Path $inst "Engine\Binaries\Win64\UnrealEditor.exe"
                if (Test-ValidUnreal59Exe $exe) { return $exe }
            }
        } catch {}
    }
    # 3. Scan common Unreal install folders across all fixed drives
    $drives = Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Root -match '^[A-Za-z]:\\$' }
    foreach ($d in $drives) {
        foreach ($sub in @(
            "Program Files\Epic Games\UE_5.9\Engine\Binaries\Win64\UnrealEditor.exe",
            "Epic Games\UE_5.9\Engine\Binaries\Win64\UnrealEditor.exe",
            "Unreal Engine\UE_5.9\Engine\Binaries\Win64\UnrealEditor.exe",
            "UE_5.9\Engine\Binaries\Win64\UnrealEditor.exe"
        )) {
            $cand = Join-Path $d.Root $sub
            if (Test-ValidUnreal59Exe $cand) { return $cand }
        }
    }
    return $null
}

function Test-MetaHumanCoreData($UeExe) {
    if (-not $UeExe) { return $false }
    try {
        if (-not (Test-ValidUnreal59Exe $UeExe)) { return $false }
        $engineDir = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $UeExe))
        $presetDir = Join-Path $engineDir "Plugins\MetaHuman\MetaHumanCharacter\Content\Optional\Presets"
        if (-not (Test-Path -LiteralPath $presetDir -PathType Container)) { return $false }
        $firstAsset = Get-ChildItem -LiteralPath $presetDir -Filter "*.uasset" -File -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        return ($null -ne $firstAsset)
    } catch { return $false }
}

function Test-EpicLauncherInstalled {
    if (Test-Path "Registry::HKEY_CLASSES_ROOT\com.epicgames.launcher\shell\open\command") {
        return $true
    }
    $pf86 = ${env:ProgramFiles(x86)}
    foreach ($p in @(
        "$env:LOCALAPPDATA\Epic Games\Launcher\EpicGamesLauncher.exe",
        "$pf86\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe",
        "$env:ProgramFiles\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe"
    )) {
        if ($p -and (Test-Path -LiteralPath $p)) { return $true }
    }
    return $false
}

function Open-EpicUnrealLibrary {
    try {
        Start-Process "com.epicgames.launcher://ue/library" | Out-Null
        return $true
    } catch {}
    $pf86 = ${env:ProgramFiles(x86)}
    foreach ($p in @(
        "$env:LOCALAPPDATA\Epic Games\Launcher\EpicGamesLauncher.exe",
        "$pf86\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe"
    )) {
        if ($p -and (Test-Path -LiteralPath $p)) {
            Start-Process $p | Out-Null
            return $true
        }
    }
    Start-Process "https://www.unrealengine.com/en-US/download" | Out-Null
    return $false
}

function Pick-UnrealEditor {
    # Prevent spawning duplicate dialogs on rapid/double click
    if ($script:PickerState.active -and $script:PickerAsync -and (-not $script:PickerAsync.IsCompleted)) {
        return [ordered]@{ ok = $true; message = "File picker is already open." }
    }

    # Clean up any previously completed background picker runspace
    if ($script:PickerPs) {
        try {
            if ($script:PickerAsync -and $script:PickerAsync.IsCompleted) {
                try { $script:PickerPs.EndInvoke($script:PickerAsync) | Out-Null } catch {}
            }
            $script:PickerPs.Dispose()
        } catch {}
        $script:PickerPs = $null
        $script:PickerAsync = $null
    }
    if ($script:PickerRs) {
        try { $script:PickerRs.Close(); $script:PickerRs.Dispose() } catch {}
        $script:PickerRs = $null
    }

    $script:PickerState.active = $true
    $script:PickerState.picked = ""
    $script:PickerState.error = ""

    try {
        $rs = [System.Management.Automation.Runspaces.RunspaceFactory]::CreateRunspace()
        $rs.ApartmentState = [System.Threading.ApartmentState]::STA
        $rs.ThreadOptions = [System.Management.Automation.Runspaces.PSThreadOptions]::ReuseThread
        $rs.Open()

        $ps = [PowerShell]::Create()
        $ps.Runspace = $rs
        $null = $ps.AddScript({
            param($State, $CfgPath)
            try {
                Add-Type -AssemblyName System.Windows.Forms
                Add-Type -AssemblyName System.Drawing
                $owner = New-Object System.Windows.Forms.Form
                $owner.TopMost = $true
                $owner.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
                $owner.Size = New-Object System.Drawing.Size(1, 1)
                $owner.ShowInTaskbar = $false
                $owner.Opacity = 0
                $owner.Show()
                $owner.Activate()
                $dlg = $null
                try {
                    $dlg = New-Object System.Windows.Forms.OpenFileDialog
                    $dlg.Title = "Locate UnrealEditor.exe (Unreal Engine 5.9)"
                    $dlg.Filter = "UnrealEditor.exe|UnrealEditor.exe"
                    if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
                        $chosen = $dlg.FileName
                        $isValid = $false
                        $errMsg = "Please pick UnrealEditor.exe inside an Unreal Engine 5.9 installation (usually UE_5.9\Engine\Binaries\Win64\UnrealEditor.exe)."

                        if ($chosen -and (Test-Path -LiteralPath $chosen -PathType Leaf) -and ([System.IO.Path]::GetFileName($chosen) -ieq "UnrealEditor.exe")) {
                            $w64 = Split-Path -Parent $chosen
                            $bin = Split-Path -Parent $w64
                            $eng = Split-Path -Parent $bin
                            if (([System.IO.Path]::GetFileName($w64) -ieq "Win64") -and
                                ([System.IO.Path]::GetFileName($bin) -ieq "Binaries") -and
                                ([System.IO.Path]::GetFileName($eng) -ieq "Engine")) {
                                $bvFile = Join-Path $eng "Build\Build.version"
                                if (Test-Path -LiteralPath $bvFile -PathType Leaf) {
                                    try {
                                        $bv = Get-Content -LiteralPath $bvFile -Raw | ConvertFrom-Json
                                        if ($null -ne $bv.MajorVersion -and $null -ne $bv.MinorVersion) {
                                            if ([int]$bv.MajorVersion -eq 5 -and [int]$bv.MinorVersion -eq 9) {
                                                $isValid = $true
                                            } else {
                                                $errMsg = "That folder is Unreal Engine $($bv.MajorVersion).$($bv.MinorVersion), but Canvas Face Studio requires Unreal Engine 5.9."
                                            }
                                        }
                                    } catch {}
                                }
                                if (-not $isValid -and (-not (Test-Path -LiteralPath $bvFile -PathType Leaf))) {
                                    try {
                                        $fvi = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($chosen)
                                        if (($fvi.ProductMajorPart -eq 5 -and $fvi.ProductMinorPart -eq 9) -or
                                            ($fvi.FileMajorPart -eq 5 -and $fvi.FileMinorPart -eq 9)) {
                                            $isValid = $true
                                        }
                                    } catch {}
                                }
                            }
                        }

                        if ($isValid) {
                            Set-Content -LiteralPath $CfgPath -Value $chosen -Encoding UTF8
                            $State.picked = $chosen
                            $State.error = ""
                        } else {
                            $State.error = $errMsg
                            [System.Windows.Forms.MessageBox]::Show(
                                $owner,
                                $errMsg,
                                "Unreal Engine 5.9 Required",
                                [System.Windows.Forms.MessageBoxButtons]::OK,
                                [System.Windows.Forms.MessageBoxIcon]::Warning
                            ) | Out-Null
                        }
                    }
                } finally {
                    if ($dlg) { try { $dlg.Dispose() } catch {} }
                    try { $owner.Close() } catch {}
                    try { $owner.Dispose() } catch {}
                }
            } catch {
            } finally {
                $State.active = $false
            }
        }).AddArgument($script:PickerState).AddArgument($ConfigFile)

        $script:PickerRs = $rs
        $script:PickerPs = $ps
        $script:PickerAsync = $ps.BeginInvoke()
        return [ordered]@{ ok = $true; message = "Opening file picker..." }
    } catch {
        $script:PickerState.active = $false
        return [ordered]@{ ok = $false; message = "Could not open the file picker window right now. Please try again." }
    }
}

function Find-FreePort($StartPort) {
    for ($p = $StartPort; $p -lt ($StartPort + 50); $p++) {
        try {
            $l = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $p)
            $l.Start()
            $l.Stop()
            return $p
        } catch {}
    }
    return $StartPort
}

function Find-AppBrowser {
    $pf86 = ${env:ProgramFiles(x86)}
    foreach ($b in @(
        "$pf86\Microsoft\Edge\Application\msedge.exe",
        "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
        "$env:LOCALAPPDATA\Microsoft\Edge\Application\msedge.exe",
        "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
        "$pf86\Google\Chrome\Application\chrome.exe",
        "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
        "$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe",
        "$env:LOCALAPPDATA\BraveSoftware\Brave-Browser\Application\brave.exe"
    )) {
        if ($b -and (Test-Path -LiteralPath $b)) { return $b }
    }
    return $null
}

function Get-ProfileBrowserProcs([string]$profDir, [string]$ExeName = "") {
    if (-not $profDir) { return @() }
    $cleanDir = $profDir.TrimEnd('\')
    # Properly escape WQL string literals (\ and ') AND WQL LIKE wildcards ([, %, _)
    $esc = $cleanDir.Replace('\', '\\').Replace("'", "\'").Replace('[', '[[]').Replace('%', '[%]').Replace('_', '[_]')
    $filter = "CommandLine LIKE '%$esc%'"
    if ($ExeName) {
        $safeExe = $ExeName.Replace('\', '\\').Replace("'", "\'")
        $filter = "Name = '$safeExe' AND $filter"
    }
    try {
        return @(Get-CimInstance Win32_Process -Filter $filter -ErrorAction SilentlyContinue | Where-Object {
            $_.CommandLine -and ($_.CommandLine.IndexOf($cleanDir, [System.StringComparison]::OrdinalIgnoreCase) -ge 0)
        })
    } catch { return @() }
}

function New-BrowserTracker($Proc, [string]$BrowserPath, [string]$ProfileDir, [double]$HandoffGraceSec = 12.0, [double]$WmiCooldownSec = 4.5) {
    $exeName = if ($BrowserPath) { [System.IO.Path]::GetFileName($BrowserPath) } else { "" }
    $procName = if ($BrowserPath) { [System.IO.Path]::GetFileNameWithoutExtension($BrowserPath) } else { "" }
    return [PSCustomObject]@{
        Proc            = $Proc
        BrowserExeName  = $exeName
        BrowserProcName = $procName
        ProfileDir      = $ProfileDir
        LaunchTime      = [DateTime]::UtcNow
        WindowSeen      = $false
        NoWindowTicks   = 0
        HandedOff       = $false
        HandoffDeadline = $null
        TrackingMode    = "proc" # "proc" or "ue_only"
        LastWmiCheck    = [DateTime]::MinValue
        HandoffGraceSec = $HandoffGraceSec
        WmiCooldownSec  = $WmiCooldownSec
    }
}

function Test-ProcHasVisibleWindow($Proc) {
    if (-not $Proc) { return $false }
    try {
        if ($Proc.HasExited) { return $false }
        $Proc.Refresh()
        if ($Proc.MainWindowHandle -ne [IntPtr]::Zero) { return $true }
        return [HiddenDesktopLauncher]::HasVisibleWindowForPid($Proc.Id)
    } catch { return $false }
}

function Find-ProfileWindowProcess($Tracker, [switch]$ForceWmi) {
    # Fast guard: check lightweight Process.GetProcessesByName first so we skip WMI completely if no browser is running
    if ($Tracker.BrowserProcName) {
        try {
            $liveByName = [System.Diagnostics.Process]::GetProcessesByName($Tracker.BrowserProcName)
            if (-not $liveByName -or $liveByName.Length -eq 0) {
                return $null
            }
        } catch {}
    }

    $now = [DateTime]::UtcNow
    if ((-not $ForceWmi) -and (($now - $Tracker.LastWmiCheck).TotalSeconds -lt $Tracker.WmiCooldownSec)) {
        return $null
    }
    $Tracker.LastWmiCheck = $now

    foreach ($cp in (Get-ProfileBrowserProcs $Tracker.ProfileDir $Tracker.BrowserExeName)) {
        try {
            $gp = [System.Diagnostics.Process]::GetProcessById([int]$cp.ProcessId)
            if ($gp -and (Test-ProcHasVisibleWindow $gp)) {
                return $gp
            }
        } catch {}
    }
    return $null
}

function Get-DefaultQualityMode {
    $thresholdBytes = [int64](6.5 * 1024 * 1024 * 1024) # 6.5 GB VRAM (4-6 GB laptops default to smooth Laptop/Light mode)
    $bestVram = [int64]0
    $hasDiscrete = $false
    $adapters = @()

    # 1. Read 64-bit HardwareInformation.qwMemorySize from display adapter registry class (avoids 4 GB uint32 cap in WMI)
    try {
        $classPath = "HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        if (Test-Path -LiteralPath $classPath) {
            $subKeys = Get-ChildItem -LiteralPath $classPath -ErrorAction SilentlyContinue | Where-Object { $_.PSChildName -match '^\d{4}$' }
            foreach ($sk in $subKeys) {
                try {
                    $props = Get-ItemProperty -LiteralPath $sk.PSPath -ErrorAction SilentlyContinue
                    if (-not $props) { continue }
                    $desc = "$($props.DriverDesc)"
                    if (-not $desc -or $desc -match '(?i)Microsoft Basic|Remote Display|Virtual|Parsec|Citrix') { continue }
                    $vram = [int64]0
                    $qw = $props.'HardwareInformation.qwMemorySize'
                    $dw = $props.'HardwareInformation.MemorySize'
                    if ($null -ne $qw) {
                        if ($qw -is [byte[]]) {
                            if ($qw.Length -ge 8) { $vram = [BitConverter]::ToInt64($qw, 0) }
                            elseif ($qw.Length -ge 4) { $vram = [int64][BitConverter]::ToUInt32($qw, 0) }
                        } else {
                            $vram = [int64]$qw
                        }
                    } elseif ($null -ne $dw) {
                        if ($dw -is [byte[]]) {
                            if ($dw.Length -ge 8) { $vram = [BitConverter]::ToInt64($dw, 0) }
                            elseif ($dw.Length -ge 4) { $vram = [int64][BitConverter]::ToUInt32($dw, 0) }
                        } else {
                            $vram = [int64]$dw
                        }
                    }
                    $adapters += [PSCustomObject]@{ Name = $desc; Vram = $vram }
                } catch {}
            }
        }
    } catch {}

    # 2. Supplement with Win32_VideoController AdapterRAM
    try {
        $wmiGpus = Get-CimInstance -ClassName Win32_VideoController -ErrorAction SilentlyContinue
        foreach ($g in $wmiGpus) {
            $name = "$($g.Name)"
            if (-not $name -or $name -match '(?i)Microsoft Basic|Remote Display|Virtual|Parsec|Citrix') { continue }
            $vram = [int64]0
            if ($null -ne $g.AdapterRAM) { $vram = [int64]$g.AdapterRAM }
            $adapters += [PSCustomObject]@{ Name = $name; Vram = $vram }
        }
    } catch {}

    foreach ($a in $adapters) {
        $isIntegrated = (
            ($a.Name -match '(?i)Intel.*(HD|UHD|Iris|Graphics)' -and $a.Name -notmatch '(?i)Arc') -or
            ($a.Name -match '(?i)^AMD Radeon\(TM\) Graphics$') -or
            ($a.Name -match '(?i)Vega\s*\d+\s*Graphics')
        )
        if (-not $isIntegrated -and $a.Vram -gt 0) {
            $hasDiscrete = $true
        }
        if ($a.Vram -gt $bestVram) {
            $bestVram = $a.Vram
        }
    }

    if ($bestVram -le $thresholdBytes -or (-not $hasDiscrete)) {
        return "ultra_light"
    }
    return "balanced"
}

function Find-HeaderEndIndex([byte[]]$Bytes, [int]$StartIdx = 0) {
    $limit = $Bytes.Length - 3
    if ($limit -le 0) { return -1 }
    $i = [Math]::Max(0, $StartIdx)
    while ($i -lt $limit) {
        $pos = [Array]::IndexOf($Bytes, [byte]13, $i, $limit - $i)
        if ($pos -lt 0) { return -1 }
        if ($Bytes[$pos + 1] -eq 10 -and $Bytes[$pos + 2] -eq 13 -and $Bytes[$pos + 3] -eq 10) {
            return $pos
        }
        $i = $pos + 1
    }
    return -1
}

function Test-LocalPostOrigin($Req, [int]$Port) {
    if (-not $Req -or (-not $Req.Headers)) { return $true }
    $origin = ""
    if ($Req.Headers.ContainsKey("Origin")) {
        $origin = "$($Req.Headers['Origin'])".Trim()
    }
    if (-not $origin) { return $true }
    $allowed1 = "http://127.0.0.1:$Port"
    $allowed2 = "http://localhost:$Port"
    return ($origin.Equals($allowed1, [System.StringComparison]::OrdinalIgnoreCase) -or
            $origin.Equals($allowed2, [System.StringComparison]::OrdinalIgnoreCase))
}

function Read-HttpRequest($stream) {
    $maxHeaderBytes = 65536
    $maxBodyBytes = 1048576
    $ms = New-Object System.IO.MemoryStream
    try {
        $buf = New-Object byte[] 8192
        $hdrEndIdx = -1
        $allBytes = $null

        # Stream-read until full \r\n\r\n header terminator is received (up to 64 KB)
        while ($hdrEndIdx -lt 0) {
            if ($ms.Length -ge $maxHeaderBytes) { return $null }
            $toRead = [int][Math]::Min($buf.Length, $maxHeaderBytes - $ms.Length)
            $read = $stream.Read($buf, 0, $toRead)
            if ($read -le 0) { break }
            $prevLen = [int]$ms.Length
            $ms.Write($buf, 0, $read)
            $allBytes = $ms.ToArray()
            $hdrEndIdx = Find-HeaderEndIndex $allBytes ([Math]::Max(0, $prevLen - 3))
        }

        if ($ms.Length -le 0 -or $hdrEndIdx -lt 0 -or $null -eq $allBytes) { return $null }

        $hdrByteEnd = $hdrEndIdx + 4
        $hdrText = [System.Text.Encoding]::ASCII.GetString($allBytes, 0, $hdrEndIdx)
        $hdrLines = $hdrText -split "`r`n"
        if ($hdrLines.Count -lt 1 -or (-not $hdrLines[0])) { return $null }

        $parts = $hdrLines[0] -split ' '
        $method = if ($parts.Count -ge 1) { $parts[0].Trim().ToUpperInvariant() } else { 'GET' }
        $reqPath = if ($parts.Count -ge 2) { ($parts[1] -split '\?')[0] } else { '/' }

        $headers = New-Object 'System.Collections.Hashtable' ([System.StringComparer]::OrdinalIgnoreCase)
        for ($i = 1; $i -lt $hdrLines.Count; $i++) {
            $line = $hdrLines[$i]
            $colon = $line.IndexOf(':')
            if ($colon -gt 0) {
                $hName = $line.Substring(0, $colon).Trim()
                $hVal = $line.Substring($colon + 1).Trim()
                if ($hName) {
                    $headers[$hName] = $hVal
                }
            }
        }

        $wantLen = 0
        if ($headers.ContainsKey("Content-Length")) {
            $clStr = "$($headers['Content-Length'])".Trim()
            $parsedCl = 0
            if ([int]::TryParse($clStr, [ref]$parsedCl) -and $parsedCl -gt 0) {
                if ($parsedCl -gt $maxBodyBytes) { return $null }
                $wantLen = $parsedCl
            }
        }

        if ($wantLen -gt 0) {
            while (($ms.Length - $hdrByteEnd) -lt $wantLen) {
                $remaining = [int]($wantLen - ($ms.Length - $hdrByteEnd))
                $toRead = [int][Math]::Min($buf.Length, $remaining)
                $more = $stream.Read($buf, 0, $toRead)
                if ($more -le 0) { break }
                $ms.Write($buf, 0, $more)
            }
        }

        $finalBytes = $ms.ToArray()
        $availBodyBytes = [int][Math]::Max(0, $finalBytes.Length - $hdrByteEnd)
        $actualBodyLen = if ($wantLen -gt 0) { [int][Math]::Min($wantLen, $availBodyBytes) } else { 0 }
        $bodyStr = ""
        if ($actualBodyLen -gt 0) {
            $bodySlice = New-Object byte[] $actualBodyLen
            [Array]::Copy($finalBytes, $hdrByteEnd, $bodySlice, 0, $actualBodyLen)
            $bodyStr = [System.Text.Encoding]::UTF8.GetString($bodySlice)
        }

        return [PSCustomObject]@{
            Method  = $method
            Path    = $reqPath
            Headers = $headers
            Body    = $bodyStr
        }
    } finally {
        $ms.Dispose()
    }
}

function Send-HttpResponse($stream, $statusLine, $contentType, [byte[]]$bodyBytes) {
    $hdr = "HTTP/1.1 $statusLine`r`nContent-Type: $contentType`r`nContent-Length: $($bodyBytes.Length)`r`nCache-Control: no-store`r`nConnection: close`r`n`r`n"
    $hdrBytes = [System.Text.Encoding]::ASCII.GetBytes($hdr)
    $stream.Write($hdrBytes, 0, $hdrBytes.Length)
    $stream.Write($bodyBytes, 0, $bodyBytes.Length)
    $stream.Flush()
}

function Invoke-RevealHandler {
    if (-not (Test-Path -LiteralPath $RevealFile)) { return }
    try {
        $revRaw = [System.IO.File]::ReadAllText($RevealFile, [System.Text.Encoding]::UTF8).Trim()
        Remove-Item -LiteralPath $RevealFile -Force -ErrorAction SilentlyContinue
        if (-not $revRaw) { return }
        if ($revRaw.StartsWith("FOLDER|")) {
            $rawDir = $revRaw.Substring(7).Trim()
            if ($rawDir) {
                $folderPath = [System.IO.Path]::GetFullPath($rawDir)
                if ($folderPath.Length -gt 3) { $folderPath = $folderPath.TrimEnd('\') }
                if (Test-Path -LiteralPath $folderPath -PathType Container) {
                    Start-Process explorer.exe -ArgumentList "`"$folderPath`"" | Out-Null
                }
            }
        } elseif (Test-Path -LiteralPath $revRaw) {
            $filePath = [System.IO.Path]::GetFullPath($revRaw)
            if ($filePath.Length -gt 3) { $filePath = $filePath.TrimEnd('\') }
            Start-Process explorer.exe -ArgumentList "/select,`"$filePath`"" | Out-Null
        }
    } catch {}
}

function Start-EpicInstallerDownload {
    if ($script:EpicDlState.dl_state -in @("downloading", "installing")) {
        return [ordered]@{ ok = $true; message = "Epic Games Launcher installation is already in progress." }
    }
    $script:EpicDlState.dl_state = "downloading"
    $script:EpicDlState.dl_pct = 0
    $script:EpicDlState.dl_msg = "Connecting to Epic Games..."

    $msiUrl = "https://launcher-public-service-prod06.ol.epicgames.com/launcher/api/installer/download/EpicGamesLauncherInstaller.msi"
    $msiPath = Join-Path $TmpDir "EpicGamesLauncherInstaller.msi"
    $uaVer = Get-LocalVersionString

    $ps = [PowerShell]::Create()
    $null = $ps.AddScript({
        param($State, $Url, $DestPath, $UaVer)
        try {
            try {
                [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 -bor 12288
            } catch {
                try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 } catch {}
            }

            if (Test-Path -LiteralPath $DestPath) {
                Remove-Item -LiteralPath $DestPath -Force -ErrorAction SilentlyContinue
            }

            $req = [System.Net.HttpWebRequest]::Create($Url)
            $req.Method = "GET"
            $req.UserAgent = "CanvasFaceStudio/$UaVer"
            $req.AllowAutoRedirect = $true
            $req.Timeout = 30000
            $req.ReadWriteTimeout = 30000

            $resp = $req.GetResponse()
            try {
                $total = $resp.ContentLength
                $inStream = $resp.GetResponseStream()
                $outStream = [System.IO.File]::Create($DestPath)
                try {
                    $buffer = New-Object byte[] 65536
                    $readTotal = [int64]0
                    while (($n = $inStream.Read($buffer, 0, $buffer.Length)) -gt 0) {
                        $outStream.Write($buffer, 0, $n)
                        $readTotal += $n
                        if ($total -gt 0) {
                            $pct = [int][Math]::Min(100, [Math]::Floor(($readTotal * 100.0) / $total))
                            $mbDone = [Math]::Round($readTotal / 1MB, 1)
                            $mbTot = [Math]::Round($total / 1MB, 1)
                            $State.dl_pct = $pct
                            $State.dl_msg = "Downloading Epic Games Launcher... $pct% ($mbDone / $mbTot MB)"
                        } else {
                            $mbDone = [Math]::Round($readTotal / 1MB, 1)
                            $State.dl_pct = [int][Math]::Min(95, [Math]::Floor($mbDone * 2))
                            $State.dl_msg = "Downloading Epic Games Launcher... $mbDone MB"
                        }
                    }
                } finally {
                    $outStream.Close()
                    $inStream.Close()
                }
            } finally {
                $resp.Close()
            }

            if (-not (Test-Path -LiteralPath $DestPath) -or ((Get-Item -LiteralPath $DestPath).Length -lt 65536)) {
                throw "Downloaded installer file appears incomplete."
            }

            $State.dl_state = "installing"
            $State.dl_pct = 100
            $State.dl_msg = "Opening Epic Games Launcher installer..."

            $proc = Start-Process -FilePath "msiexec.exe" -ArgumentList @("/i", "`"$DestPath`"") -PassThru
            if ($proc) {
                $proc.WaitForExit()
                $installed = (Test-Path "Registry::HKEY_CLASSES_ROOT\com.epicgames.launcher\shell\open\command")
                if (-not $installed) {
                    $pf86 = ${env:ProgramFiles(x86)}
                    foreach ($p in @(
                        "$env:LOCALAPPDATA\Epic Games\Launcher\EpicGamesLauncher.exe",
                        "$pf86\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe",
                        "$env:ProgramFiles\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe"
                    )) {
                        if ($p -and (Test-Path -LiteralPath $p)) { $installed = $true; break }
                    }
                }
                if ($installed -or $proc.ExitCode -eq 0) {
                    $State.dl_state = "done"
                    $State.dl_pct = 100
                    $State.dl_msg = "Epic Games Launcher installed! Click Open Epic Games Launcher below."
                } elseif ($proc.ExitCode -eq 1602) {
                    $State.dl_state = "idle"
                    $State.dl_pct = 0
                    $State.dl_msg = "Installation cancelled. Click Install to try again."
                } else {
                    $State.dl_state = "error"
                    $State.dl_pct = 0
                    $State.dl_msg = "Installer exited with code $($proc.ExitCode). You can retry or use the browser download."
                }
            } else {
                $State.dl_state = "error"
                $State.dl_pct = 0
                $State.dl_msg = "Could not start the Windows installer. Please try again or use the browser download."
            }
        } catch {
            $State.dl_state = "error"
            $State.dl_pct = 0
            $State.dl_msg = "Could not download the Epic Games Launcher right now. Check your internet connection and try again."
        }
    }).AddArgument($script:EpicDlState).AddArgument($msiUrl).AddArgument($msiPath).AddArgument($uaVer)

    $script:EpicDlPs = $ps
    $script:EpicDlAsync = $ps.BeginInvoke()
    return [ordered]@{ ok = $true; message = "Downloading official Epic Games Launcher installer..." }
}

function Get-UpdateSettings {
    $enabled = $false
    $manifestUrl = ""
    $releasesApi = ""
    if ($TestUpdateManifestUrl) {
        $enabled = $true
        $manifestUrl = $TestUpdateManifestUrl.Trim()
    } elseif (Test-Path -LiteralPath $UpdateConfigFile) {
        try {
            $cfg = Get-Content -LiteralPath $UpdateConfigFile -Raw | ConvertFrom-Json
            if ($cfg) {
                $enabled = ($cfg.enabled -eq $true)
                if ($cfg.manifest_url) { $manifestUrl = "$($cfg.manifest_url)".Trim() }
                if ($cfg.releases_api) { $releasesApi = "$($cfg.releases_api)".Trim() }
            }
        } catch {}
    }
    return [PSCustomObject]@{
        enabled      = $enabled
        manifest_url = $manifestUrl
        releases_api = $releasesApi
    }
}

function Get-SkippedUpdateVersion {
    if (-not (Test-Path -LiteralPath $SkippedUpdateFile)) { return "" }
    try {
        $obj = Get-Content -LiteralPath $SkippedUpdateFile -Raw | ConvertFrom-Json
        if ($obj -and $obj.version) { return "$($obj.version)".Trim() }
    } catch {}
    return ""
}

function Set-SkippedUpdateVersion([string]$Ver) {
    if ([string]::IsNullOrWhiteSpace($Ver)) { return }
    try {
        $payload = ([ordered]@{ version = $Ver.Trim(); skipped_at = [DateTime]::UtcNow.ToString("o") } | ConvertTo-Json -Compress)
        Set-Content -LiteralPath $SkippedUpdateFile -Value $payload -Encoding UTF8
    } catch {}
}

function Get-ValidatedUpdateObject($Candidate, [version]$LocalVer, [switch]$AllowLoopbackZip) {
    if (-not $Candidate) { return $null }
    $rVerStr = if ($Candidate.latest_version) { "$($Candidate.latest_version)".Trim().TrimStart('v', 'V') } else { "" }
    $rVer = ConvertTo-SafeVersion $rVerStr
    if (-not $rVer -or ($rVer -le $LocalVer)) { return $null }

    $zUrl = if ($Candidate.zip_url) { "$($Candidate.zip_url)".Trim() } else { "" }
    if (-not (Test-SafeHttpsUrl $zUrl -AllowLoopbackHttp:$AllowLoopbackZip)) { return $null }

    $sha = if ($Candidate.sha256) { "$($Candidate.sha256)".Trim().ToLowerInvariant() } else { "" }
    # Strict 64-hex SHA-256 verification BEFORE ever presenting the Update UI
    if (-not (Test-ValidSha256 $sha)) { return $null }

    $defaultRel = "https://github.com/BaRKyy/Canvas-Face-Studio/releases"
    $relUrl = if ($Candidate.release_url) { "$($Candidate.release_url)".Trim() } else { $defaultRel }
    if (-not (Test-SafeHttpsUrl $relUrl)) { $relUrl = $defaultRel }

    $notes = if ($Candidate.notes) { "$($Candidate.notes)" } else { "" }

    return [PSCustomObject]@{
        latest_version = $rVerStr
        zip_url        = $zUrl
        sha256         = $sha
        notes          = $notes
        release_url    = $relUrl
    }
}

function Find-AvailableUpdate([int]$TimeoutMs = 1500) {
    $cfg = Get-UpdateSettings
    if (-not $cfg.enabled) { return $null }

    $localVerStr = Get-LocalVersionString
    $localVer = ConvertTo-SafeVersion $localVerStr
    if (-not $localVer) { $localVer = [version]"4.0.0" }
    $isTestMode = [bool]$TestUpdateManifestUrl

    $foundUpdate = $null
    $manifestNetErr = $false

    # 1. Check manifest_url (tight 1.5s timeout)
    if ($cfg.manifest_url) {
        $mRes = Invoke-FastJsonGet $cfg.manifest_url $TimeoutMs -AllowLoopbackHttp:$isTestMode
        $manifestNetErr = $mRes.network_error
        if ($mRes.ok -and $mRes.data) {
            $d = $mRes.data
            $rVerStr = if ($d.version) { "$($d.version)".Trim().TrimStart('v', 'V') } else { "" }
            $zUrl = if ($d.zip_url) { "$($d.zip_url)".Trim() } elseif ($d.download_url) { "$($d.download_url)".Trim() } else { "" }
            $sha = if ($d.sha256) { "$($d.sha256)".Trim() } else { "" }
            $notes = ""
            if ($d.notes) {
                if ($d.notes -is [System.Array]) { $notes = ($d.notes -join "`n") } else { $notes = "$($d.notes)" }
            }
            $relUrl = if ($d.release_url) { "$($d.release_url)".Trim() } else { "https://github.com/BaRKyy/Canvas-Face-Studio/releases" }

            $foundUpdate = Get-ValidatedUpdateObject ([PSCustomObject]@{
                latest_version = $rVerStr
                zip_url        = $zUrl
                sha256         = $sha
                notes          = $notes
                release_url    = $relUrl
            }) $localVer -AllowLoopbackZip:$isTestMode
        }
    }

    # 2. Fallback to GitHub releases_api only if not in test mode, not offline, and manifest didn't provide a valid update
    if ((-not $foundUpdate) -and (-not $isTestMode) -and $cfg.releases_api -and (-not $manifestNetErr)) {
        $rRes = Invoke-FastJsonGet $cfg.releases_api $TimeoutMs
        if ($rRes.ok -and $rRes.data) {
            $rel = $rRes.data
            $tagStr = if ($rel.tag_name) { "$($rel.tag_name)".Trim().TrimStart('v', 'V') } else { "" }
            $zUrl = ""
            if ($rel.assets) {
                $preferredZip = ""
                $fallbackZip = ""
                foreach ($a in $rel.assets) {
                    if (-not $a.name -or (-not $a.browser_download_url)) { continue }
                    $aName = "$($a.name)".Trim()
                    if (-not $aName.EndsWith(".zip", [System.StringComparison]::OrdinalIgnoreCase)) { continue }
                    if ($aName -match '(?i)(source|debug)') { continue }
                    if ((-not $preferredZip) -and ($aName -like "CanvasFaceStudio*.zip")) {
                        $preferredZip = "$($a.browser_download_url)".Trim()
                        break
                    }
                    if (-not $fallbackZip) {
                        $fallbackZip = "$($a.browser_download_url)".Trim()
                    }
                }
                $zUrl = if ($preferredZip) { $preferredZip } else { $fallbackZip }
            }
            $bodyText = if ($rel.body) { "$($rel.body)" } elseif ($rel.name) { "$($rel.name)" } else { "New update available for Canvas Face Studio." }
            $sha = ""
            $mSha = [regex]::Match($bodyText, '(?i)sha256[:\s=]+([0-9a-f]{64})')
            if ($mSha.Success) { $sha = $mSha.Groups[1].Value }
            $relUrl = if ($rel.html_url) { "$($rel.html_url)".Trim() } else { "https://github.com/BaRKyy/Canvas-Face-Studio/releases" }

            $foundUpdate = Get-ValidatedUpdateObject ([PSCustomObject]@{
                latest_version = $tagStr
                zip_url        = $zUrl
                sha256         = $sha
                notes          = $bodyText
                release_url    = $relUrl
            }) $localVer
        }
    }

    return $foundUpdate
}

function Get-CachedPendingUpdate {
    if (-not (Test-Path -LiteralPath $PendingUpdateFile)) { return $null }
    try {
        $raw = Get-Content -LiteralPath $PendingUpdateFile -Raw | ConvertFrom-Json
        if (-not $raw) {
            Remove-Item -LiteralPath $PendingUpdateFile -Force -ErrorAction SilentlyContinue
            return $null
        }
        if ($raw.checked_at) {
            try {
                $checkedDt = [DateTime]::Parse("$($raw.checked_at)").ToUniversalTime()
                if (([DateTime]::UtcNow - $checkedDt).TotalDays -gt 14) {
                    Remove-Item -LiteralPath $PendingUpdateFile -Force -ErrorAction SilentlyContinue
                    return $null
                }
            } catch {}
        }
        $localVer = ConvertTo-SafeVersion (Get-LocalVersionString)
        if (-not $localVer) { $localVer = [version]"4.0.0" }
        $valid = Get-ValidatedUpdateObject $raw $localVer
        if (-not $valid) {
            Remove-Item -LiteralPath $PendingUpdateFile -Force -ErrorAction SilentlyContinue
            return $null
        }
        $skippedVer = Get-SkippedUpdateVersion
        if ($skippedVer -and ($skippedVer -eq $valid.latest_version)) {
            return $null
        }
        return $valid
    } catch {
        Remove-Item -LiteralPath $PendingUpdateFile -Force -ErrorAction SilentlyContinue
        return $null
    }
}

function Start-BackgroundUpdateCheck {
    if ($SkipUpdateCheck -or $TestUpdateManifestUrl) { return }
    $cfg = Get-UpdateSettings
    if (-not $cfg.enabled) { return }
    if (-not $cfg.manifest_url -and (-not $cfg.releases_api)) { return }

    $localVerStr = Get-LocalVersionString
    $ps = [PowerShell]::Create()
    $null = $ps.AddScript({
        param($ManifestUrl, $ReleasesApi, $LocalVerStr, $PendingPath, $SkippedPath)
        try {
            try {
                [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 -bor 12288
            } catch {
                try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 } catch {}
            }

            function Parse-Ver([string]$v) {
                if (-not $v) { return $null }
                $c = ($v.Trim().TrimStart('v', 'V') -split '[-+]')[0]
                if ($c -match '^\d+(\.\d+){1,3}$') { try { return [version]$c } catch { return $null } }
                if ($c -match '^\d+$') { try { return [version]"$c.0" } catch { return $null } }
                return $null
            }
            function Is-Https([string]$u) {
                if ([string]::IsNullOrWhiteSpace($u)) { return $false }
                $uri = $null
                return ([System.Uri]::TryCreate($u.Trim(), [System.UriKind]::Absolute, [ref]$uri) -and $uri.Scheme -eq 'https' -and (-not [string]::IsNullOrWhiteSpace($uri.Host)))
            }
            function Fetch-Json([string]$u, [int]$ms) {
                $res = [PSCustomObject]@{ ok = $false; net_err = $false; data = $null }
                if (-not (Is-Https $u)) { return $res }
                try {
                    $req = [System.Net.HttpWebRequest]::Create($u.Trim())
                    $req.Method = "GET"
                    $req.Timeout = $ms
                    $req.ReadWriteTimeout = $ms
                    $req.UserAgent = "CanvasFaceStudio/$LocalVerStr"
                    $req.Accept = "application/json"
                    $req.AllowAutoRedirect = $true
                    $resp = $req.GetResponse()
                    try {
                        $sr = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
                        try { $raw = $sr.ReadToEnd() } finally { $sr.Dispose() }
                    } finally { $resp.Close() }
                    if ($raw) {
                        $res.data = ($raw | ConvertFrom-Json)
                        $res.ok = ($null -ne $res.data)
                    }
                } catch [System.Net.WebException] {
                    $res.net_err = ($null -eq $_.Exception.Response)
                } catch {
                    $res.net_err = $true
                }
                return $res
            }

            $localVer = Parse-Ver $LocalVerStr
            if (-not $localVer) { $localVer = [version]"4.0.0" }
            $found = $null
            $netErr = $false
            $defaultRel = "https://github.com/BaRKyy/Canvas-Face-Studio/releases"

            if ($ManifestUrl) {
                $m = Fetch-Json $ManifestUrl 1500
                $netErr = $m.net_err
                if ($m.ok -and $m.data) {
                    $d = $m.data
                    $rvStr = if ($d.version) { "$($d.version)".Trim().TrimStart('v', 'V') } else { "" }
                    $rv = Parse-Ver $rvStr
                    $zu = if ($d.zip_url) { "$($d.zip_url)".Trim() } elseif ($d.download_url) { "$($d.download_url)".Trim() } else { "" }
                    $sh = if ($d.sha256) { "$($d.sha256)".Trim().ToLowerInvariant() } else { "" }
                    $ru = if ($d.release_url -and (Is-Https "$($d.release_url)")) { "$($d.release_url)".Trim() } else { $defaultRel }
                    $nt = if ($d.notes -is [System.Array]) { $d.notes -join "`n" } elseif ($d.notes) { "$($d.notes)" } else { "" }
                    if ($rv -and ($rv -gt $localVer) -and (Is-Https $zu) -and ($sh -match '^[0-9a-f]{64}$')) {
                        $found = [ordered]@{
                            latest_version = $rvStr
                            zip_url        = $zu
                            sha256         = $sh
                            notes          = $nt
                            release_url    = $ru
                            checked_at     = [DateTime]::UtcNow.ToString("o")
                        }
                    }
                }
            }

            if ((-not $found) -and $ReleasesApi -and (-not $netErr)) {
                $r = Fetch-Json $ReleasesApi 1500
                if ($r.ok -and $r.data) {
                    $rel = $r.data
                    $tag = if ($rel.tag_name) { "$($rel.tag_name)".Trim().TrimStart('v', 'V') } else { "" }
                    $rv = Parse-Ver $tag
                    $zu = ""
                    if ($rel.assets) {
                        $pref = ""
                        $fall = ""
                        foreach ($a in $rel.assets) {
                            if (-not $a.name -or (-not $a.browser_download_url)) { continue }
                            $an = "$($a.name)".Trim()
                            if (-not $an.EndsWith(".zip", [System.StringComparison]::OrdinalIgnoreCase)) { continue }
                            if ($an -match '(?i)(source|debug)') { continue }
                            if ((-not $pref) -and ($an -like "CanvasFaceStudio*.zip")) { $pref = "$($a.browser_download_url)".Trim(); break }
                            if (-not $fall) { $fall = "$($a.browser_download_url)".Trim() }
                        }
                        $zu = if ($pref) { $pref } else { $fall }
                    }
                    $bt = if ($rel.body) { "$($rel.body)" } elseif ($rel.name) { "$($rel.name)" } else { "New update available for Canvas Face Studio." }
                    $sh = ""
                    $ms = [regex]::Match($bt, '(?i)sha256[:\s=]+([0-9a-f]{64})')
                    if ($ms.Success) { $sh = $ms.Groups[1].Value.ToLowerInvariant() }
                    $ru = if ($rel.html_url -and (Is-Https "$($rel.html_url)")) { "$($rel.html_url)".Trim() } else { $defaultRel }
                    if ($rv -and ($rv -gt $localVer) -and (Is-Https $zu) -and ($sh -match '^[0-9a-f]{64}$')) {
                        $found = [ordered]@{
                            latest_version = $tag
                            zip_url        = $zu
                            sha256         = $sh
                            notes          = $bt
                            release_url    = $ru
                            checked_at     = [DateTime]::UtcNow.ToString("o")
                        }
                    }
                }
            }

            if ($found) {
                $skipVer = ""
                if (Test-Path -LiteralPath $SkippedPath) {
                    try {
                        $so = Get-Content -LiteralPath $SkippedPath -Raw | ConvertFrom-Json
                        if ($so -and $so.version) { $skipVer = "$($so.version)".Trim() }
                    } catch {}
                }
                if ($skipVer -ne $found.latest_version) {
                    Set-Content -LiteralPath $PendingPath -Value ($found | ConvertTo-Json -Compress -Depth 4) -Encoding UTF8
                }
            } elseif (-not $netErr) {
                if (Test-Path -LiteralPath $PendingPath) {
                    Remove-Item -LiteralPath $PendingPath -Force -ErrorAction SilentlyContinue
                }
            }
        } catch {}
    }).AddArgument($cfg.manifest_url).AddArgument($cfg.releases_api).AddArgument($localVerStr).AddArgument($PendingUpdateFile).AddArgument($SkippedUpdateFile)

    $script:BgUpdatePs = $ps
    $script:BgUpdateAsync = $ps.BeginInvoke()
}

function Stop-BackgroundUpdateCheck {
    if ($script:BgUpdatePs) {
        try {
            if ($script:BgUpdateAsync -and $script:BgUpdateAsync.IsCompleted) {
                try { $script:BgUpdatePs.EndInvoke($script:BgUpdateAsync) | Out-Null } catch {}
            } else {
                try { $script:BgUpdatePs.Stop() } catch {}
            }
            $script:BgUpdatePs.Dispose()
        } catch {}
        $script:BgUpdatePs = $null
        $script:BgUpdateAsync = $null
    }
}

function Invoke-UpdateDialog($foundUpdate) {
    if (-not $foundUpdate) { return $false }

    $localVerStr = Get-LocalVersionString
    $localVer = ConvertTo-SafeVersion $localVerStr
    if (-not $localVer) { $localVer = [version]"4.0.0" }
    $isTestMode = [bool]$TestUpdateManifestUrl

    # Re-verify strict SHA-256 and URL scheme before opening Update UI
    $validated = Get-ValidatedUpdateObject $foundUpdate $localVer -AllowLoopbackZip:$isTestMode
    if (-not $validated) { return $false }
    $foundUpdate = $validated

    # Serve UI\update.html on admin-free local TcpListener
    $updPort = if ($UpdatePort -gt 0) { $UpdatePort } else { Find-FreePort 18545 }
    $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $updPort)
    $listener.Start()
    $updUrl = "http://127.0.0.1:$updPort/"
    $browser = if ($NoBrowser) { $null } else { Find-AppBrowser }
    $updProfile = Join-Path $TmpDir "update_profile_$updPort"
    $bProc = $null
    $tracker = $null

    $updState = [hashtable]::Synchronized(@{
        current_version = $localVerStr
        latest_version  = $foundUpdate.latest_version
        notes           = $foundUpdate.notes
        release_url     = $foundUpdate.release_url
        status          = "available"
        pct             = 0
        message         = ""
        relaunch        = $false
        skipped         = $false
    })

    $workerPs = $null
    $workerAsync = $null
    $doneAt = $null
    $skipAt = $null

    if (Test-Path -LiteralPath $UpdateHtml) {
        $htmlBytes = [System.IO.File]::ReadAllBytes($UpdateHtml)
    } else {
        $fallbackHtml = "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Canvas Face Studio - Update Available</title></head><body style='background:#0c0d10;color:#f3f1ec;font-family:Segoe UI,sans-serif;padding:32px;'><h2>Canvas Face Studio v$($foundUpdate.latest_version) Available</h2><p>Current: v$localVerStr</p><pre id='st'>Ready</pre><button onclick=""fetch('/api/update_action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'install'})})"">Update Now</button> <button onclick=""fetch('/api/update_action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'skip'})})"">Skip</button><script>setInterval(async()=>{const r=await fetch('/api/update_info');const j=await r.json();document.getElementById('st').textContent=j.status+' '+j.pct+'% '+j.message;},350);</script></body></html>"
        $htmlBytes = [System.Text.Encoding]::UTF8.GetBytes($fallbackHtml)
    }

    try {
        $loopStart = [DateTime]::UtcNow
        $lastHttpActivity = $null

        if (-not $NoBrowser) {
            if ($browser) {
                $bProc = Start-Process -FilePath $browser -ArgumentList @(
                    "--app=`"$updUrl`"",
                    "--window-size=560,640",
                    "--user-data-dir=`"$($updProfile.TrimEnd('\'))`"",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-extensions",
                    "--disable-background-mode"
                ) -PassThru
                $tracker = New-BrowserTracker $bProc $browser $updProfile 12.0 4.5
            } else {
                Start-Process $updUrl | Out-Null
            }
        }

        while ($true) {
            if ($updState.relaunch) {
                if ($null -eq $doneAt) { $doneAt = [DateTime]::UtcNow }
                if (([DateTime]::UtcNow - $doneAt).TotalMilliseconds -ge 1200) { break }
            }
            if ($updState.skipped) {
                if ($null -eq $skipAt) { $skipAt = [DateTime]::UtcNow }
                if (([DateTime]::UtcNow - $skipAt).TotalMilliseconds -ge 250) { break }
            }
            $updBusy = ($updState.status -in @("downloading", "verifying", "installing"))

            if ($tracker) {
                try {
                    $hasWin = Test-ProcHasVisibleWindow $tracker.Proc
                    if (-not $hasWin) {
                        $foundProc = Find-ProfileWindowProcess $tracker
                        if ($foundProc) {
                            $tracker.Proc = $foundProc
                            $hasWin = $true
                        }
                    }

                    if ($hasWin) {
                        $tracker.WindowSeen = $true
                        $tracker.NoWindowTicks = 0
                    } elseif ($tracker.Proc -and $tracker.Proc.HasExited -and (-not $updBusy)) {
                        $elapsed = ([DateTime]::UtcNow - $tracker.LaunchTime).TotalSeconds
                        if ((-not $tracker.HandedOff) -and (-not $tracker.WindowSeen) -and ($elapsed -lt $tracker.HandoffGraceSec)) {
                            $tracker.HandedOff = $true
                            $tracker.HandoffDeadline = [DateTime]::UtcNow.AddSeconds(12)
                        } elseif ($tracker.HandedOff) {
                            if ($tracker.WindowSeen) {
                                $tracker.NoWindowTicks++
                                if ($tracker.NoWindowTicks -ge 25) { break }
                            } elseif ($null -ne $tracker.HandoffDeadline -and [DateTime]::UtcNow -ge $tracker.HandoffDeadline) {
                                $recentHttp = ($null -ne $lastHttpActivity) -and (([DateTime]::UtcNow - $lastHttpActivity).TotalSeconds -lt 30.0)
                                if (-not $recentHttp) { break }
                            }
                        } else {
                            break
                        }
                    } elseif ($tracker.WindowSeen -and (-not $updBusy)) {
                        $tracker.NoWindowTicks++
                        if ($tracker.NoWindowTicks -ge 25) { break }
                    }
                } catch {}
            } elseif (-not $NoBrowser) {
                # Zombie-loop guard when no Edge/Chrome/Brave app browser was found (default browser fallback)
                $now = [DateTime]::UtcNow
                if (-not $updBusy) {
                    if ($null -eq $lastHttpActivity) {
                        if (($now - $loopStart).TotalSeconds -ge 45.0) { break }
                    } elseif (($now - $lastHttpActivity).TotalSeconds -ge 75.0) {
                        break
                    }
                }
            } else {
                # Safety idle cap in -NoBrowser test mode (30 min)
                $refTime = if ($null -ne $lastHttpActivity) { $lastHttpActivity } else { $loopStart }
                if ((-not $updBusy) -and (([DateTime]::UtcNow - $refTime).TotalSeconds -ge 1800.0)) { break }
            }

            if (-not $listener.Pending()) {
                Start-Sleep -Milliseconds 50
                continue
            }

            $client = $listener.AcceptTcpClient()
            try {
                $client.ReceiveTimeout = 3000
                $stream = $client.GetStream()
                $req = Read-HttpRequest $stream
                if (-not $req) { continue }
                $lastHttpActivity = [DateTime]::UtcNow

                if ($req.Method -eq 'POST' -and (-not (Test-LocalPostOrigin $req $updPort))) {
                    $forbJson = '{"ok":false,"message":"Forbidden origin."}'
                    Send-HttpResponse $stream "403 Forbidden" "application/json; charset=utf-8" ([System.Text.Encoding]::UTF8.GetBytes($forbJson))
                    continue
                }

                if ($req.Method -eq 'GET' -and ($req.Path -eq '/' -or $req.Path -eq '/update.html')) {
                    Send-HttpResponse $stream "200 OK" "text/html; charset=utf-8" $htmlBytes
                } elseif ($req.Method -eq 'GET' -and $req.Path -eq '/api/update_info') {
                    $infoObj = [ordered]@{
                        current_version = $updState.current_version
                        latest_version  = $updState.latest_version
                        notes           = $updState.notes
                        release_url     = $updState.release_url
                        status          = $updState.status
                        pct             = [int]$updState.pct
                        message         = $updState.message
                    }
                    $json = ($infoObj | ConvertTo-Json -Compress -Depth 4)
                    Send-HttpResponse $stream "200 OK" "application/json; charset=utf-8" ([System.Text.Encoding]::UTF8.GetBytes($json))
                } elseif ($req.Method -eq 'POST' -and $req.Path -eq '/api/update_action') {
                    $actObj = $null
                    try { $actObj = $req.Body | ConvertFrom-Json } catch {}
                    $act = if ($actObj) { "$($actObj.action)".Trim().ToLowerInvariant() } else { "" }
                    $ok = $true
                    $msg = ""

                    if ($act -eq "skip") {
                        if ($updState.status -in @("downloading", "verifying", "installing")) {
                            $ok = $false
                            $msg = "Update is currently installing."
                        } else {
                            $updState.status = "skipped"
                            $updState.message = "Update skipped."
                            $updState.skipped = $true
                            if (-not $isTestMode) {
                                Set-SkippedUpdateVersion $foundUpdate.latest_version
                                if (Test-Path -LiteralPath $PendingUpdateFile) {
                                    Remove-Item -LiteralPath $PendingUpdateFile -Force -ErrorAction SilentlyContinue
                                }
                            }
                            $msg = "Skipped update."
                        }
                    } elseif ($act -eq "open_release") {
                        if (Test-SafeHttpsUrl $updState.release_url) {
                            Start-Process $updState.release_url | Out-Null
                            $msg = "Opened release page."
                        } else {
                            $ok = $false
                            $msg = "Blocked unsafe release URL."
                        }
                    } elseif ($act -eq "install") {
                        if ($updState.status -in @("downloading", "verifying", "installing")) {
                            $msg = "Update is already in progress."
                        } elseif (-not (Test-SafeHttpsUrl $foundUpdate.zip_url -AllowLoopbackHttp:$isTestMode)) {
                            $ok = $false
                            $msg = "Update download link must use HTTPS."
                        } elseif (-not (Test-ValidSha256 $foundUpdate.sha256)) {
                            $ok = $false
                            $msg = "This update is missing its required security signature."
                        } else {
                            $updState.status = "downloading"
                            $updState.pct = 1
                            $updState.message = "Starting download..."
                            $msg = "Downloading update..."

                            $workerPs = [PowerShell]::Create()
                            $null = $workerPs.AddScript({
                                param($State, $ZipUrl, $ExpectedSha256, $InstallRoot, $TempDir, $AllowLoopback, $UaVer)
                                $zipPath = Join-Path $TempDir ("update_" + [guid]::NewGuid().ToString("N") + ".zip")
                                $stageDir = Join-Path $TempDir ("update_stage_" + [guid]::NewGuid().ToString("N"))
                                $backupDir = Join-Path $TempDir ("update_backup_" + [guid]::NewGuid().ToString("N"))
                                $rollbackFailed = $false

                                function Copy-FileWithRetry([string]$Src, [string]$Dst, [int]$MaxAttempts = 3, [int]$DelayMs = 350) {
                                    $lastErr = $null
                                    for ($attempt = 1; $attempt -le $MaxAttempts; $attempt++) {
                                        try {
                                            [System.IO.File]::Copy($Src, $Dst, $true)
                                            return
                                        } catch {
                                            $lastErr = $_
                                            if ($attempt -lt $MaxAttempts) {
                                                Start-Sleep -Milliseconds $DelayMs
                                            }
                                        }
                                    }
                                    throw $lastErr.Exception
                                }

                                try {
                                    Add-Type -AssemblyName System.IO.Compression
                                    Add-Type -AssemblyName System.IO.Compression.FileSystem
                                    try {
                                        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 -bor 12288
                                    } catch {
                                        try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072 } catch {}
                                    }

                                    # 0a. Strict HTTPS validation on zip_url before downloading
                                    $zUri = $null
                                    $urlValid = [System.Uri]::TryCreate($ZipUrl, [System.UriKind]::Absolute, [ref]$zUri) -and (
                                        ($zUri.Scheme -eq 'https' -and (-not [string]::IsNullOrWhiteSpace($zUri.Host))) -or
                                        ($AllowLoopback -and $zUri.Scheme -eq 'http' -and $zUri.IsLoopback)
                                    )
                                    if (-not $urlValid) {
                                        throw "Update download link did not use a valid HTTPS address, so it was blocked for your safety."
                                    }

                                    # 0b. Strict SHA-256 requirement: refuse packages without a valid 64-hex checksum
                                    $expectHex = if ($ExpectedSha256) { $ExpectedSha256.Trim().ToLowerInvariant() } else { "" }
                                    if ($expectHex -notmatch '^[0-9a-f]{64}$') {
                                        throw "This update is missing its required security signature, so it was skipped for your safety."
                                    }

                                    # 1. Download update zip with live progress
                                    $req = [System.Net.HttpWebRequest]::Create($ZipUrl)
                                    $req.Method = "GET"
                                    $req.UserAgent = "CanvasFaceStudio/$UaVer"
                                    $req.AllowAutoRedirect = $true
                                    $req.Timeout = 30000
                                    $req.ReadWriteTimeout = 30000
                                    $resp = $req.GetResponse()
                                    try {
                                        # Verify final redirected URI also obeys HTTPS policy
                                        $finalUri = $resp.ResponseUri
                                        $finalOk = ($null -ne $finalUri) -and (
                                            $finalUri.Scheme -eq 'https' -or
                                            ($AllowLoopback -and $finalUri.Scheme -eq 'http' -and $finalUri.IsLoopback)
                                        )
                                        if (-not $finalOk) {
                                            throw "Update download redirected to a non-HTTPS address, so it was blocked for your safety."
                                        }
                                        $total = $resp.ContentLength
                                        $inStream = $resp.GetResponseStream()
                                        $outStream = [System.IO.File]::Create($zipPath)
                                        try {
                                            $buf = New-Object byte[] 65536
                                            $readTotal = [int64]0
                                            while (($n = $inStream.Read($buf, 0, $buf.Length)) -gt 0) {
                                                $outStream.Write($buf, 0, $n)
                                                $readTotal += $n
                                                if ($total -gt 0) {
                                                    $pct = [int][Math]::Max(2, [Math]::Min(80, [Math]::Floor(($readTotal * 80.0) / $total)))
                                                    $State.pct = $pct
                                                    $State.message = "Downloading update... $pct%"
                                                } else {
                                                    $mb = [Math]::Round($readTotal / 1MB, 1)
                                                    $State.pct = [int][Math]::Min(78, 10 + [Math]::Floor($mb * 3))
                                                    $State.message = "Downloading update... $mb MB"
                                                }
                                            }
                                        } finally {
                                            $outStream.Close()
                                            $inStream.Close()
                                        }
                                    } finally {
                                        $resp.Close()
                                    }

                                    if (-not (Test-Path -LiteralPath $zipPath) -or ((Get-Item -LiteralPath $zipPath).Length -le 0)) {
                                        throw "Downloaded update package is empty."
                                    }

                                    # 2. Strictly verify SHA-256 checksum
                                    $State.status = "verifying"
                                    $State.pct = 84
                                    $State.message = "Checking update security signature..."

                                    $sha256Obj = [System.Security.Cryptography.SHA256]::Create()
                                    $fs = [System.IO.File]::OpenRead($zipPath)
                                    try {
                                        $hashBytes = $sha256Obj.ComputeHash($fs)
                                    } finally {
                                        $fs.Close()
                                        $sha256Obj.Dispose()
                                    }
                                    $actualHex = ([BitConverter]::ToString($hashBytes)).Replace("-", "").ToLowerInvariant()
                                    if ($actualHex -ne $expectHex) {
                                        throw "Security check failed - the downloaded update did not match its official signature, so it was stopped for your safety."
                                    }

                                    # 3. Validate every zip entry (Zip-Slip & 200 MB cap) BEFORE extracting to staging folder
                                    $State.status = "installing"
                                    $State.pct = 88
                                    $State.message = "Validating and extracting update package..."

                                    if (-not (Test-Path -LiteralPath $stageDir)) {
                                        New-Item -ItemType Directory -Path $stageDir -Force | Out-Null
                                    }
                                    $stageCanonical = [System.IO.Path]::GetFullPath($stageDir).TrimEnd('\') + '\'
                                    $maxExtractBytes = [int64](200 * 1024 * 1024)

                                    $archive = [System.IO.Compression.ZipFile]::OpenRead($zipPath)
                                    try {
                                        $totalUncompressed = [int64]0
                                        $validatedEntries = New-Object 'System.Collections.Generic.List[object]'
                                        foreach ($entry in $archive.Entries) {
                                            $rawName = $entry.FullName
                                            if ([string]::IsNullOrWhiteSpace($rawName)) { continue }
                                            $normName = $rawName.Replace('/', '\')
                                            if ([System.IO.Path]::IsPathRooted($normName) -or $normName.StartsWith('\') -or $normName -match '^[A-Za-z]:') {
                                                throw "Unsafe rooted path in update archive: $rawName"
                                            }
                                            foreach ($seg in $normName.Split('\')) {
                                                if ($seg -eq '..') {
                                                    throw "Unsafe path traversal in update archive: $rawName"
                                                }
                                            }
                                            $isDir = $rawName.EndsWith('/') -or $rawName.EndsWith('\')
                                            $destPath = [System.IO.Path]::GetFullPath((Join-Path $stageDir $normName))
                                            if ($isDir) {
                                                $destCheck = $destPath.TrimEnd('\') + '\'
                                                if (-not $destCheck.StartsWith($stageCanonical, [System.StringComparison]::OrdinalIgnoreCase)) {
                                                    throw "Archive directory escapes staging folder: $rawName"
                                                }
                                            } else {
                                                if (-not $destPath.StartsWith($stageCanonical, [System.StringComparison]::OrdinalIgnoreCase)) {
                                                    throw "Archive entry escapes staging folder: $rawName"
                                                }
                                                if ($entry.Length -lt 0) {
                                                    throw "Invalid entry size in update archive: $rawName"
                                                }
                                                $totalUncompressed += [int64]$entry.Length
                                                if ($totalUncompressed -gt $maxExtractBytes) {
                                                    throw "Update archive exceeds maximum allowed extracted size (200 MB)."
                                                }
                                            }
                                            $validatedEntries.Add([PSCustomObject]@{
                                                Entry    = $entry
                                                DestPath = $destPath
                                                IsDir    = $isDir
                                            })
                                        }

                                        $actualExtracted = [int64]0
                                        $copyBuf = New-Object byte[] 65536
                                        foreach ($item in $validatedEntries) {
                                            if ($item.IsDir) {
                                                if (-not (Test-Path -LiteralPath $item.DestPath)) {
                                                    New-Item -ItemType Directory -Path $item.DestPath -Force | Out-Null
                                                }
                                                continue
                                            }
                                            $entryParent = Split-Path -Parent $item.DestPath
                                            if ($entryParent -and (-not (Test-Path -LiteralPath $entryParent))) {
                                                New-Item -ItemType Directory -Path $entryParent -Force | Out-Null
                                            }
                                            $inEntry = $item.Entry.Open()
                                            $outEntry = [System.IO.File]::Create($item.DestPath)
                                            try {
                                                while (($nRead = $inEntry.Read($copyBuf, 0, $copyBuf.Length)) -gt 0) {
                                                    $actualExtracted += $nRead
                                                    if ($actualExtracted -gt $maxExtractBytes) {
                                                        throw "Update archive exceeded maximum extracted size (200 MB) during extraction."
                                                    }
                                                    $outEntry.Write($copyBuf, 0, $nRead)
                                                }
                                            } finally {
                                                $outEntry.Close()
                                                $inEntry.Close()
                                            }
                                        }
                                    } finally {
                                        $archive.Dispose()
                                    }

                                    # Detect whether files live at zip root or inside a single top-level wrapper folder
                                    $srcRoot = $stageDir
                                    $hasDirectMarker = (Test-Path -LiteralPath (Join-Path $stageDir "FaceStudio.ps1")) -or
                                                       (Test-Path -LiteralPath (Join-Path $stageDir "version.json")) -or
                                                       (Test-Path -LiteralPath (Join-Path $stageDir "UI"))
                                    if (-not $hasDirectMarker) {
                                        $topDirs = @(Get-ChildItem -LiteralPath $stageDir -Directory)
                                        if ($topDirs.Count -eq 1) {
                                            $cand = $topDirs[0].FullName
                                            if ((Test-Path -LiteralPath (Join-Path $cand "FaceStudio.ps1")) -or
                                                (Test-Path -LiteralPath (Join-Path $cand "version.json")) -or
                                                (Test-Path -LiteralPath (Join-Path $cand "UI"))) {
                                                $srcRoot = $cand
                                            }
                                        }
                                    }

                                    # 4. Copy ONLY allowlisted app files & folders with atomic backup + retry/backoff + rollback
                                    # Preserved unconditionally: Content\Characters\, Exports\, Photos\, graphics_settings.json, creator.json, ue_path.txt, DerivedDataCache\, Saved\
                                    $State.pct = 93
                                    $State.message = "Installing update (preserving your characters, photos & settings)..."

                                    $rootCanonical = [System.IO.Path]::GetFullPath($InstallRoot).TrimEnd('\') + '\'
                                    $allowedDirs = @(
                                        "Config",
                                        "Content\Python",
                                        "Content\Materials",
                                        "Content\Animations",
                                        "UI",
                                        "Thumbnails"
                                    )
                                    $allowedFiles = @(
                                        "Open Face Studio.bat",
                                        "MetaHumanFaceStudio.uproject",
                                        "HOW_TO_USE.txt",
                                        "README.md",
                                        "version.json",
                                        "update_config.json",
                                        "FaceStudio.ps1"
                                    )

                                    $copyPlan = New-Object 'System.Collections.Generic.List[object]'
                                    $updatedPython = $false

                                    foreach ($relDir in $allowedDirs) {
                                        $srcSub = Join-Path $srcRoot $relDir
                                        if (-not (Test-Path -LiteralPath $srcSub -PathType Container)) { continue }
                                        if ($relDir -eq "Content\Python") { $updatedPython = $true }
                                        $dstSub = Join-Path $InstallRoot $relDir
                                        $files = Get-ChildItem -LiteralPath $srcSub -Recurse -File -ErrorAction SilentlyContinue
                                        foreach ($f in $files) {
                                            $relPath = $f.FullName.Substring($srcSub.Length).TrimStart('\', '/')
                                            if ($relDir -eq "Content\Python" -and ($relPath -match '(^|[\\/])__pycache__([\\/]|$)' -or $relPath.EndsWith(".pyc", [System.StringComparison]::OrdinalIgnoreCase))) {
                                                continue
                                            }
                                            $dstFile = [System.IO.Path]::GetFullPath((Join-Path $dstSub $relPath))
                                            if (-not $dstFile.StartsWith($rootCanonical, [System.StringComparison]::OrdinalIgnoreCase)) { continue }
                                            $copyPlan.Add([PSCustomObject]@{
                                                Src = $f.FullName
                                                Dst = $dstFile
                                                Rel = $dstFile.Substring($rootCanonical.Length)
                                            })
                                        }
                                    }

                                    foreach ($relFile in $allowedFiles) {
                                        $srcFile = Join-Path $srcRoot $relFile
                                        if (-not (Test-Path -LiteralPath $srcFile -PathType Leaf)) { continue }
                                        $dstFile = [System.IO.Path]::GetFullPath((Join-Path $InstallRoot $relFile))
                                        if (-not $dstFile.StartsWith($rootCanonical, [System.StringComparison]::OrdinalIgnoreCase)) { continue }
                                        $copyPlan.Add([PSCustomObject]@{
                                            Src = $srcFile
                                            Dst = $dstFile
                                            Rel = $dstFile.Substring($rootCanonical.Length)
                                        })
                                    }

                                    if ($copyPlan.Count -eq 0) {
                                        throw "Update package contained no recognized application files."
                                    }

                                    $backedUp = New-Object 'System.Collections.Generic.List[object]'
                                    $addedFiles = New-Object 'System.Collections.Generic.List[string]'

                                    try {
                                        # Back up every existing destination file before modifying anything
                                        foreach ($op in $copyPlan) {
                                            if (Test-Path -LiteralPath $op.Dst -PathType Leaf) {
                                                $bakFile = Join-Path $backupDir $op.Rel
                                                $bakParent = Split-Path -Parent $bakFile
                                                if (-not (Test-Path -LiteralPath $bakParent)) {
                                                    New-Item -ItemType Directory -Path $bakParent -Force | Out-Null
                                                }
                                                Copy-FileWithRetry $op.Dst $bakFile 3 350
                                                $backedUp.Add([PSCustomObject]@{ Dst = $op.Dst; Bak = $bakFile })
                                            }
                                        }

                                        # Copy staged allowlisted files into $InstallRoot (with 3x350ms retry for transient AV locks)
                                        foreach ($op in $copyPlan) {
                                            $existedBefore = Test-Path -LiteralPath $op.Dst -PathType Leaf
                                            $dstParent = Split-Path -Parent $op.Dst
                                            if (-not (Test-Path -LiteralPath $dstParent)) {
                                                New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
                                            }
                                            if (-not $existedBefore) {
                                                $addedFiles.Add($op.Dst)
                                            }
                                            Copy-FileWithRetry $op.Src $op.Dst 3 350
                                        }

                                        # Clean stale Python bytecode caches after updating Content\Python
                                        if ($updatedPython) {
                                            $pyDir = Join-Path $InstallRoot "Content\Python"
                                            if (Test-Path -LiteralPath $pyDir -PathType Container) {
                                                Get-ChildItem -LiteralPath $pyDir -Directory -Recurse -Filter "__pycache__" -ErrorAction SilentlyContinue | ForEach-Object {
                                                    Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue
                                                }
                                            }
                                        }
                                    } catch {
                                        $rollbackFailed = $false
                                        foreach ($bItem in $backedUp) {
                                            try {
                                                if (Test-Path -LiteralPath $bItem.Bak -PathType Leaf) {
                                                    $bParent = Split-Path -Parent $bItem.Dst
                                                    if (-not (Test-Path -LiteralPath $bParent)) {
                                                        New-Item -ItemType Directory -Path $bParent -Force | Out-Null
                                                    }
                                                    Copy-FileWithRetry $bItem.Bak $bItem.Dst 3 350
                                                }
                                            } catch {
                                                $rollbackFailed = $true
                                            }
                                        }
                                        foreach ($newFile in $addedFiles) {
                                            try {
                                                if (Test-Path -LiteralPath $newFile -PathType Leaf) {
                                                    Remove-Item -LiteralPath $newFile -Force -ErrorAction Stop
                                                }
                                            } catch {
                                                $rollbackFailed = $true
                                            }
                                        }
                                        if ($rollbackFailed) {
                                            throw "Update stopped because a file was locked, and automatic restore could not finish. Your backup was kept at: $backupDir"
                                        }
                                        throw "Update could not finish because a file was in use. Your previous version was safely restored."
                                    }

                                    $State.pct = 100
                                    $State.status = "done"
                                    $State.message = "Updated to v$($State.latest_version)! Relaunching Canvas Face Studio..."
                                    $State.relaunch = $true
                                } catch {
                                    $State.status = "error"
                                    $State.pct = 0
                                    $rawErr = $_.Exception.Message
                                    if ($rawErr -match 'security|signature|restored|restore|backup|empty|unsafe|archive|stopped|HTTPS|blocked') {
                                        $State.message = $rawErr
                                    } else {
                                        $State.message = "Update could not finish right now. Please check your connection and try again."
                                    }
                                } finally {
                                    if (Test-Path -LiteralPath $zipPath) {
                                        Remove-Item -LiteralPath $zipPath -Force -ErrorAction SilentlyContinue
                                    }
                                    if (Test-Path -LiteralPath $stageDir) {
                                        Remove-Item -LiteralPath $stageDir -Recurse -Force -ErrorAction SilentlyContinue
                                    }
                                    # NEVER delete $backupDir if rollback failed so the user retains their intact backup!
                                    if ((-not $rollbackFailed) -and (Test-Path -LiteralPath $backupDir)) {
                                        Remove-Item -LiteralPath $backupDir -Recurse -Force -ErrorAction SilentlyContinue
                                    }
                                }
                            }).AddArgument($updState).AddArgument($foundUpdate.zip_url).AddArgument($foundUpdate.sha256).AddArgument($Root).AddArgument($TmpDir).AddArgument($isTestMode).AddArgument($localVerStr)

                            $workerAsync = $workerPs.BeginInvoke()
                        }
                    } else {
                        $ok = $false
                        $msg = "Unknown update action."
                    }

                    $respObj = [ordered]@{ ok = $ok; message = $msg }
                    $respJson = ($respObj | ConvertTo-Json -Compress -Depth 4)
                    Send-HttpResponse $stream "200 OK" "application/json; charset=utf-8" ([System.Text.Encoding]::UTF8.GetBytes($respJson))
                } else {
                    Send-HttpResponse $stream "404 Not Found" "text/plain" ([System.Text.Encoding]::UTF8.GetBytes("Not found"))
                }
            } catch {} finally {
                try { $client.Close() } catch {}
            }
        }
    } finally {
        try { $listener.Stop() } catch {}
        if ($workerPs) {
            try {
                if ($workerAsync -and (-not $workerAsync.IsCompleted)) { $workerPs.Stop() }
                $workerPs.Dispose()
            } catch {}
        }
        if ($tracker -and $tracker.Proc -and (-not $tracker.Proc.HasExited)) {
            try { $tracker.Proc.CloseMainWindow() | Out-Null } catch {}
        } elseif ($bProc -and (-not $bProc.HasExited)) {
            try { $bProc.CloseMainWindow() | Out-Null } catch {}
        }
        foreach ($cp in (Get-ProfileBrowserProcs $updProfile)) {
            Stop-Process -Id $cp.ProcessId -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $updProfile) {
            Remove-Item -LiteralPath $updProfile -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    if ($updState.relaunch -and (Test-Path -LiteralPath $PendingUpdateFile)) {
        Remove-Item -LiteralPath $PendingUpdateFile -Force -ErrorAction SilentlyContinue
    }
    return [bool]$updState.relaunch
}

function Invoke-AutoUpdater {
    if ($SkipUpdateCheck) { return $false }

    # Explicit test modes run a fast synchronous check (1.5s timeout) so updater tests remain deterministic
    if ($TestUpdateManifestUrl -or $TestUpdateOnly) {
        $found = Find-AvailableUpdate 1500
        if (-not $found) { return $false }
        return (Invoke-UpdateDialog $found)
    }

    # Normal launch: 0 ms network blocking! Only check locally cached pending_update.json from the previous async check.
    # Fresh network checks run asynchronously AFTER UE 5.9 + boot.html launch so startup is never delayed.
    $cached = Get-CachedPendingUpdate
    if (-not $cached) { return $false }
    return (Invoke-UpdateDialog $cached)
}

function Get-SetupState {
    $hasEpic = Test-EpicLauncherInstalled
    if ($script:EpicDlState.dl_state -eq "installing" -and $hasEpic) {
        $script:EpicDlState.dl_state = "done"
        $script:EpicDlState.dl_pct = 100
        $script:EpicDlState.dl_msg = "Epic Games Launcher installed! Click Open Epic Games Launcher below."
    }

    if ($TestSetupMode -eq "no_epic") {
        return [ordered]@{
            has_ue            = $false
            ue_path           = ""
            has_core          = $false
            has_epic_launcher = $false
            ready             = $false
            dl_state          = $script:EpicDlState.dl_state
            dl_pct            = [int]$script:EpicDlState.dl_pct
            dl_msg            = $script:EpicDlState.dl_msg
        }
    }
    if ($TestSetupMode -eq "no_ue") {
        return [ordered]@{
            has_ue            = $false
            ue_path           = ""
            has_core          = $false
            has_epic_launcher = $hasEpic
            ready             = $false
            dl_state          = $script:EpicDlState.dl_state
            dl_pct            = [int]$script:EpicDlState.dl_pct
            dl_msg            = $script:EpicDlState.dl_msg
        }
    }
    if ($TestSetupMode -eq "no_core") {
        $u = Find-UnrealEditor
        if (-not $u) { $u = "C:\Program Files\Epic Games\UE_5.9\Engine\Binaries\Win64\UnrealEditor.exe" }
        return [ordered]@{
            has_ue            = $true
            ue_path           = $u
            has_core          = $false
            has_epic_launcher = $hasEpic
            ready             = $false
            dl_state          = $script:EpicDlState.dl_state
            dl_pct            = [int]$script:EpicDlState.dl_pct
            dl_msg            = $script:EpicDlState.dl_msg
        }
    }
    $u = Find-UnrealEditor
    $c = if ($u) { Test-MetaHumanCoreData $u } else { $false }
    return [ordered]@{
        has_ue            = [bool]$u
        ue_path           = if ($u) { $u } else { "" }
        has_core          = [bool]$c
        has_epic_launcher = $hasEpic
        ready             = ([bool]$u -and [bool]$c)
        dl_state          = $script:EpicDlState.dl_state
        dl_pct            = [int]$script:EpicDlState.dl_pct
        dl_msg            = $script:EpicDlState.dl_msg
    }
}

function Invoke-SetupAssistant {
    $setupPort = Find-FreePort 18540
    $listener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $setupPort)
    $listener.Start()
    $setupUrl = "http://127.0.0.1:$setupPort/"
    $browser = if ($NoBrowser) { $null } else { Find-AppBrowser }
    $setupProfile = Join-Path $TmpDir "setup_profile_$setupPort"
    $bProc = $null
    $tracker = $null
    $wantLaunch = $false

    try {
        $loopStart = [DateTime]::UtcNow
        $lastHttpActivity = $null

        if (-not $NoBrowser) {
            if ($browser) {
                $bProc = Start-Process -FilePath $browser -ArgumentList @(
                    "--app=`"$setupUrl`"",
                    "--window-size=660,760",
                    "--user-data-dir=`"$($setupProfile.TrimEnd('\'))`"",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-extensions",
                    "--disable-background-mode"
                ) -PassThru
                $tracker = New-BrowserTracker $bProc $browser $setupProfile 12.0 4.5
            } else {
                Start-Process $setupUrl | Out-Null
            }
        }

        $htmlBytes = [System.IO.File]::ReadAllBytes($SetupHtml)

        while (-not $wantLaunch) {
            $setupBusy = ($script:EpicDlState.dl_state -in @("downloading", "installing")) -or $script:PickerState.active
            if ($tracker) {
                try {
                    $hasWin = Test-ProcHasVisibleWindow $tracker.Proc
                    if (-not $hasWin) {
                        $foundProc = Find-ProfileWindowProcess $tracker
                        if ($foundProc) {
                            $tracker.Proc = $foundProc
                            $hasWin = $true
                        }
                    }

                    if ($hasWin) {
                        $tracker.WindowSeen = $true
                        $tracker.NoWindowTicks = 0
                    } elseif ($tracker.Proc -and $tracker.Proc.HasExited -and (-not $setupBusy)) {
                        $elapsed = ([DateTime]::UtcNow - $tracker.LaunchTime).TotalSeconds
                        if ((-not $tracker.HandedOff) -and (-not $tracker.WindowSeen) -and ($elapsed -lt $tracker.HandoffGraceSec)) {
                            $tracker.HandedOff = $true
                            $tracker.HandoffDeadline = [DateTime]::UtcNow.AddSeconds(12)
                        } elseif ($tracker.HandedOff) {
                            if ($tracker.WindowSeen) {
                                $tracker.NoWindowTicks++
                                if ($tracker.NoWindowTicks -ge 25) { break }
                            } elseif ($null -ne $tracker.HandoffDeadline -and [DateTime]::UtcNow -ge $tracker.HandoffDeadline) {
                                $recentHttp = ($null -ne $lastHttpActivity) -and (([DateTime]::UtcNow - $lastHttpActivity).TotalSeconds -lt 75.0)
                                if (-not $recentHttp) { break }
                            }
                        } else {
                            break
                        }
                    } elseif ($tracker.WindowSeen -and (-not $setupBusy)) {
                        $tracker.NoWindowTicks++
                        if ($tracker.NoWindowTicks -ge 25) { break }
                    }
                } catch {}
            } elseif (-not $NoBrowser) {
                # Zombie-loop guard when no Edge/Chrome/Brave app browser was found (default browser fallback)
                $now = [DateTime]::UtcNow
                if (-not $setupBusy) {
                    if ($null -eq $lastHttpActivity) {
                        if (($now - $loopStart).TotalSeconds -ge 45.0) { break }
                    } elseif (($now - $lastHttpActivity).TotalSeconds -ge 120.0) {
                        break
                    }
                }
            } else {
                $refTime = if ($null -ne $lastHttpActivity) { $lastHttpActivity } else { $loopStart }
                if ((-not $setupBusy) -and (([DateTime]::UtcNow - $refTime).TotalSeconds -ge 1800.0)) { break }
            }

            if (-not $listener.Pending()) {
                Start-Sleep -Milliseconds 60
                continue
            }
            $client = $listener.AcceptTcpClient()
            try {
                $client.ReceiveTimeout = 3000
                $stream = $client.GetStream()
                $req = Read-HttpRequest $stream
                if (-not $req) { continue }
                $lastHttpActivity = [DateTime]::UtcNow

                if ($req.Method -eq 'POST' -and (-not (Test-LocalPostOrigin $req $setupPort))) {
                    $forbJson = '{"ok":false,"message":"Forbidden origin."}'
                    Send-HttpResponse $stream "403 Forbidden" "application/json; charset=utf-8" ([System.Text.Encoding]::UTF8.GetBytes($forbJson))
                    continue
                }

                if ($req.Method -eq 'GET' -and ($req.Path -eq '/' -or $req.Path -eq '/setup.html')) {
                    Send-HttpResponse $stream "200 OK" "text/html; charset=utf-8" $htmlBytes
                } elseif ($req.Method -eq 'GET' -and $req.Path -eq '/api/check') {
                    $json = (Get-SetupState | ConvertTo-Json -Compress -Depth 4)
                    Send-HttpResponse $stream "200 OK" "application/json; charset=utf-8" ([System.Text.Encoding]::UTF8.GetBytes($json))
                } elseif ($req.Method -eq 'POST' -and $req.Path -eq '/api/action') {
                    $actObj = $null
                    try { $actObj = $req.Body | ConvertFrom-Json } catch {}
                    $act = if ($actObj) { "$($actObj.action)" } else { "" }
                    $msg = ""
                    $ok = $true

                    if ($act -eq "auto_install_epic") {
                        $dlRes = Start-EpicInstallerDownload
                        $ok = [bool]$dlRes.ok
                        $msg = $dlRes.message
                    } elseif ($act -eq "download_ue") {
                        Start-Process "https://www.unrealengine.com/en-US/download" | Out-Null
                        $msg = "Opened Unreal Engine download page in your browser."
                    } elseif ($act -eq "open_epic_library") {
                        $opened = Open-EpicUnrealLibrary
                        $msg = if ($opened) { "Opening Epic Games Launcher..." } else { "Opened Epic Games download page." }
                    } elseif ($act -eq "open_metahuman_docs") {
                        Start-Process "https://dev.epicgames.com/documentation/en-us/metahuman/metahuman-creator-in-unreal-engine" | Out-Null
                        $msg = "Opened Epic MetaHuman setup guide."
                    } elseif ($act -eq "locate_ue") {
                        $pickRes = Pick-UnrealEditor
                        $ok = [bool]$pickRes.ok
                        $msg = $pickRes.message
                    } elseif ($act -eq "reset_ue_path") {
                        if (Test-Path -LiteralPath $ConfigFile) {
                            Remove-Item -LiteralPath $ConfigFile -Force -ErrorAction SilentlyContinue
                        }
                        $msg = "Reset saved Unreal Engine path. Re-scanning your PC..."
                    } elseif ($act -eq "launch") {
                        $stNow = Get-SetupState
                        if ($stNow.ready) {
                            $wantLaunch = $true
                            $msg = "Launching Canvas Face Studio..."
                        } else {
                            $ok = $false
                            $msg = "Finish installing the missing requirement first."
                        }
                    } else {
                        $ok = $false
                        $msg = "Unknown setup action."
                    }

                    $respObj = [ordered]@{ ok = $ok; message = $msg; state = (Get-SetupState) }
                    $respJson = ($respObj | ConvertTo-Json -Compress -Depth 5)
                    Send-HttpResponse $stream "200 OK" "application/json; charset=utf-8" ([System.Text.Encoding]::UTF8.GetBytes($respJson))
                } else {
                    Send-HttpResponse $stream "404 Not Found" "text/plain" ([System.Text.Encoding]::UTF8.GetBytes("Not found"))
                }
            } catch {} finally {
                try { $client.Close() } catch {}
            }
        }
    } finally {
        try { $listener.Stop() } catch {}
        if ($script:EpicDlPs) {
            try {
                if ($script:EpicDlState.dl_state -eq "downloading" -and $script:EpicDlAsync -and (-not $script:EpicDlAsync.IsCompleted)) {
                    $script:EpicDlPs.Stop()
                }
                $script:EpicDlPs.Dispose()
            } catch {}
            $script:EpicDlPs = $null
            $script:EpicDlAsync = $null
        }
        if ($script:PickerPs) {
            try {
                if ($script:PickerAsync -and $script:PickerAsync.IsCompleted) {
                    try { $script:PickerPs.EndInvoke($script:PickerAsync) | Out-Null } catch {}
                    $script:PickerPs.Dispose()
                    if ($script:PickerRs) { $script:PickerRs.Close(); $script:PickerRs.Dispose() }
                } else {
                    try { $script:PickerPs.BeginStop($null, $null) | Out-Null } catch {}
                }
            } catch {}
            $script:PickerPs = $null
            $script:PickerRs = $null
            $script:PickerAsync = $null
            $script:PickerState.active = $false
        }
        if ($tracker -and $tracker.Proc -and (-not $tracker.Proc.HasExited)) {
            try { $tracker.Proc.CloseMainWindow() | Out-Null } catch {}
        } elseif ($bProc -and (-not $bProc.HasExited)) {
            try { $bProc.CloseMainWindow() | Out-Null } catch {}
        }
        foreach ($cp in (Get-ProfileBrowserProcs $setupProfile)) {
            Stop-Process -Id $cp.ProcessId -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $setupProfile) {
            Remove-Item -LiteralPath $setupProfile -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
    return $wantLaunch
}

function Test-ServerHttpReady([int]$Port, [string]$Token) {
    try {
        $req = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:$Port/api/status")
        $req.Method = "GET"
        $req.Timeout = 600
        $req.ReadWriteTimeout = 600
        $req.Headers.Add("X-CFS-Token", $Token)
        $resp = $req.GetResponse()
        try {
            $sr = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
            try { $raw = $sr.ReadToEnd() } finally { $sr.Dispose() }
            if ($raw) {
                $obj = $raw | ConvertFrom-Json
                return ([bool]$obj.ready)
            }
        } finally {
            $resp.Close()
        }
    } catch {}
    return $false
}

function Show-BootCrashDialog([string]$LogPath, [int]$ExitCode) {
    $extraHint = ""
    if ($LogPath -and (Test-Path -LiteralPath $LogPath -PathType Leaf)) {
        try {
            $tail = (Get-Content -LiteralPath $LogPath -Tail 40 -ErrorAction SilentlyContinue) -join "`n"
            if ($tail -match '(?i)Out of video memory|DXGI_ERROR_DEVICE_REMOVED|DXGI_ERROR_DEVICE_HUNG|GPU crashed') {
                $extraHint = "`r`nDetected hint: Your graphics card ran out of memory or reset while loading. Try closing other 3D apps/games or updating your GPU driver."
            } elseif ($tail -match '(?i)MetaHuman.*(missing|failed|not found)|Plugin .* failed to load') {
                $extraHint = "`r`nDetected hint: A MetaHuman plugin or core pack file could not be loaded. Check MetaHuman Creator Core Data in Epic Games Launcher -> UE 5.9 -> Options."
            }
        } catch {}
    }

    $codeNote = if ($ExitCode -ne 0) { " (exit code $ExitCode)" } else { "" }
    $msg = "Canvas Face Studio could not finish starting because Unreal Engine 5.9 closed unexpectedly before the studio was ready$codeNote.$extraHint`r`n`r`nCommon fixes:`r`n- Make sure Unreal Engine 5.9 has ""MetaHuman Creator Core Data"" checked in Epic Games Launcher -> Options.`r`n- Close other heavy 3D apps or games to free up graphics memory, then try again.`r`n- If this keeps happening, update your graphics driver.`r`n`r`nLog file:`r`n$LogPath`r`n`r`nWould you like to open the folder containing this log file?"

    $res = Show-TopMostMessageBox `
        -Message $msg `
        -Title "Canvas Face Studio - Startup Problem" `
        -Buttons ([System.Windows.Forms.MessageBoxButtons]::YesNo) `
        -Icon ([System.Windows.Forms.MessageBoxIcon]::Warning)

    if ($res -eq [System.Windows.Forms.DialogResult]::Yes) {
        try {
            if ($LogPath -and (Test-Path -LiteralPath $LogPath -PathType Leaf)) {
                Start-Process explorer.exe -ArgumentList "/select,`"$LogPath`"" | Out-Null
            } elseif (Test-Path -LiteralPath $LogsDir -PathType Container) {
                Start-Process explorer.exe -ArgumentList "`"$LogsDir`"" | Out-Null
            }
        } catch {}
    }
}

# Main execution wrapped in try/finally so the single-instance mutex and background tasks ALWAYS release cleanly
try {
    # 0. Non-blocking update check (0 ms local cache check on normal launch; synchronous only in explicit test modes)
    $appliedUpdate = Invoke-AutoUpdater
    if ($appliedUpdate) {
        Release-SingleInstanceMutex
        if (-not $NoRelaunch) {
            Start-Process -FilePath "powershell.exe" -ArgumentList @(
                "-STA", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
                "-File", "`"$ScriptPath`"", "-SkipUpdateCheck"
            ) | Out-Null
        }
        exit 0
    }
    if ($TestUpdateOnly) { exit 0 }

    # 1. Verify UE 5.9 + MetaHuman Core Data (launch guided Setup Assistant if either is missing)
    $st = Get-SetupState
    if (-not $st.ready) {
        $proceed = Invoke-SetupAssistant
        if (-not $proceed) { exit 0 }
        $st = Get-SetupState
        if (-not $st.ready) { exit 0 }
    }
    $ue = $st.ue_path

    # 2. Launch hidden UE 5.9 bridge server (inside Kill-On-Close Job Object) with per-session auth token
    $port = Find-FreePort 18492
    $rngBytes = New-Object byte[] 16
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($rngBytes) } finally { $rng.Dispose() }
    $sessionToken = ([BitConverter]::ToString($rngBytes)).Replace("-", "").ToLowerInvariant()

    $env:MHFS_LAUNCH = "server"
    $env:MHFS_PORT = "$port"
    $env:MHFS_TOKEN = $sessionToken
    $env:MHFS_UE_EXE = $ue
    $env:MHFS_DEFAULT_QUALITY = Get-DefaultQualityMode

    $logFile = Join-Path $LogsDir "ue_bridge.log"
    $cmdLine = "`"$ue`" `"$UProject`" -unattended -nosplash -NoSound -notrace -NoCrashReportClient -abslog=`"$logFile`""
    $desk = [IntPtr]::Zero
    $job = [IntPtr]::Zero
    $uePid = [HiddenDesktopLauncher]::StartHidden($cmdLine, $Root, [ref]$desk, [ref]$job)
    $ueProc = $null
    try { $ueProc = [System.Diagnostics.Process]::GetProcessById($uePid) } catch {}

    # 3. Open sleek chromeless app window (Edge/Chrome/Brave --app mode) with properly percent-encoded file:/// URI
    $bootUrl = (ConvertTo-FileUri $BootHtml) + "?port=$port&token=$sessionToken"
    $browser = if ($NoBrowser) { $null } else { Find-AppBrowser }
    $profileDir = Join-Path $TmpDir "browser_profile_$port"

    # Kick off non-blocking background update check AFTER launching UE & boot window
    Start-BackgroundUpdateCheck

    $httpReady = $false
    $userClosedWindow = $false
    $ueExitedUnexpectedly = $false
    $ueExitCode = 0
    $bProc = $null
    $tracker = $null

    try {
        $lastReadyProbe = [DateTime]::MinValue

        if (-not $NoBrowser -and $browser) {
            $bProc = Start-Process -FilePath $browser -ArgumentList @(
                "--app=`"$bootUrl`"",
                "--window-size=1380,880",
                "--user-data-dir=`"$($profileDir.TrimEnd('\'))`"",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--disable-background-mode"
            ) -PassThru
            $tracker = New-BrowserTracker $bProc $browser $profileDir 12.0 4.5

            while ($true) {
                # Reap completed async update check early so its thread/memory is released promptly
                if ($script:BgUpdatePs -and $script:BgUpdateAsync -and $script:BgUpdateAsync.IsCompleted) {
                    Stop-BackgroundUpdateCheck
                }

                # Check if UE process exited (fast .HasExited instead of spawning Get-Process every tick)
                $ueAlive = if ($ueProc) { (-not $ueProc.HasExited) } else { [bool](Get-Process -Id $uePid -ErrorAction SilentlyContinue) }
                if (-not $ueAlive) {
                    if ($ueProc) { try { $ueExitCode = $ueProc.ExitCode } catch {} }
                    if (-not $httpReady) {
                        # One final check in case UE reached ready just before exiting
                        if (Test-ServerHttpReady $port $sessionToken) { $httpReady = $true }
                    }
                    if (-not $httpReady) {
                        if ($ueExitCode -ne 0 -or $tracker.TrackingMode -ne "ue_only") {
                            $ueExitedUnexpectedly = $true
                        }
                    }
                    break
                }

                Invoke-RevealHandler

                # Lightweight local ready probe (every 1.5s ONLY until server reports ready; 0 probes afterward)
                if ((-not $httpReady) -and (([DateTime]::UtcNow - $lastReadyProbe).TotalSeconds -ge 1.5)) {
                    $lastReadyProbe = [DateTime]::UtcNow
                    if (Test-ServerHttpReady $port $sessionToken) {
                        $httpReady = $true
                    }
                }

                if ($tracker.TrackingMode -eq "ue_only") {
                    Start-Sleep -Milliseconds 500
                    continue
                }

                if ($tracker.Proc -and $tracker.Proc.HasExited) {
                    $elapsedSec = ([DateTime]::UtcNow - $tracker.LaunchTime).TotalSeconds
                    if ((-not $tracker.WindowSeen) -and ($elapsedSec -lt $tracker.HandoffGraceSec)) {
                        # Edge/Chrome cold-handoff grace window (up to 12s, throttled WMI checks every ~2.5s)
                        $handoffDeadline = [DateTime]::UtcNow.AddSeconds(12)
                        $foundProc = $null
                        while ([DateTime]::UtcNow -lt $handoffDeadline) {
                            Start-Sleep -Milliseconds 500
                            Invoke-RevealHandler
                            $stillUe = if ($ueProc) { (-not $ueProc.HasExited) } else { [bool](Get-Process -Id $uePid -ErrorAction SilentlyContinue) }
                            if (-not $stillUe) { break }
                            if (([DateTime]::UtcNow - $tracker.LastWmiCheck).TotalSeconds -ge 2.5) {
                                $foundProc = Find-ProfileWindowProcess $tracker -ForceWmi
                                if ($foundProc) { break }
                            }
                        }
                        $stillUeAfter = if ($ueProc) { (-not $ueProc.HasExited) } else { [bool](Get-Process -Id $uePid -ErrorAction SilentlyContinue) }
                        if (-not $stillUeAfter) { continue }
                        if ($foundProc) {
                            $tracker.Proc = $foundProc
                            $tracker.WindowSeen = $true
                            $tracker.NoWindowTicks = 0
                            continue
                        } else {
                            # Browser merged into an existing instance without a tracked profile proc;
                            # wait on UE until it exits cleanly (via /api/window_closed or user closing).
                            $tracker.TrackingMode = "ue_only"
                            continue
                        }
                    } else {
                        # Tracked process exited after grace period - do 1 single confirming check for another window in this profile
                        $otherProc = Find-ProfileWindowProcess $tracker -ForceWmi
                        if ($otherProc) {
                            $tracker.Proc = $otherProc
                            $tracker.WindowSeen = $true
                            $tracker.NoWindowTicks = 0
                            continue
                        }
                        $userClosedWindow = $true
                        break
                    }
                }

                Start-Sleep -Milliseconds 500
                Invoke-RevealHandler

                # Fast zero-WMI window check via Process.MainWindowHandle + Win32 EnumWindows(PID)
                try {
                    $hasWin = Test-ProcHasVisibleWindow $tracker.Proc
                    if (-not $hasWin) {
                        # Only fall back to WMI at most every 4.5s (and only if our tracked proc lost its visible window)
                        $otherProc = Find-ProfileWindowProcess $tracker
                        if ($otherProc) {
                            $tracker.Proc = $otherProc
                            $hasWin = $true
                        }
                    }

                    if ($hasWin) {
                        $tracker.WindowSeen = $true
                        $tracker.NoWindowTicks = 0
                    } elseif ($tracker.WindowSeen) {
                        $tracker.NoWindowTicks++
                        if ($tracker.NoWindowTicks -ge 4) {
                            # Final single confirmation before shutting down UE
                            $confirmProc = Find-ProfileWindowProcess $tracker -ForceWmi
                            if ($confirmProc) {
                                $tracker.Proc = $confirmProc
                                $tracker.NoWindowTicks = 0
                            } else {
                                $userClosedWindow = $true
                                break
                            }
                        }
                    }
                } catch {}
            }

            if ($tracker.Proc -and (-not $tracker.Proc.HasExited)) {
                try { $tracker.Proc.CloseMainWindow() | Out-Null } catch {}
            }
            if ($bProc -and (-not $bProc.HasExited)) {
                try { $bProc.CloseMainWindow() | Out-Null } catch {}
            }
        } else {
            if (-not $NoBrowser) {
                Start-Process $bootUrl | Out-Null
            }
            while ($true) {
                if ($script:BgUpdatePs -and $script:BgUpdateAsync -and $script:BgUpdateAsync.IsCompleted) {
                    Stop-BackgroundUpdateCheck
                }
                $ueAlive = if ($ueProc) { (-not $ueProc.HasExited) } else { [bool](Get-Process -Id $uePid -ErrorAction SilentlyContinue) }
                if (-not $ueAlive) {
                    if ($ueProc) { try { $ueExitCode = $ueProc.ExitCode } catch {} }
                    if ((-not $httpReady) -and ($ueExitCode -ne 0)) {
                        $ueExitedUnexpectedly = $true
                    }
                    break
                }
                if ((-not $httpReady) -and (([DateTime]::UtcNow - $lastReadyProbe).TotalSeconds -ge 1.5)) {
                    $lastReadyProbe = [DateTime]::UtcNow
                    if (Test-ServerHttpReady $port $sessionToken) {
                        $httpReady = $true
                    }
                }
                Start-Sleep -Milliseconds 600
                Invoke-RevealHandler
            }
        }
    } finally {
        Stop-BackgroundUpdateCheck

        # 1. Politely tell UE to save any unsaved edits and exit cleanly (authenticated with session token)
        $ueStillRunning = if ($ueProc) { (-not $ueProc.HasExited) } else { [bool](Get-Process -Id $uePid -ErrorAction SilentlyContinue) }
        if ($ueStillRunning) {
            try {
                Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/shutdown" -Method Post -Headers @{ "X-CFS-Token" = $sessionToken } -Body "{}" -ContentType "application/json" -TimeoutSec 4 | Out-Null
            } catch {}
            for ($i = 0; $i -lt 15; $i++) {
                $stillUp = if ($ueProc) { (-not $ueProc.HasExited) } else { [bool](Get-Process -Id $uePid -ErrorAction SilentlyContinue) }
                if (-not $stillUp) { break }
                Start-Sleep -Milliseconds 400
            }
        }
        # 2. Terminate entire UE process tree (UnrealEditor + ShaderCompileWorker) via Job Object
        if ($job -ne [IntPtr]::Zero) {
            [HiddenDesktopLauncher]::TerminateAndCloseJob($job)
            $job = [IntPtr]::Zero
        }
        $still = Get-Process -Id $uePid -ErrorAction SilentlyContinue
        if ($still) {
            Stop-Process -Id $uePid -Force -ErrorAction SilentlyContinue
        }
        # 3. Clean up any lingering background browser processes tied to this session's profile dir
        foreach ($cp in (Get-ProfileBrowserProcs $profileDir)) {
            Stop-Process -Id $cp.ProcessId -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $profileDir) {
            Remove-Item -LiteralPath $profileDir -Recurse -Force -ErrorAction SilentlyContinue
        }
        if ($desk -ne [IntPtr]::Zero) {
            [HiddenDesktopLauncher]::CloseDesktop($desk) | Out-Null
        }
    }

    # Visible crash recovery: if hidden UE 5.9 exited unexpectedly during boot before HTTP ready, inform the user clearly
    if ($ueExitedUnexpectedly -and (-not $userClosedWindow) -and (-not $NoBrowser) -and (-not (Test-Path -LiteralPath $SwitchFile))) {
        Show-BootCrashDialog $logFile $ueExitCode
    }

    # 4. If user clicked "Open in Unreal", open visible native editor on real desktop
    if (Test-Path -LiteralPath $SwitchFile) {
        try {
            $sw = Get-Content -LiteralPath $SwitchFile -Raw | ConvertFrom-Json
            Remove-Item -LiteralPath $SwitchFile -Force -ErrorAction SilentlyContinue
            $psi = New-Object System.Diagnostics.ProcessStartInfo
            $psi.FileName = $ue
            $psi.Arguments = "`"$UProject`""
            $psi.UseShellExecute = $false
            $psi.EnvironmentVariables.Remove("MHFS_TOKEN")
            $psi.EnvironmentVariables["MHFS_LAUNCH"] = "native"
            $psi.EnvironmentVariables["MHFS_MODE"] = "open"
            $psi.EnvironmentVariables["MHFS_ASSET"] = "$($sw.asset_path)"
            [System.Diagnostics.Process]::Start($psi) | Out-Null
        } catch {}
    }
} finally {
    Stop-BackgroundUpdateCheck
    Release-SingleInstanceMutex
}
