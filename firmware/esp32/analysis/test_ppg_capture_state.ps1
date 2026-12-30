param(
    [string]$LogDirectory = 'outputs/sensor_tests/ppg_led',
    [string]$ReportPath
)

$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/ppg_capture_state.ps1"

function Assert-Ppg($Condition, [string]$Message) {
    if (!$Condition) { throw $Message }
}

$window = New-PpgBaselineWindow
for ($i = 0; $i -lt 160; $i++) { Add-PpgBaselineSample $window (10 * $i) 204539 211787 }
Assert-Ppg ($null -eq $window.Ready -and $window.HighSamples -eq 160) 'Elevated baseline passed'
for ($i = 160; $i -lt 320; $i++) { Add-PpgBaselineSample $window (10 * $i) 1000 1100 }
Assert-Ppg ($window.Ready.Ir -eq 1100) 'Valid baseline did not recover'
$tracker = New-PpgContactTracker $window.Ready
for ($i = 320; $i -lt 340; $i++) { Update-PpgContactTracker $tracker (10 * $i) 9000 9000 }
Update-PpgContactTracker $tracker 3600 9000 9000
Assert-Ppg ($null -eq $tracker.Start) 'A gap counted as sustained contact'
for ($i = 361; $i -le 395; $i++) { Update-PpgContactTracker $tracker (10 * $i) 9000 9000 }
Assert-Ppg ($tracker.Start -eq 3600 -and $tracker.Phase -eq 'CONTACT_DETECTED') 'Contact confirmation failed'
for ($i = 396; $i -le 720; $i++) { Update-PpgContactTracker $tracker (10 * $i) 9000 9000 }
Assert-Ppg ($tracker.Phase -eq 'ACQUIRING') 'Stable DC did not reach ACQUIRING'
for ($i = 721; $i -le 800; $i++) { Update-PpgContactTracker $tracker (10 * $i) 3100 3200 }
Assert-Ppg ($null -eq $tracker.Released -and $tracker.Phase -eq 'CONTACT_SETTLING') 'Hysteresis band caused false release'
for ($i = 801; $i -le 836; $i++) { Update-PpgContactTracker $tracker (10 * $i) 1000 1100 }
Assert-Ppg ($tracker.Released -eq 8010 -and $tracker.Phase -eq 'NO_CONTACT') 'Release confirmation failed'
$window = New-PpgBaselineWindow
for ($i = 0; $i -lt 160; $i++) { Add-PpgBaselineSample $window (10 * $i) (500 + 20 * ($i % 80)) 1000 }
Assert-Ppg ($window.LastRejection -eq 'off_finger_level_unstable') 'Unstable baseline passed'
try {
    & "$PSScriptRoot/capture_ppg_trial.ps1" -Trial D1-1 -PortName 'not-a-real-port' -OutputLog 'not-created.log'
    throw 'Capture proceeded without operator confirmation'
} catch {
    Assert-Ppg ($_.Exception.Message -like '*pass -FingerOffConfirmed*') 'Confirmation did not stop capture before opening the port'
}

