<#
.SYNOPSIS
    PeripheralDoctor - checks the health of peripheral devices and restarts
    the ones that are failing, without rebooting Windows.

.DESCRIPTION
    Health is judged on three levels, not only on what Device Manager says:
      1. Device Manager status / problem code (Error, Degraded, code != 0).
      2. Functional checks:
           - Fingerprint: asks Windows Biometric Framework whether it can see
             the sensor, then asks you to touch it and waits for a real touch.
           - Services behind devices (biometric, Bluetooth, audio, camera...)
             that should be running but are stopped.
      3. Recent driver errors in the System event log for that device.
    Anything that fails is restarted (service stopped -> device restarted ->
    service started), then checked again - including a second touch test.

    Core system devices (disks, CPU, storage controllers, TPM, firmware...)
    are never touched.

.PARAMETER ForceClass
    Restart these device classes even if every check passes.
    Example: -ForceClass Biometric,Camera

.PARAMETER ReportOnly
    Only run the checks and show the report, change nothing.

.PARAMETER NoTouchTest
    Skip the "touch the sensor" test (for unattended runs).

.PARAMETER TouchTimeout
    Seconds to wait for a finger on the sensor. Default 15.

.PARAMETER DeepReset
    If the fingerprint still fails after its own restart, also restart the
    USB hub it hangs off. Other USB devices on that hub blink for a second.

.PARAMETER IncludeNetwork
    Also handle network adapters (drops the connection for a few seconds).

.PARAMETER IncludeDisplay
    Also handle display adapters (screen flickers).

.EXAMPLE
    .\PeripheralDoctor.ps1                 # check everything, fix what fails
    .\PeripheralDoctor.ps1 -ReportOnly     # just look
    .\PeripheralDoctor.ps1 -DeepReset      # fingerprint stubborn
#>
[CmdletBinding()]
param(
    [string[]]$ForceClass = @(),
    [switch]$ReportOnly,
    [switch]$NoTouchTest,
    [int]$TouchTimeout = 15,
    [switch]$DeepReset,
    [switch]$IncludeNetwork,
    [switch]$IncludeDisplay
)

# ---------------------------------------------------------------- elevation
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "Administrator rights are needed - relaunching elevated..." -ForegroundColor Yellow
    $argList = @('-NoProfile', '-NoExit', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
    foreach ($key in $PSBoundParameters.Keys) {
        $val = $PSBoundParameters[$key]
        if ($val -is [System.Management.Automation.SwitchParameter]) {
            if ($val.IsPresent) { $argList += "-$key" }
        } else {
            $argList += "-$key"
            $argList += ($val -join ',')
        }
    }
    Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $argList
    exit
}

$ForceClass = @($ForceClass | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })

# ---------------------------------------------------------------- settings
$PeripheralClasses = @(
    'Biometric', 'Camera', 'Image', 'Bluetooth', 'USB', 'HIDClass',
    'Keyboard', 'Mouse', 'MEDIA', 'AudioEndpoint', 'Sensor',
    'SmartCardReader', 'Ports', 'WPD', 'Printer', 'SDHost', 'MTD'
)
if ($IncludeNetwork) { $PeripheralClasses += 'Net' }
if ($IncludeDisplay) { $PeripheralClasses += 'Display', 'Monitor' }

$ProtectedClasses = @('System', 'Computer', 'Processor', 'DiskDrive', 'Volume',
                      'VolumeSnapshot', 'SCSIAdapter', 'HDC', 'SecurityDevices',
                      'Firmware', 'SoftwareComponent', 'Extension')
$blocked = $ForceClass | Where-Object { $ProtectedClasses -contains $_ }
if ($blocked) { Write-Warning "Ignoring protected class(es): $($blocked -join ', ')" }
$ForceClass = @($ForceClass | Where-Object { $ProtectedClasses -notcontains $_ })

