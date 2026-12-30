param(
    [Parameter(Mandatory)][string]$OutputLog,
    [string]$PortName = 'COM9',
    [switch]$FingerOffConfirmed
)

$ErrorActionPreference = 'Stop'
if (!$FingerOffConfirmed) { throw 'Confirm the finger is off the sensor before starting the board test.' }
. "$PSScriptRoot/ppg_capture_state.ps1"
$port = [IO.Ports.SerialPort]::new($PortName, 460800, 'None', 8, 'One')
$port.ReadTimeout = 200
$port.WriteTimeout = 1000
$port.ReadBufferSize = 16384
$writer = $null
$codes = '24', '30', '40'
$rawPattern = '^RAW,\d+,\d+,1,1,(\d+),(\d+),(\d+),'
$state = @{ RailRun = 0; LastSample = $null }

function Write-BoardTestCue([string]$Cue, [string]$Detail = '') {
    $now = [DateTimeOffset]::Now.ToString('o')
    $writer.WriteLine("TEST_CUE,$Cue,$now,$Detail")
    $writer.Flush()
    Write-Host "$Cue $Detail"
}

function Read-BoardTestLine {
    try { $line = $port.ReadLine().Trim() } catch [TimeoutException] { return $null }
    if (!$line) { return $null }
    $writer.WriteLine($line)
    if ($line -like 'ERROR,*') { throw $line }
    return $line
}

function Read-BoardTestSample([string]$Line) {
    if ($Line -notmatch $rawPattern) { return $null }
    $sample = [pscustomobject]@{ Time = [long]$Matches[1]; Red = [int]$Matches[2]; Ir = [int]$Matches[3] }
    $state.LastSample = $sample.Time
    $nearRail = $sample.Red -ge $ppgRailThreshold -or $sample.Ir -ge $ppgRailThreshold
    $state.RailRun = if ($nearRail) { $state.RailRun + 1 } else { 0 }
    if ($state.RailRun -ge 10) { throw 'Sustained near-full-scale ADC in board test' }
    return $sample
}

function Set-BoardTestLed([int]$Level) {
    $code = $codes[$Level - 2]
    Write-BoardTestCue 'LED_REQUEST' "D$Level,0x$code,$($state.LastSample)"
    $port.WriteLine("led$Level")
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $marker = $null
    while ($clock.Elapsed.TotalSeconds -lt 4) {
        $line = Read-BoardTestLine
        if (!$line) { continue }
        $null = Read-BoardTestSample $line
        if ($line -match '^PPG_LED_CHANGE,(\d+),(0x[0-9A-F]{2})$') {
            if ($Matches[2] -ne "0x$code" -or ($null -ne $state.LastSample -and [long]$Matches[1] -lt $state.LastSample)) {
                throw "Unexpected acknowledgement: $line"
            }
            $marker = [long]$Matches[1]
        } elseif ($line -like 'PPG_REGS,*') {
            $expected = "PPG_REGS,PART_ID=0x15,FIFO_CONFIG=0x00,MODE_CONFIG=0x03,SPO2_CONFIG=0x27,LED1_PA=0x$code,LED2_PA=0x$code"
            if ($null -eq $marker -or $line -ne $expected) { throw "Bad readback: $line" }
            Write-BoardTestCue 'LED_CONFIRMED' "D$Level,$marker"
            return $marker
        }
    }
    throw "Missing marker/readback for D$Level"
}

function Read-BoardTestBaseline([long]$NotBefore, [int]$Level) {
    $window = New-PpgBaselineWindow
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while ($clock.Elapsed.TotalSeconds -lt 25) {
        $sample = Read-BoardTestSample (Read-BoardTestLine)
        if (!$sample -or $sample.Time -lt $NotBefore) { continue }
        Add-PpgBaselineSample $window $sample.Time $sample.Red $sample.Ir
        if ($window.Ready) {
            $b = $window.Ready
            Write-BoardTestCue 'OFF_BASELINE' "D$Level,$($b.Red),$($b.Ir),$($b.RedMin),$($b.RedMax),$($b.IrMin),$($b.IrMax),$($window.HighSamples),$($sample.Time)"
            return $b
        }
    }
    throw "No confirmed baseline in D$Level ($($window.LastRejection), $($window.HighSamples) high samples)"
}

