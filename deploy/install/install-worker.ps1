# Rook: make this Windows machine a worker of a Rook hub that is already running (brief W1).
#
#   & ([scriptblock]::Create((irm https://raw.githubusercontent.com/Bake-Ware/rook/REF/deploy/install/install-worker.ps1))) HUB_URL -Code CODE -Ref REF
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\install-worker.ps1 HUB_URL -Code CODE   # from Rook's source: installs that tree
#
# Windows 10 or 11, x64. It puts everything in one folder of its own (its own uv, Python 3.12, venv, the
# worker's source and its state), registers one scheduled task, joins the hub and starts the worker. Nothing
# else on the machine is touched, so it runs beside a 0.4 or 0.5 worker. The worker is named as the machine is.
# Run elevated (as an administrator, or as SYSTEM) the task starts at boot, with no one signed in; run as a
# plain user it starts when that user signs in, and says so.
#
#   HUB_URL       the hub's address as this machine reaches it, such as http://192.168.1.185:8740
#   -Code CODE    a join token from the hub (token.create {"purpose": "join"}): approved at once.
#                 Without one the worker knocks and waits until someone approves it on the hub.
#   -Ref REF      the Rook branch, tag or commit to install (default: the $DefaultRef line below).
#                 A script run from a Rook source tree installs that tree instead.
#   -Dir DIR      where it lives (default %USERPROFILE%\.rook-core; %ProgramData%\rook-core as SYSTEM)
#   -Name NAME    the scheduled task's name (default rook-core-worker)
#   -Uninstall    stop it and remove its task and its folder (the hub keeps the worker's record)
#
# Run again, it updates: new code at -Ref, same folder, same identity on the hub, no second join; HUB_URL
# may be left out then. Run through the worker it updates, it hands itself to a scheduled task of its own
# (stopping the worker would end it otherwise) and says where its output goes.
param(
    [Parameter(Position = 0)][string]$Hub = "",
    [string]$Code = "",
    [string]$Ref = "",
    [string]$Dir = "",
    [string]$Name = "rook-core-worker",
    [switch]$Uninstall,
    [switch]$Detached,
    [switch]$Help
)

# REF: what a download installs, the house-agent branch until there is a tag. UV: the uv release it fetches.
$DefaultRef = "house-agent"
$UvVersion = "0.12.24"
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

if ($Help) {
    Write-Output "install-worker.ps1 HUB_URL [-Code CODE] [-Ref REF] [-Dir DIR] [-Name NAME]"
    Write-Output "install-worker.ps1 [-Ref REF] [-Dir DIR] [-Name NAME]      (again: an update, same identity)"
    Write-Output "install-worker.ps1 -Uninstall [-Dir DIR] [-Name NAME]"
    Write-Output "More: the top of deploy/install/install-worker.ps1 and docs/upgrade-from-0.5.md in Bake-Ware/rook."
    exit 0
}

function Say([string]$text) { Write-Output "  $text" }
function Step([string]$text) { Write-Output $text }
function Die([string]$text, [string]$log = "") {
    [Console]::Error.WriteLine("Rook worker install stopped: $text")
    if ($log -and (Test-Path -LiteralPath $log)) {
        $last = @(Get-Content -LiteralPath $log -Tail 5 -ErrorAction SilentlyContinue)
        if ($last.Count) {
            [Console]::Error.WriteLine("  last lines of ${log}:")
            foreach ($line in $last) { [Console]::Error.WriteLine("    $line") }
        }
    }
    exit 1
}