# Services behind each class, in START order (stopped in reverse).
$ClassServices = @{
    'Biometric'       = @('WbioSrvc')
    'Camera'          = @('FrameServer')
    'Image'           = @('FrameServer', 'stisvc')
    'Bluetooth'       = @('bthserv', 'BthAvctpSvc')
    'MEDIA'           = @('AudioEndpointBuilder', 'Audiosrv')
    'AudioEndpoint'   = @('AudioEndpointBuilder', 'Audiosrv')
    'HIDClass'        = @('hidserv')
    'SmartCardReader' = @('SCardSvr')
    'Sensor'          = @('SensorService', 'SensrSvc')
    'Printer'         = @('Spooler')
}

$NoRestartCodes = @{
    22 = 'Disabled by user (left as is)'
    28 = 'No driver installed - install the driver'
    45 = 'Not connected'
}

# ---------------------------------------------------------------- fingerprint probe (Windows Biometric Framework)
$FpProbeSource = @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Threading;

public static class FpProbe {
    const uint FACTOR_FINGERPRINT = 0x00000008;
    const uint POOL_SYSTEM = 1;
    const uint FLAG_DEFAULT = 0;
    const int  SCHEMA_SIZE = 2588;   // sizeof(WINBIO_UNIT_SCHEMA)
    public const int E_TIMEOUT = unchecked((int)0x800705B4);

    [DllImport("winbio.dll")] static extern int WinBioEnumBiometricUnits(uint Factor, out IntPtr UnitSchemaArray, out UIntPtr UnitCount);
    [DllImport("winbio.dll")] static extern int WinBioFree(IntPtr Address);
    [DllImport("winbio.dll")] static extern int WinBioOpenSession(uint Factor, uint PoolType, uint Flags, IntPtr UnitArray, UIntPtr UnitCount, IntPtr DatabaseId, out uint SessionHandle);
    [DllImport("winbio.dll")] static extern int WinBioCloseSession(uint SessionHandle);
    [DllImport("winbio.dll")] static extern int WinBioLocateSensor(uint SessionHandle, out uint UnitId);
    [DllImport("winbio.dll")] static extern int WinBioCancel(uint SessionHandle);

    public class Unit { public uint UnitId; public string InstanceId; public string Description; }

    // Which fingerprint sensors can Windows Hello actually talk to?
    public static int EnumUnits(out List<Unit> units) {
        units = new List<Unit>();
        IntPtr arr; UIntPtr count;
        int hr = WinBioEnumBiometricUnits(FACTOR_FINGERPRINT, out arr, out count);
        if (hr != 0) return hr;
        for (ulong i = 0; i < count.ToUInt64(); i++) {
            long p = arr.ToInt64() + (long)i * SCHEMA_SIZE;
            Unit u = new Unit();
            u.UnitId      = (uint)Marshal.ReadInt32(new IntPtr(p));
            u.InstanceId  = Marshal.PtrToStringUni(new IntPtr(p + 20));
            u.Description = Marshal.PtrToStringUni(new IntPtr(p + 532));
            units.Add(u);
        }
        if (arr != IntPtr.Zero) WinBioFree(arr);
        return 0;
    }

    // Waits for a real finger on the sensor. 0 = sensor answered.
    public static int WaitForTouch(int timeoutMs) {
        uint session;
        int hr = WinBioOpenSession(FACTOR_FINGERPRINT, POOL_SYSTEM, FLAG_DEFAULT,
                                   IntPtr.Zero, UIntPtr.Zero, new IntPtr(1), out session);
        if (hr != 0) return hr;
        int result = E_TIMEOUT;
        Thread t = new Thread(() => { uint unit; result = WinBioLocateSensor(session, out unit); });
        t.IsBackground = true;
        t.Start();
        if (!t.Join(timeoutMs)) {
            WinBioCancel(session);
            if (!t.Join(5000)) return E_TIMEOUT;   // driver hung: leave the session
            WinBioCloseSession(session);
            return E_TIMEOUT;
        }
        WinBioCloseSession(session);
        return result;
    }
}
'@
$FpProbeReady = $false
try {
    if (-not ('FpProbe' -as [type])) { Add-Type -TypeDefinition $FpProbeSource -ErrorAction Stop }
    $FpProbeReady = $true
} catch {
    Write-Warning "Fingerprint probe unavailable: $($_.Exception.Message)"
}

