<#
Translay's CPU and integrated graphics lab, to run once on another computer.

Uses the Python, the code and the models that the Translay desktop app already installed; downloads whisper.cpp
with Vulkan (the AMD or Intel integrated graphics) and a 71 s sample from the lab's pre-release, measures each
variant (tools/lab/cpu.py) and leaves on the Desktop a translay-lab-<date>.json to send back.
It does not ask for administrator rights, installs nothing on the system and deletes what it downloaded when it
finishes (unless -Keep).

    powershell -ExecutionPolicy Bypass -File laptop.ps1            (everything: ~25 min, downloads up to ~2.6 GB)
    powershell -ExecutionPolicy Bypass -File laptop.ps1 -Quick     (without the large model: ~10 min, ~1 GB)
#>
param(
    [string]$Tag = "lab-cpu-1",
    [switch]$Quick,
    [switch]$Keep,
    [int]$Rounds = 2,
    # to try the script without the app installed or without the pre-release: your own paths and a folder with the files
    [string]$Python = "",
    [string]$Code = "",
    [string]$Assets = ""
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # PowerShell 5's Invoke-WebRequest progress bar makes it 10 times slower
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$stamp = Get-Date -Format "yyyy-MM-dd_HHmm"
$desk = [Environment]::GetFolderPath("Desktop")
$log = Join-Path $desk "translay-lab-$stamp.log"
$work = Join-Path $env:TEMP "translay-lab"
function Say($msg) { $line = "$(Get-Date -Format HH:mm:ss)  $msg"; Write-Host $line; Add-Content -Path $log -Value $line -Encoding UTF8 }
function Fail($msg) { Say "ERROR: $msg"; Say "Nothing was measured. Send this file: $log"; exit 1 }

Say "Translay CPU and integrated graphics lab ($Tag)"

# ------------------------------------------------------------------ check before starting
$appData = Join-Path $env:LOCALAPPDATA "dev.alenj0x1.translay"
$python = if ($Python) { $Python } else { Join-Path $appData "runtime\server\Scripts\python.exe" }
if (-not (Test-Path $python)) { Fail "Translay is not installed ($python is missing). Install the app and open it once." }

$install = if ($Code) { Split-Path $Code -Parent } else { $null }
if (-not $install) { foreach ($root in "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall", "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall",
                  "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall") {
    if (-not (Test-Path $root)) { continue }
    $k = Get-ChildItem $root | Get-ItemProperty | Where-Object { $_.DisplayName -eq "Translay" } | Select-Object -First 1
    if ($k -and $k.InstallLocation) { $install = $k.InstallLocation.Trim('"'); break }
} }
if (-not $install) {
    $install = @("$env:LOCALAPPDATA\Translay", "$env:LOCALAPPDATA\Programs\Translay", "$env:ProgramFiles\Translay") |
        Where-Object { Test-Path (Join-Path $_ "translay\vt\__init__.py") } | Select-Object -First 1
}
$appCode = if ($Code) { $Code } elseif ($install) { Join-Path $install "translay" } else { "" }
if (-not $appCode -or -not (Test-Path (Join-Path $appCode "vt\__init__.py"))) { Fail "could not find the Translay program folder." }
$tools = Join-Path $install "tools"
Say "Translay: $install"

if (Get-Process -Name translay -ErrorAction SilentlyContinue) {
    Fail "Translay is open: close it (also from the icon next to the clock) and run the lab again, so it does not compete for the CPU."
}

$os = Get-CimInstance Win32_OperatingSystem
$freeRamGb = [math]::Round($os.FreePhysicalMemory / 1MB, 1)
$disk = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($env:TEMP.Substring(0,2))'"
$freeDiskGb = [math]::Round($disk.FreeSpace / 1GB, 1)
if ($freeRamGb -lt 2.5) { Fail "$freeRamGb GB of RAM are free; close programs until there are at least 2.5 GB." }
if ($freeDiskGb -lt 4) { Fail "$freeDiskGb GB are free on $($env:TEMP.Substring(0,2)); 4 GB are needed." }

# ------------------------------------------------------------------ the computer
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$gpus = @(Get-CimInstance Win32_VideoController | ForEach-Object {
    @{ name = $_.Name; driver = $_.DriverVersion; driver_date = "$($_.DriverDate)"; vram_mb = [math]::Round($_.AdapterRAM / 1MB) } })
$battery = Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue | Select-Object -First 1
$plan = (powercfg /getactivescheme) -replace '.*\((.*)\).*', '$1'
$hw = [ordered]@{
    cpu = $cpu.Name.Trim(); cores = $cpu.NumberOfCores; threads = $cpu.NumberOfLogicalProcessors; max_mhz = $cpu.MaxClockSpeed
    ram_gb = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1); free_ram_gb = $freeRamGb
    gpus = $gpus; vulkan = (Test-Path "$env:WINDIR\System32\vulkan-1.dll")
    on_battery = [bool]($battery -and $battery.BatteryStatus -eq 1); power_plan = "$plan"
    windows = "$($os.Caption) $($os.Version)"
}
Say "Computer: $($hw.cpu) · $($hw.cores) cores / $($hw.threads) threads · $($hw.ram_gb) GB · $(($gpus | ForEach-Object { $_.name }) -join ', ')"
if ($hw.on_battery) { Say "Warning: running on battery; plug in the charger to measure at full power." }