$rawPattern = '^RAW,\d+,\d+,1,1,(\d+),(\d+),(\d+),'
$captures = @(Get-ChildItem -LiteralPath $LogDirectory -Filter 'D?-?_*.log' | Sort-Object Name)
Assert-Ppg ($captures.Count -eq 27) 'Expected all 27 captured logs'
$rows = foreach ($file in $captures) {
    $metadata = @{}
    $window = New-PpgBaselineWindow
    $tracker = $null
    $status = 'missing_baseline'
    $stableAt = $null
    $baselineAt = $null
    $sampleMs = $null
    $endMs = $null
    $railRun = 0
    foreach ($line in [IO.File]::ReadLines($file.FullName)) {
        if ($line -match '^# ([^=]+)=(.*)$') {
            $metadata[$Matches[1]] = $Matches[2]
        } elseif ($status -in @('missing_baseline', 'waiting_for_contact', 'contact_detected') -and $line -match $rawPattern) {
            $sampleMs = [long]$Matches[1]
            $red = [int]$Matches[2]
            $ir = [int]$Matches[3]
            $railRun = if ($red -ge $ppgRailThreshold -or $ir -ge $ppgRailThreshold) { $railRun + 1 } else { 0 }
            if ($railRun -ge 10) { $status = 'near_rail'; continue }
            if ($null -eq $window.Ready) {
                Add-PpgBaselineSample $window $sampleMs $red $ir
                if ($window.Ready) {
                    $tracker = New-PpgContactTracker $window.Ready
                    $status = 'waiting_for_contact'
                    $baselineAt = $sampleMs
                }
                continue
            }
            if ($null -ne $tracker.Start -and ($sampleMs - $tracker.LastMs -gt $ppgMaxGapMs -or $sampleMs -lt $tracker.LastMs)) {
                $status = 'ppg_gap'
                continue
            }
            Update-PpgContactTracker $tracker $sampleMs $red $ir
            if ($null -ne $tracker.Start) { $status = 'contact_detected' }
            if ($tracker.Phase -eq 'ACQUIRING' -and $null -eq $stableAt) { $stableAt = $sampleMs }
            if ($null -ne $tracker.Released) {
                $status = 'finger_released'
                $endMs = $tracker.Released
            } elseif ($null -ne $tracker.Start -and $sampleMs - $tracker.Start -ge 55000) {
                $status = '55_seconds'
                $endMs = $tracker.Start + 55000
            }
        } elseif ($status -eq 'contact_detected' -and $line -match '^STATE,\d+,[023],') {
            $status = 'ppg_io_error'
        }
    }
    $rejection = 'no_recorded_baseline'
    $redOn = $null
    $irOn = $null
    if ($metadata.ContainsKey('no_contact_ir')) {
        $redMin, $redMax = $metadata.no_contact_red_min_max -split ','
        $irMin, $irMax = $metadata.no_contact_ir_min_max -split ','
        $recorded = @{
            Red = [int]$metadata.no_contact_red; Ir = [int]$metadata.no_contact_ir
            RedMin = [int]$redMin; RedMax = [int]$redMax
            IrMin = [int]$irMin; IrMax = [int]$irMax
        }
        $limits = Get-PpgContactLimits $recorded.Red $recorded.Ir
        $redOn = $limits.RedOn
        $irOn = $limits.IrOn
        $rejection = Get-PpgBaselineRejection $recorded
        if (!$rejection) { $rejection = 'valid' }
        if ($rejection -ne 'valid' -and $status -eq '55_seconds') {
            # No new operator cue exists in an old log. Preserve the observation
            # but do not treat a later detected window as a validated replay.
            $status = 'later_signal_after_invalid_baseline'
        }
    }
    [pscustomobject]@{
        Log = $file.Name
        Original = $metadata.capture_status
        RecordedBaseline = $rejection
        RecordedRedOn = $redOn
        RecordedIrOn = $irOn
        ReplayBaselineMs = $baselineAt
        BaselineRed = $window.Ready.Red
        BaselineIr = $window.Ready.Ir
        OldContactMs = $metadata.contact_start_ms
        ReplayContactMs = $tracker.Start
        FirstAcquiringMs = $stableAt
        ReplayEndMs = $endMs
        Replay = $status
    }
}
$completed = @($rows | Where-Object Original -eq 'complete_timed')
Assert-Ppg ($completed.Count -eq 16) 'Expected 16 completed original logs'
Assert-Ppg (@($completed | Where-Object RecordedBaseline -ne 'valid').Count -eq 0) 'A completed log had an invalid recorded baseline'
Assert-Ppg (@($completed | Where-Object Replay -ne '55_seconds').Count -eq 0) 'A completed log failed optical replay'
Assert-Ppg (@($completed | Where-Object { $_.OldContactMs -ne [string]$_.ReplayContactMs }).Count -eq 0) 'Replay shifted an original contact marker'
$d4 = $rows | Where-Object Log -eq 'D4-1_20261206_175324_074.log'
Assert-Ppg ($d4.RecordedBaseline -eq 'contact_threshold_without_adc_headroom' -and $d4.RecordedIrOn -gt $ppgAdcMax) 'Did not reproduce the D4-1 impossible IR threshold'
if ($ReportPath) { $rows | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $ReportPath -Encoding utf8 }
$rows | Group-Object RecordedBaseline | Select-Object Name,Count | Format-Table
$rows | Group-Object Replay | Select-Object Name,Count | Format-Table
'OK: baseline, confirmation, hysteresis, settling states, and 27 raw-log replays.'