function Format-HResult([int]$hr) { '0x{0:X8}' -f $hr }

function Test-FingerprintUnits($bioDevices) {
    # Returns a hashtable InstanceId -> problem text (empty = all seen by Windows Hello)
    $problems = @{}
    if (-not $FpProbeReady) { return $problems }
    $units = $null
    $hr = [FpProbe]::EnumUnits([ref]$units)
    if ($hr -ne 0) {
        foreach ($d in $bioDevices) { $problems[$d.InstanceId] = "Biometric framework error $(Format-HResult $hr)" }
        return $problems
    }
    if ($units.Count -eq 0) {
        foreach ($d in $bioDevices) { $problems[$d.InstanceId] = 'Windows Hello sees no fingerprint sensor' }
    }
    return $problems
}

function Test-FingerprintTouch([string]$message) {
    if (-not $FpProbeReady) { return [pscustomobject]@{ Ok = $null; Detail = 'probe unavailable' } }
    Write-Host ""
    Write-Host ">>> $message  (waiting $TouchTimeout s)" -ForegroundColor Magenta
    try { [console]::Beep(1000, 200) } catch {}
    $hr = [FpProbe]::WaitForTouch($TouchTimeout * 1000)
    if ($hr -eq 0) {
        Write-Host "    touch detected - sensor is responding" -ForegroundColor Green
        return [pscustomobject]@{ Ok = $true; Detail = 'Touch OK' }
    }
    if ($hr -eq [FpProbe]::E_TIMEOUT) {
        Write-Host "    no touch detected" -ForegroundColor Red
        return [pscustomobject]@{ Ok = $false; Detail = 'No response to touch' }
    }
    Write-Host "    sensor error $(Format-HResult $hr)" -ForegroundColor Red
    return [pscustomobject]@{ Ok = $false; Detail = "Sensor error $(Format-HResult $hr)" }
}

# ---------------------------------------------------------------- other helpers
function Get-Peripherals {
    $classes = @($PeripheralClasses + $ForceClass) | Select-Object -Unique
    Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
        Where-Object { $classes -contains $_.Class }
}

function Get-RecentDriverErrors([int]$hours = 2) {
    # Kernel-PnP 219 = driver failed to load, 411 = device had a problem starting
    try {
        Get-WinEvent -FilterHashtable @{
            LogName = 'System'; ProviderName = 'Microsoft-Windows-Kernel-PnP'
            Id = 219, 411; StartTime = (Get-Date).AddHours(-$hours)
        } -ErrorAction Stop
    } catch { @() }
}

function Restart-Peripheral([string]$id) {
    $null = & pnputil.exe /restart-device "$id" 2>&1
    $code = $LASTEXITCODE
    if ($code -eq 0) { return 'Restarted (pnputil)' }
    try {
        Disable-PnpDevice -InstanceId $id -Confirm:$false -ErrorAction Stop
        Start-Sleep -Seconds 2
        Enable-PnpDevice  -InstanceId $id -Confirm:$false -ErrorAction Stop
        return 'Restarted (disable/enable)'
    } catch {
        if ($code -eq 3010) { return 'Driver says a reboot is required' }
        return "Failed: $($_.Exception.Message)"
    }
}

function Get-ServicesFor([string[]]$classes) {
    @($classes | ForEach-Object { $ClassServices[$_] } | Where-Object { $_ } | Select-Object -Unique |
        Where-Object { $s = Get-Service -Name $_ -ErrorAction SilentlyContinue; $s -and $s.StartType -ne 'Disabled' })
}