# ------------------------------------------------------------------ download the lab's files
New-Item -ItemType Directory -Force -Path $work | Out-Null
function Get-File($url, $dest, [switch]$Optional) {
    if (Test-Path $dest) { return $true }
    $local = if ($Assets) { Join-Path $Assets (Split-Path $dest -Leaf) } else { "" }
    if ($local -and (Test-Path $local)) { Copy-Item $local $dest; return $true }
    Say "Downloading $(Split-Path $dest -Leaf)…"
    try { Invoke-WebRequest -Uri $url -OutFile "$dest.part" -UseBasicParsing -TimeoutSec 60 }
    catch {
        Remove-Item "$dest.part" -ErrorAction SilentlyContinue
        if ($Optional) { Say "Could not download $(Split-Path $dest -Leaf): skipped."; return $false }
        Fail "could not download $url ($($_.Exception.Message))"
    }
    Move-Item "$dest.part" $dest
    return $true
}
# the single-file version (tools/lab/pack_laptop.py) carries the lab and the sample inside
$sample = "podcast.mp4"
if (Get-Variable Embedded -ErrorAction SilentlyContinue) {
    foreach ($name in $Embedded.Keys) { [IO.File]::WriteAllBytes((Join-Path $work $name), [Convert]::FromBase64String($Embedded[$name])) }
    $sample = ($Embedded.Keys | Where-Object { $_ -like "podcast.*" -and $_ -notlike "*.json" } | Select-Object -First 1)
}
$base = "https://github.com/alenj0x1/translay/releases/download/$Tag"
foreach ($f in "cpu.py", $sample, "podcast.truth.json") { [void](Get-File "$base/$f" (Join-Path $work $f)) }
# whisper.cpp with Vulkan (the integrated graphics): if it is not published, only the CPU is measured
$wcpp = Join-Path $work "whisper-vulkan"
$hasWcpp = Get-File "$base/whisper-vulkan-x64.zip" (Join-Path $work "whisper-vulkan-x64.zip") -Optional
if ($hasWcpp) {
    if (-not (Test-Path (Join-Path $wcpp "whisper-cli.exe"))) { Expand-Archive (Join-Path $work "whisper-vulkan-x64.zip") -DestinationPath $wcpp -Force }
    $hf = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main"
    [void](Get-File "$hf/ggml-small.bin" (Join-Path $wcpp "ggml-small.bin"))
    [void](Get-File "https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin" (Join-Path $wcpp "ggml-silero-v5.1.2.bin"))
    if (-not $Quick) { [void](Get-File "$hf/ggml-large-v3-turbo-q5_0.bin" (Join-Path $wcpp "ggml-large-v3-turbo-q5_0.bin")) }
}

# ------------------------------------------------------------------ measure
$variants = @("stream-small-def", "stream-small-cores", "whole-small-def", "whole-small-cores", "batch-small-cores",
              "wcpp-small-cpu", "wcpp-small-vk", "mt-base-def", "mt-base-cores")
if (-not $Quick) { $variants += @("whole-turbo-cores", "batch-turbo-cores", "wcpp-turbo-vk") }
if (-not $hasWcpp) { $variants = @($variants | Where-Object { $_ -notlike "wcpp-*" }) }
$out = Join-Path $work "out"
$env:TRANSLAY_CODE = $appCode
$env:PATH = "$tools;$env:PATH"  # the app's ffmpeg
$env:CUDA_VISIBLE_DEVICES = ""
$env:PYTHONIOENCODING = "utf-8"
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"
$ErrorActionPreference = "Continue"  # in PowerShell 5, what Python writes to stderr must not stop the lab
Say "Measuring $($variants.Count) variants × $Rounds rounds. Do not use the computer meanwhile (the CPU has to be free)."
$started = Get-Date
# PowerShell 5 drops empty arguments: --whispercpp only if there is whisper.cpp
$labArgs = @("-u", (Join-Path $work "cpu.py"), "--media", (Join-Path $work $sample), "--out", $out, "--cores", $hw.cores,
             "--rounds", $Rounds, "--timeout", 900)
if ($hasWcpp) { $labArgs += @("--whispercpp", $wcpp) }
& $python @labArgs --variants $variants 2>&1 | ForEach-Object { Say "$_" }
$rc = $LASTEXITCODE

# ------------------------------------------------------------------ gather the result
$resFile = Join-Path $out "results.json"
$report = [ordered]@{ lab = $Tag; date = $stamp; hardware = $hw; quick = [bool]$Quick; exit_code = $rc
                      minutes = [math]::Round(((Get-Date) - $started).TotalMinutes, 1) }
if (Test-Path $resFile) { $report.results = Get-Content $resFile -Raw -Encoding UTF8 | ConvertFrom-Json }
$json = Join-Path $desk "translay-lab-$stamp.json"
$report | ConvertTo-Json -Depth 8 | Set-Content -Path $json -Encoding UTF8
if (-not $Keep) { Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue }
Say "Done in $($report.minutes) min. Send these two files from the Desktop: $(Split-Path $json -Leaf) and $(Split-Path $log -Leaf)"