# -- who runs this, and where it goes ------------------------------------------------------------------
$Me = [Security.Principal.WindowsIdentity]::GetCurrent()
$IsSystem = $Me.IsSystem
$IsAdmin = (New-Object Security.Principal.WindowsPrincipal $Me).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$MachineName = [Net.Dns]::GetHostName()
if (-not $Ref) { $Ref = $DefaultRef }
if (-not $Dir) {
    if ($IsSystem) { $Dir = Join-Path $env:ProgramData "rook-core" } else { $Dir = Join-Path $env:USERPROFILE ".rook-core" }
}
if (-not [IO.Path]::IsPathRooted($Dir)) { Die "-Dir is a full path, such as $env:USERPROFILE\.rook-core" }
$Root = [IO.Path]::GetFullPath($Dir).TrimEnd("\")
if ($Name -notmatch '^[a-z0-9-]+$') { Die "-Name is lowercase letters, digits and -" }
if ($Hub -and $Hub -notmatch '^https?://.+') { Die "$Hub is not a hub address; give it as http://HOST:PORT" }
$Hub = $Hub.TrimEnd("/")

$Src = Join-Path $Root "src"
$BootDir = Join-Path $Root "boot"
$Boot = Join-Path $BootDir "rook_windows.py"
$Venv = Join-Path $Root "venv"
$Py = Join-Path $Venv "Scripts\python.exe"
$Pyw = Join-Path $Venv "Scripts\pythonw.exe"
$Uv = Join-Path $Root "bin\uv.exe"
$State = Join-Path $Root "worker"
$Facts = Join-Path $Root "install.json"
$Log = Join-Path $Root "install.log"
$Mark = "Made by Rook's worker installer (deploy/install/install-worker.ps1) for $Root; -Uninstall removes it."

function Fact([string]$key) {
    try { return (Get-Content -LiteralPath $Facts -Raw -Encoding UTF8 | ConvertFrom-Json).$key } catch { return $null }
}
function Write-Text([string]$path, [string]$text) {
    [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding $false))
}
function Our-Task {
    $task = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    if ($task -and $task.Description -eq $Mark) { return $task }
    return $null
}
function Quote-Arg([string]$a) {
    # One argument as Windows programs read their command line (the C runtime's rules).
    if ($a -ne "" -and $a -notmatch '[\s"]') { return $a }
    $out = '"'
    $slashes = 0
    foreach ($c in $a.ToCharArray()) {
        if ($c -eq '\') { $slashes++ }
        elseif ($c -eq '"') { $out += ('\' * (2 * $slashes + 1)) + '"'; $slashes = 0 }
        else { $out += ('\' * $slashes) + $c; $slashes = 0 }
    }
    return $out + ('\' * (2 * $slashes)) + '"'
}
function New-Run([string]$exe, [string[]]$list, [hashtable]$envs = @{}) {
    # A child with no window, its output and errors read by us; PYTHONHOME and VIRTUAL_ENV left out.
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $exe
    $info.Arguments = (($list | ForEach-Object { Quote-Arg $_ }) -join " ")
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.WorkingDirectory = $Root
    foreach ($k in @("PYTHONHOME", "VIRTUAL_ENV", "PYTHONPATH")) { $info.EnvironmentVariables.Remove($k) }
    foreach ($k in $envs.Keys) { $info.EnvironmentVariables[$k] = $envs[$k] }
    return [Diagnostics.Process]::Start($info)
}
function Run([string]$exe, [string[]]$list, [hashtable]$envs = @{}) {
    # Run to its end; what it said goes to the install log. Its exit code.
    $p = New-Run $exe $list $envs
    $err = $p.StandardError.ReadToEndAsync()
    $out = $p.StandardOutput.ReadToEnd()
    $p.WaitForExit()
    Add-Content -LiteralPath $Log -Value ($out + $err.Result) -Encoding UTF8
    return $p.ExitCode
}
$UvEnv = @{ UV_PYTHON_INSTALL_DIR = (Join-Path $Root "python"); UV_CACHE_DIR = (Join-Path $Root "cache");
            UV_PYTHON_PREFERENCE = "only-managed"; UV_NO_CONFIG = "1"; UV_LINK_MODE = "copy"; UV_NO_PROGRESS = "1" }

function Our-Processes {
    # This install's processes: the supervisor and the workers it runs (its boot script is in their command line).
    @(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($Boot) })
}
function Inside-Our-Worker {
    # Whether this script runs under this install's worker (through its shell.exec).
    $all = @{}
    foreach ($p in Get-CimInstance Win32_Process) { $all[[int]$p.ProcessId] = $p }
    $at = $all[[int]$PID]
    $seen = @{}
    while ($at -and -not $seen.ContainsKey([int]$at.ProcessId)) {
        $seen[[int]$at.ProcessId] = $true
        if ($at.CommandLine -and $at.CommandLine.Contains($Boot)) { return $true }
        $at = $all[[int]$at.ParentProcessId]
    }
    return $false
}
function Stop-Worker {
    if (Our-Task) { Stop-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue }
    # The supervisor first: its job object ends the worker and all it started with it.
    $ours = Our-Processes | Sort-Object { if ($_.CommandLine -match ' supervise ') { 0 } else { 1 } }
    foreach ($p in $ours) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
    while (Our-Processes) { Start-Sleep -Milliseconds 200 }
}
function Principal-And-Trigger {
    # SYSTEM at boot; an administrator's own account at boot, signed in or not (S4U, elevated, as 0.5's
    # worker runs); a plain user's account when they sign in, the only kind of task they may make.
    if ($IsSystem) {
        return @((New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest),
                 (New-ScheduledTaskTrigger -AtStartup), "boot")
    }
    if ($IsAdmin) {
        return @((New-ScheduledTaskPrincipal -UserId $Me.Name -LogonType S4U -RunLevel Highest),
                 (New-ScheduledTaskTrigger -AtStartup), "boot")
    }
    return @((New-ScheduledTaskPrincipal -UserId $Me.Name -LogonType Interactive -RunLevel Limited),
             (New-ScheduledTaskTrigger -AtLogOn -User $Me.Name), "logon")
}

# -- run through this install's own worker: hand over to a task of its own ------------------------------------
if (-not $Detached -and (Test-Path -LiteralPath $Boot) -and (Inside-Our-Worker)) {
    $script = Join-Path $env:TEMP "$Name-update.ps1"
    $updateLog = Join-Path $env:TEMP "$Name-update.log"
    Write-Text $script $MyInvocation.MyCommand.ScriptBlock.ToString()
    $list = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $script)
    if ($Hub) { $list += $Hub }
    if ($Code) { $list += @("-Code", $Code) }
    $list += @("-Ref", $Ref, "-Dir", $Root, "-Name", $Name, "-Detached")
    if ($Uninstall) { $list += "-Uninstall" }
    # cmd /s /c "...": cmd takes off the outer quotes and runs the rest as written.
    $line = "/d /s /c `"`"$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe`" " +
        (($list | ForEach-Object { Quote-Arg $_ }) -join " ") + " > `"$updateLog`" 2>&1`""
    $action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\cmd.exe" -Argument $line
    $pt = Principal-And-Trigger
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName "$Name-update" -Description $Mark -Action $action -Principal $pt[0] -Settings $settings -Force | Out-Null
    Start-ScheduledTask -TaskName "$Name-update"
    Step "Detached: this runs through the worker it $(if ($Uninstall) { 'removes' } else { 'updates' }), so it goes on as the scheduled task $Name-update."
    Say "Its output: $updateLog (it ends with a $(if ($Uninstall) { 'Rook worker removed:' } else { 'Done:' }) line, or Rook worker install stopped:)."
    exit 0
}
if ($Detached) {
    # The handed-over run: its task goes once it has started.
    Unregister-ScheduledTask -TaskName "$Name-update" -Confirm:$false -ErrorAction SilentlyContinue
}

# -- uninstall ----------------------------------------------------------------------------------------------------
if ($Uninstall) {
    if ((Test-Path -LiteralPath $Root) -and -not (Test-Path -LiteralPath $Facts)) {
        Die "$Root was not made by this installer (it has no install.json); nothing was removed."
    }
    Stop-Worker
    if (Our-Task) {
        Unregister-ScheduledTask -TaskName $Name -Confirm:$false
        Say "Removed the scheduled task $Name."
    }
    $moniker = $null
    try { $moniker = (Get-Content -LiteralPath (Join-Path $State "identity.json") -Raw | ConvertFrom-Json).moniker } catch { }
    $was = Fact "hub"
    if (Test-Path -LiteralPath $Root) { Remove-Item -LiteralPath $Root -Recurse -Force }
    Step "Rook worker removed: its task and $Root are gone."
    if ($moniker) { Say "The hub ($was) keeps its record of $moniker, offline; worker.revoke there ends it for good." }
    exit 0
}

# -- what this machine has -------------------------------------------------------------------------------------------
Step "Rook worker for $MachineName"
if (-not [Environment]::Is64BitOperatingSystem -or $env:PROCESSOR_ARCHITECTURE -eq "ARM64" -or $env:PROCESSOR_ARCHITEW6432 -eq "ARM64") {
    Die "this installer covers Windows on x64; this machine is $env:PROCESSOR_ARCHITECTURE."
}
$build = [Environment]::OSVersion.Version.Build
if (-not (Get-Command tar.exe -ErrorAction SilentlyContinue)) { Die "it needs tar.exe (Windows 10 1803 or later has it)." }

$again = $false
if (Test-Path -LiteralPath $Facts) {
    $again = $true
    $was = Fact "hub"
    if (-not $Hub) { $Hub = $was }
    if ((Test-Path -LiteralPath (Join-Path $State "identity.json")) -and $Hub -ne $was) {
        Die "this worker belongs to the hub at $was; to join $Hub, uninstall it first (-Uninstall) or install a second one with -Dir and -Name."
    }
} elseif ((Test-Path -LiteralPath $Root) -and @(Get-ChildItem -LiteralPath $Root -Force).Count) {
    Die "$Root is there already and this installer did not make it; pick another -Dir."
}
if (-not $Hub) { Die "give the hub's address, such as: install-worker.ps1 http://192.168.1.185:8740 -Code CODE" }
try {
    $existing = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
} catch {
    # Windows lets no one but an administrator reach the Task Scheduler from a network sign-in (ssh, WinRM).
    Die "this account can't use the Task Scheduler from here ($($_.Exception.Message.Trim())): run it in this user's own session (or through a worker running as them), or as an administrator."
}
if ($existing -and $existing.Description -ne $Mark) {
    Die "a scheduled task called $Name is there already and this installer did not make it; pick another -Name."
}

New-Item -ItemType Directory -Force -Path $Root | Out-Null
# Its keys are in there: the folder is this account's, SYSTEM's and the administrators', no one else's.
& icacls.exe $Root /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*$($Me.User.Value):(OI)(CI)F" /Q | Out-Null
Write-Text $Log ""
if ($again) {
    $same = ""
    if (Test-Path -LiteralPath (Join-Path $State "identity.json")) { $same = ", same identity" }
    Say "Installed here before: updating $Root$same"
} else {
    Say "Installing in $Root"
    # Marks the folder as this installer's at once, so a run that stops part way can be run again or
    # uninstalled; the full facts replace it once the packages are in.
    Write-Text $Facts (@{ by = "deploy/install/install-worker.ps1"; hub = $Hub; folder = $Root; state = $State } | ConvertTo-Json)
}

# -- the worker's source -------------------------------------------------------------------------------------------
# A script in a Rook source tree installs that tree (a checkout: its commit); only a script with no source
# beside it (irm | scriptblock) downloads Bake-Ware/rook at REF.
$parts = @("core", "protocol", "requirements.txt", "deploy/install/windows")
$new = "$Src.new"
if (Test-Path -LiteralPath $new) { Remove-Item -LiteralPath $new -Recurse -Force }
New-Item -ItemType Directory -Force -Path $new | Out-Null
$top = $null
if ($PSScriptRoot -and (Test-Path -LiteralPath (Join-Path $PSScriptRoot "..\..\core\python\rook_worker.py"))) {
    $top = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
}
$git = Get-Command git.exe -ErrorAction SilentlyContinue
$gitTop = $null
if ($top -and $git) { try { $gitTop = (& git.exe -C $top rev-parse --show-toplevel 2>$null) } catch { } }
if ($top -and $gitTop -and ([IO.Path]::GetFullPath($gitTop) -eq [IO.Path]::GetFullPath($top))) {
    $version = (& git.exe -C $top rev-parse HEAD).Trim()
    Say "Code: this checkout, commit $($version.Substring(0, 8))"
    $tarFile = Join-Path $Root "src.tar"
    & git.exe -C $top archive -o $tarFile $version @parts
    if ($LASTEXITCODE) { Die "git archive of $top failed" }
    & tar.exe -xf $tarFile -C $new
    if ($LASTEXITCODE) { Die "the archive of $top did not unpack" }
    Remove-Item -LiteralPath $tarFile -Force
} elseif ($top) {
    $version = "folder $top"
    Say "Code: this folder, $top"
    foreach ($part in $parts) {
        $from = Join-Path $top $part
        $to = Join-Path $new $part
        New-Item -ItemType Directory -Force -Path (Split-Path $to) | Out-Null
        Copy-Item -LiteralPath $from -Destination $to -Recurse -Force
    }
    Get-ChildItem -LiteralPath $new -Recurse -Force -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
} else {
    Say "Code: Bake-Ware/rook $Ref"
    $tarFile = Join-Path $Root "src.tar.gz"
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "https://codeload.github.com/Bake-Ware/rook/tar.gz/$Ref" -OutFile $tarFile
    } catch {
        Add-Content -LiteralPath $Log -Value "$_"
        Die "couldn't download Rook $Ref from codeload.github.com (is there network to GitHub, and is $Ref a branch, tag or commit of Bake-Ware/rook?)" $Log
    }
    # The commit is in the archive's first header (a pax comment).
    $version = $Ref
    try {
        $file = [IO.File]::OpenRead($tarFile)
        $gz = New-Object IO.Compression.GZipStream($file, [IO.Compression.CompressionMode]::Decompress)
        $head = New-Object byte[] 4096
        $read = $gz.Read($head, 0, 4096)
        $gz.Close(); $file.Close()
        $text = [Text.Encoding]::ASCII.GetString($head, 0, $read)
        if ($text -match 'comment=([0-9a-f]{40})') { $version = $Matches[1] }
    } catch { }
    Say "  commit $($version.Substring(0, [Math]::Min(8, $version.Length)))"
    $want = $parts | ForEach-Object { "*/$_" }
    & tar.exe -xzf $tarFile -C $new --strip-components=1 @want
    if ($LASTEXITCODE) { Die "the download of Rook $Ref isn't a Rook source tree" $Log }
    Remove-Item -LiteralPath $tarFile -Force
}
if (-not (Test-Path -LiteralPath (Join-Path $new "core\python\rook_worker.py"))) { Die "that Rook source has no worker (core/python/rook_worker.py)" }
if (-not (Test-Path -LiteralPath (Join-Path $new "deploy\install\windows\rook_windows.py"))) {
    Die "that Rook source has no Windows worker (deploy/install/windows/rook_windows.py): give a -Ref that has it"
}
Write-Text (Join-Path $new ".rook-version") "$version`n"

# -- uv, Python 3.12 and the worker's packages, all inside the folder ------------------------------------------------
function Uv-Is([string]$path) {
    if (-not $path -or -not (Test-Path -LiteralPath $path)) { return $false }
    try { return ((& $path --version 2>$null) -split " ")[1] -eq $UvVersion } catch { return $false }
}
New-Item -ItemType Directory -Force -Path (Join-Path $Root "bin") | Out-Null
$machineUv = Get-Command uv.exe -ErrorAction SilentlyContinue
if (Uv-Is $Uv) {
} elseif ($machineUv -and (Uv-Is $machineUv.Source)) {
    Say "uv ${UvVersion}: a copy of this machine's"
    Copy-Item -LiteralPath $machineUv.Source -Destination $Uv -Force
} else {
    Say "uv $UvVersion (the tool that brings Python and the packages) ..."
    $zip = Join-Path $Root "uv.zip"
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip" -OutFile $zip
    } catch {
        Add-Content -LiteralPath $Log -Value "$_"
        Die "couldn't download uv from github.com (is there network to GitHub?)" $Log
    }
    $unpacked = Join-Path $Root "uv.new"
    if (Test-Path -LiteralPath $unpacked) { Remove-Item -LiteralPath $unpacked -Recurse -Force }
    # .NET's own unzip, not Expand-Archive: that one draws a progress bar whatever this script says, which
    # fails where there is no console to draw it on (a worker's shell.exec, ssh).
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, $unpacked)
    $found = Get-ChildItem -LiteralPath $unpacked -Recurse -Filter "uv.exe" | Select-Object -First 1
    if (-not $found) { Die "uv's download didn't unpack" }
    Copy-Item -LiteralPath $found.FullName -Destination $Uv -Force
    Remove-Item -LiteralPath $zip, $unpacked -Recurse -Force
}
$is312 = $false
if (Test-Path -LiteralPath $Py) {
    try { $null = & $Py -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" 2>$null; $is312 = ($LASTEXITCODE -eq 0) } catch { }
}
if (-not $is312) {
    Say "Python 3.12 ..."
    if (Test-Path -LiteralPath $Venv) { Remove-Item -LiteralPath $Venv -Recurse -Force }
    if (Run $Uv @("venv", "-q", "--python", "3.12", $Venv) $UvEnv) { Die "uv couldn't bring Python 3.12 (network to github.com?)" $Log }
}
Say "The worker's packages: PyNaCl, websockets, telesthete ..."
if (Run $Py @("-X", "utf8", (Join-Path $new "deploy\install\windows\rook_windows.py"), "prepare", $new, $Venv, "--root", $Root) $UvEnv) {
    Die "the worker's packages didn't install (network to pypi.org and github.com?)" $Log
}
$cache = Join-Path $Root "cache"
if (Test-Path -LiteralPath $cache) { Remove-Item -LiteralPath $cache -Recurse -Force -ErrorAction SilentlyContinue }

# -- swap in the new code, write the task ----------------------------------------------------------------------------
Stop-Worker
if (Test-Path -LiteralPath $Src) { Remove-Item -LiteralPath $Src -Recurse -Force }
Move-Item -LiteralPath $new -Destination $Src
if (Test-Path -LiteralPath $BootDir) { Remove-Item -LiteralPath $BootDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $BootDir | Out-Null
Copy-Item -LiteralPath (Join-Path $Src "deploy\install\windows\rook_windows.py") -Destination $Boot
# An update by hand: the task runs this code, not a version the worker moved to (rook_switch.py).
$current = Join-Path $State "versions\current"
if (Test-Path -LiteralPath $current) { Remove-Item -LiteralPath $current -Force }

$pt = Principal-And-Trigger
$mode = $pt[2]
$action = New-ScheduledTaskAction -Execute $Pyw -Argument ("-X utf8 " + (Quote-Arg $Boot) + " supervise " + (Quote-Arg $Root)) -WorkingDirectory $Root
# No time limit, on battery too, normal priority (a task's default is below normal), one at a time.
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -Priority 5
# Started again if it ends (systemd's Restart=always on Linux): a second trigger, from now on, every minute for
# ever, and a start while it runs is ignored (IgnoreNew). A minute is the least Task Scheduler repeats at; a boot
# trigger's own repetition would wait for the next boot.
$everyMinute = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1)
$everyMinute.Repetition.Duration = ""
Register-ScheduledTask -TaskName $Name -Description $Mark -Action $action -Trigger @($pt[1], $everyMinute) -Principal $pt[0] -Settings $settings -Force | Out-Null

Write-Text $Facts ([ordered]@{ by = "deploy/install/install-worker.ps1"; when = (Get-Date -Format "yyyy-MM-dd HH:mm K");
    version = $version; hub = $Hub; folder = $Root; state = $State; machine = $MachineName; user = $Me.Name;
    mode = $mode; task = $Name } | ConvertTo-Json)

# -- join (or link again) in the foreground once: proves this machine reaches the hub ----------------------------------
$identity = Join-Path $State "identity.json"
if ((Test-Path -LiteralPath $identity) -or $Code) {
    if (Test-Path -LiteralPath $identity) { Say "Linking to $Hub (approved before) ..." } else { Say "Joining $Hub with the join code ..." }
    $list = @("-X", "utf8", $Boot, "run", $Hub, "--state", $State, "--root", $Root)
    if ($Code) { $list += @("--code", $Code) }
    $join = New-Run $Py $list @{ PYTHONPATH = ((Join-Path $Src "protocol\python") + ";" + (Join-Path $Src "core\python")) }
    $errors = $join.StandardError.ReadToEndAsync()
    $linked = $false
    $last = ""
    while ($null -ne ($line = $join.StandardOutput.ReadLine())) {
        Say "  $line"
        Add-Content -LiteralPath $Log -Value $line -Encoding UTF8
        $last = $line
        if ($line.StartsWith("Linked to ")) { $linked = $true; break }
    }
    if (-not $linked) {
        $join.WaitForExit()
        $said = $errors.Result.Trim()
        Add-Content -LiteralPath $Log -Value $said -Encoding UTF8
        if ($said) { $last = ($said -split "`n")[-1] }
        Die "this machine didn't link to the hub: $last" $Log
    }
    $join.Kill()
    $join.WaitForExit()
    $Code = ""
}

# -- start it for good -------------------------------------------------------------------------------------------------
if ($mode -eq "logon") { Say "Starting it: as a sign-in task it runs only while $($Me.Name) is signed in." }
Start-ScheduledTask -TaskName $Name
while (-not @(Our-Processes | Where-Object { $_.CommandLine -match ' supervise ' }).Count) { Start-Sleep -Milliseconds 200 }
$supervisor = @(Our-Processes | Where-Object { $_.CommandLine -match ' supervise ' })[0].ProcessId
switch ($mode) {
    "boot" { Say "Started: the scheduled task $Name (pid $supervisor), on at boot with no one signed in. Its log: $Root\worker.log" }
    "logon" {
        Say "Started: the scheduled task $Name (pid $supervisor). Its log: $Root\worker.log"
        Say "Not elevated, so it starts when $($Me.Name) signs in, not at boot. Run this again as an administrator to start it at boot."
    }
}
if ($build -lt 17763) { Say "This Windows (build $build) has no pseudo console: shell.open works with pty false only (1809 or later has one)." }

if (Test-Path -LiteralPath $identity) {
    $moniker = (Get-Content -LiteralPath $identity -Raw | ConvertFrom-Json).moniker
    Step "Done: $MachineName is a worker of $Hub as $moniker (Rook $($version.Substring(0, [Math]::Min(12, $version.Length))))."
} else {
    Step "Done: $MachineName is knocking at $Hub and waits there until it is approved: the hub's workers tool"
    Say "lists it as pending under the name $MachineName; approve it with worker.approve and the key shown there."
}
exit 0