function Stop-Services([string[]]$names) {
    [array]::Reverse($names)
    foreach ($n in $names) {
        try { Stop-Service -Name $n -Force -ErrorAction Stop; Write-Host "  service $n stopped" -ForegroundColor DarkGray }
        catch { Write-Host "  service ${n}: $($_.Exception.Message)" -ForegroundColor DarkYellow }
    }
}

function Start-Services([string[]]$names) {
    foreach ($n in $names) {
        try { Start-Service -Name $n -ErrorAction Stop; Write-Host "  service $n started" -ForegroundColor DarkGray }
        catch { Write-Host "  service ${n}: $($_.Exception.Message)" -ForegroundColor DarkYellow }
    }
}

# ---------------------------------------------------------------- 1) checks
$logDir = Join-Path $env:LOCALAPPDATA 'PeripheralDoctor'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$logFile = Join-Path $logDir ("log-{0:yyyyMMdd-HHmmss}.txt" -f (Get-Date))
Start-Transcript -Path $logFile | Out-Null

Write-Host "`n=== Peripheral health check ===" -ForegroundColor Cyan

$rows = @(Get-Peripherals | ForEach-Object {
    $reasons = New-Object System.Collections.Generic.List[string]
    if ($_.Status -in @('Error', 'Degraded') -or [int]$_.ConfigManagerErrorCode -ne 0) {
        $reasons.Add("Device Manager: $($_.Status), code $($_.ConfigManagerErrorCode)")
    }
    [pscustomobject]@{
        Class = $_.Class; Device = $_.FriendlyName; InstanceId = $_.InstanceId
        Status = $_.Status; Code = [int]$_.ConfigManagerErrorCode
        Functional = '-'; Reasons = $reasons
    }
})

# Services that should be running
$stoppedServices = @($ClassServices.Values | ForEach-Object { $_ } | Select-Object -Unique | ForEach-Object {
    Get-Service -Name $_ -ErrorAction SilentlyContinue
} | Where-Object { $_ -and $_.StartType -eq 'Automatic' -and $_.Status -ne 'Running' })
foreach ($svc in $stoppedServices) {
    $classes = $ClassServices.Keys | Where-Object { $ClassServices[$_] -contains $svc.Name }
    $rows | Where-Object { $classes -contains $_.Class } | ForEach-Object { $_.Reasons.Add("Service $($svc.Name) is $($svc.Status)") }
}

# Recent driver errors in the event log
$driverEvents = Get-RecentDriverErrors
foreach ($r in $rows) {
    $hit = $driverEvents | Where-Object { $_.Message -like "*$($r.InstanceId)*" } | Select-Object -First 1
    if ($hit) { $r.Reasons.Add("Driver error in event log at $($hit.TimeCreated.ToString('HH:mm')) (event $($hit.Id))") }
}

# Fingerprint: can Windows Hello see it, and does it react to a finger?
$bioRows = @($rows | Where-Object { $_.Class -eq 'Biometric' })
$touchResult = $null
if ($bioRows) {
    $unitProblems = Test-FingerprintUnits $bioRows
    foreach ($r in $bioRows) { if ($unitProblems.ContainsKey($r.InstanceId)) { $r.Reasons.Add($unitProblems[$r.InstanceId]) } }

    if (-not $NoTouchTest) {
        $touchResult = Test-FingerprintTouch 'Put your finger on the fingerprint sensor now'
        foreach ($r in $bioRows) {
            $r.Functional = $touchResult.Detail
            if ($touchResult.Ok -eq $false) { $r.Reasons.Add($touchResult.Detail) }
        }
    }
}

foreach ($r in $rows) { if ($ForceClass -contains $r.Class) { $r.Reasons.Add('Forced by -ForceClass') } }

Write-Host ""
$rows | Sort-Object Class, Device |
    Format-Table Class, Device, Status, Code, Functional,
                 @{n='Problem';e={ if ($_.Reasons.Count) { $_.Reasons -join '; ' } else { '' } }} -AutoSize -Wrap | Out-Host

$targets = @($rows | Where-Object { $_.Reasons.Count -gt 0 })