function Wait-BoardTestPhase($Tracker, [string]$Target) {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while ($clock.Elapsed.TotalSeconds -lt 160) {
        $sample = Read-BoardTestSample (Read-BoardTestLine)
        if (!$sample) { continue }
        $previous = $Tracker.Phase
        Update-PpgContactTracker $Tracker $sample.Time $sample.Red $sample.Ir
        if ($previous -ne $Tracker.Phase) {
            Write-BoardTestCue 'PHASE' "$($sample.Time),$($Tracker.Phase),$($Tracker.Start),$($Tracker.Released)"
        }
        if ($Tracker.Phase -eq $Target) { return }
        if ($Target -ne 'NO_CONTACT' -and $null -ne $Tracker.Released) {
            throw 'Contact ended before stable DC was reached'
        }
    }
    throw "Timed out waiting for $Target"
}

try {
    $target = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputLog)
    $stream = [IO.File]::Open($target, 'CreateNew', 'Write', 'Read')
    $writer = [IO.StreamWriter]::new($stream, [Text.UTF8Encoding]::new($false))
    $port.Open()
    $port.DiscardInBuffer()
    $port.WriteLine('raw')
    foreach ($level in (2, 3, 4, 3)) {
        $marker = Set-BoardTestLed $level
        $baseline = Read-BoardTestBaseline ($marker + 500) $level
    }
    $tracker = New-PpgContactTracker $baseline
    $b = $baseline
    Write-BoardTestCue 'PLACE_FINGER' "Red=$($b.Red) IR=$($b.Ir)"
    Wait-BoardTestPhase $tracker 'ACQUIRING'
    Write-BoardTestCue 'KEEP_FINGER' 'raw LED transitions'
    foreach ($level in (2, 3, 4, 3)) {
        $marker = Set-BoardTestLed $level
        $clock = [Diagnostics.Stopwatch]::StartNew()
        $retained = 0
        while ($clock.Elapsed.TotalSeconds -lt 1.8) {
            $sample = Read-BoardTestSample (Read-BoardTestLine)
            if ($sample -and $sample.Time -ge $marker + 500) { $retained++ }
        }
        if ($retained -lt 100) { throw "Insufficient streaming PPG data during D$Level" }
    }
    $invalid = New-PpgBaselineWindow
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $seen = 0
    while ($seen -lt 160 -and $clock.Elapsed.TotalSeconds -lt 5) {
        $sample = Read-BoardTestSample (Read-BoardTestLine)
        if (!$sample) { continue }
        Add-PpgBaselineSample $invalid $sample.Time $sample.Red $sample.Ir
        $seen++
    }
    if ($seen -lt 160 -or $invalid.Ready -or $invalid.HighSamples -lt 160) {
        throw 'Expected a continuous deliberately covered baseline during this check'
    }
    Write-BoardTestCue 'LIFT_FINGER' "invalid_baseline_rejected_samples=$($invalid.HighSamples)"
    Reset-PpgSettling $tracker
    $tracker.LastMs = $state.LastSample
    Wait-BoardTestPhase $tracker 'NO_CONTACT'
    $baseline = Read-BoardTestBaseline $tracker.Released 3
    $tracker = New-PpgContactTracker $baseline
    Write-BoardTestCue 'PLACE_AGAIN' "Red=$($baseline.Red) IR=$($baseline.Ir)"
    Wait-BoardTestPhase $tracker 'ACQUIRING'
    Write-BoardTestCue 'FINAL_LIFT' 'verify release'
    Wait-BoardTestPhase $tracker 'NO_CONTACT'
    Write-BoardTestCue 'COMPLETE' 'board checks complete'
} catch {
    if ($writer) { Write-BoardTestCue 'INCOMPLETE' ($_.Exception.Message -replace '[\r\n]+', ' ') }
    throw
} finally {
    if ($port.IsOpen) { try { $port.WriteLine('view') } catch {} }
    $port.Dispose()
    if ($writer) { $writer.Dispose() }
}