if (-not $targets) {
    Write-Host "All peripherals are healthy." -ForegroundColor Green
    Stop-Transcript | Out-Null
    return
}

Write-Host "Needs attention: $($targets.Count) device(s)" -ForegroundColor Yellow
if ($ReportOnly) {
    Write-Host "(-ReportOnly: nothing was changed)"
    Stop-Transcript | Out-Null
    return
}

# ---------------------------------------------------------------- 2) fix
Write-Host "`n=== Restarting ===" -ForegroundColor Cyan
$svcNames = Get-ServicesFor @($targets.Class | Select-Object -Unique)
Stop-Services $svcNames

foreach ($t in $targets) {
    if ($NoRestartCodes.ContainsKey($t.Code) -and ($ForceClass -notcontains $t.Class)) {
        $t | Add-Member -NotePropertyName Action -NotePropertyValue "Skipped: $($NoRestartCodes[$t.Code])"
        continue
    }
    Write-Host "[$($t.Class)] $($t.Device) ..." -NoNewline
    $action = Restart-Peripheral $t.InstanceId
    Write-Host " $action"
    $t | Add-Member -NotePropertyName Action -NotePropertyValue $action
}

Start-Services $svcNames
& pnputil.exe /scan-devices | Out-Null
Start-Sleep -Seconds 5

# ---------------------------------------------------------------- 3) verify
Write-Host "`n=== Verifying ===" -ForegroundColor Cyan
$bioTargets = @($targets | Where-Object { $_.Class -eq 'Biometric' })
$bioOk = $null
if ($bioTargets -and -not $NoTouchTest) {
    $bioOk = (Test-FingerprintTouch 'Touch the fingerprint sensor again to confirm the fix').Ok

    if ($bioOk -eq $false -and $DeepReset) {
        Write-Host "`nFingerprint still not responding - restarting its USB hub (-DeepReset)..." -ForegroundColor Yellow
        Stop-Services @('WbioSrvc')
        foreach ($t in $bioTargets) {
            $parent = (Get-PnpDeviceProperty -InstanceId $t.InstanceId -KeyName 'DEVPKEY_Device_Parent' -ErrorAction SilentlyContinue).Data
            if ($parent) {
                Write-Host "  parent: $parent ... $(Restart-Peripheral $parent)"
                $t.Action += ' + USB hub reset'
            }
        }
        Start-Services @('WbioSrvc')
        & pnputil.exe /scan-devices | Out-Null
        Start-Sleep -Seconds 6
        $bioOk = (Test-FingerprintTouch 'Touch the fingerprint sensor one more time').Ok
    }
}

foreach ($t in $targets) {
    $now = Get-PnpDevice -InstanceId $t.InstanceId -ErrorAction SilentlyContinue
    $after = if ($now) { $now.Status } else { 'Gone' }
    if ($t.Class -eq 'Biometric' -and $bioOk -ne $null) { $after = "$after / " + $(if ($bioOk) { 'Touch OK' } else { 'No touch' }) }
    $t | Add-Member -NotePropertyName After -NotePropertyValue $after -Force
}

Write-Host ""
$targets | Format-Table Class, Device,
    @{n='Was';e={ $_.Reasons -join '; ' }}, After, Action -AutoSize -Wrap | Out-Host

$still = @($targets | Where-Object { $_.After -notmatch '^OK' -or $_.After -match 'No touch' })
if ($still) {
    Write-Host "Still not working: $($still.Count)." -ForegroundColor Yellow
    if (($still | Where-Object Class -eq 'Biometric') -and -not $DeepReset) {
        Write-Host "Try again with -DeepReset (also restarts the USB hub the sensor sits on)." -ForegroundColor Yellow
    } else {
        Write-Host "These likely need a driver update from the laptop maker, or a reboot." -ForegroundColor Yellow
    }
} else {
    Write-Host "Done - everything is working again." -ForegroundColor Green
}
Write-Host "Log: $logFile" -ForegroundColor DarkGray
Stop-Transcript | Out-Null