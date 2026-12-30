param(
    [Parameter(Mandatory)][string]$OutputLog,
    [Parameter(Mandatory)][ValidatePattern('^(?:[ABC][1-5]|D[1-4]-[1-4]|[EF][1-3])$')][string]$Trial,
    [string]$PortName = 'COM9',
    [switch]$FingerOffConfirmed
)

$ErrorActionPreference = 'Stop'
if (!$FingerOffConfirmed) {
    throw 'Confirm the finger and other objects are clear of the LEDs, then pass -FingerOffConfirmed.'
}
. "$PSScriptRoot/ppg_capture_state.ps1"
$Trial = $Trial.ToUpperInvariant()
$port = [System.IO.Ports.SerialPort]::new($PortName, 460800, 'None', 8, 'One')
$port.ReadTimeout = 200
$port.WriteTimeout = 1000
$port.ReadBufferSize = 16384
$port.NewLine = "`n"
$order = switch ($Trial) {
    'F1' { 2, 3, 4 }
    'F2' { 3, 4, 2 }
    'F3' { 4, 2, 3 }
}
$isF = $Trial.StartsWith('F')
$isE = $Trial.StartsWith('E')
$ledCondition = if ($isF) { $order[0] } elseif ($isE) { 3 } elseif ($Trial -match '^D([1-4])-') { [int]$Matches[1] } else { 0 }
$ledCodes = '24', '18', '24', '30', '40'
$ledCode = $ledCodes[$ledCondition]
$writer = $null
$railRun = 0
$phaseMs = 45000
$targetMs = if ($isF) { 3 * $phaseMs } elseif ($isE) { 120000 } elseif ($ledCondition) { 55000 } else { 60000 }
$minimumMs = if ($isF -or $isE) { $targetMs } else { 45000 }
$maximumMs = if ($isF -or $isE) { $targetMs + 5000 } else { 60000 }
$watchCues = if ($isF) { 20, 35 } elseif ($isE) { 30, 60, 90, 115 } else { 30, 45, 53 }
$watchCueIndex = 0

function Read-CaptureLine {
    try { return $port.ReadLine().Trim() }
    catch [TimeoutException] { return $null }
}

function Send-CaptureCue([int]$Frequency) {
    try { [Console]::Beep($Frequency, 160) } catch {}
}

function Get-CaptureRegisters([int]$Level) {
    $code = $ledCodes[$Level]
    "PPG_REGS,PART_ID=0x15,FIFO_CONFIG=0x00,MODE_CONFIG=0x03,SPO2_CONFIG=0x27,LED1_PA=0x$code,LED2_PA=0x$code"
}

function Write-CapturePhase([long]$TimeMs, [string]$Phase) {
    $writer.WriteLine("CONTACT_STATE,$TimeMs,$Phase")
}

try {
    $target = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputLog)
    $stream = [System.IO.File]::Open($target, 'CreateNew', 'Write', 'Read')
    $writer = [System.IO.StreamWriter]::new($stream, [System.Text.UTF8Encoding]::new($false))
    $writer.WriteLine("# host_start=$([DateTimeOffset]::Now.ToString('o'))")
    $writer.WriteLine("# trial=$Trial")
    $writer.WriteLine('# finger_off_operator_confirmed=1')
    if ($ledCondition) { $writer.WriteLine("# requested_led_pa=0x$ledCode") }
    $port.Open()
    $port.DiscardInBuffer()
    if ($ledCondition) {
        $port.WriteLine('view')
        $port.WriteLine("led$ledCondition")
    } else {
        $port.WriteLine('regs')
    }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $registers = $null
    while ($clock.Elapsed.TotalSeconds -lt 4) {
        $line = Read-CaptureLine
        if ($line -like 'PPG_REGS,*') { $registers = $line; break }
        if ($line -like 'ERROR,*') { $writer.WriteLine($line) }
    }
    if ($registers) { $writer.WriteLine($registers) }
    if ($registers -ne (Get-CaptureRegisters $ledCondition)) { throw "MAX30102 readback mismatch or unavailable: $registers" }
    $port.WriteLine('raw')

    $baselineWindow = New-PpgBaselineWindow
    $clock.Restart()
    while ($null -eq $baselineWindow.Ready -and $clock.Elapsed.TotalSeconds -lt 20) {
        $line = Read-CaptureLine
        if ($line -match '^(RAW|STATE|MODE|PPG_DIAG|ERROR),') { $writer.WriteLine($line) }
        if ($line -match '^RAW,\d+,\d+,1,1,(\d+),(\d+),(\d+),') {
            $tick = [long]$Matches[1]
            $red = [int]$Matches[2]
            $ir = [int]$Matches[3]
            if ($red -ge $ppgRailThreshold -or $ir -ge $ppgRailThreshold) {
                $railRun++
                if ($railRun -ge 10) { throw 'Sustained near-full-scale ADC before placing finger' }
            } else { $railRun = 0 }
            Add-PpgBaselineSample $baselineWindow $tick $red $ir
        }
    }
    $writer.WriteLine("# baseline_high_or_invalid_samples=$($baselineWindow.HighSamples)")
    if ($null -eq $baselineWindow.Ready) { throw "No stable off-finger baseline: $($baselineWindow.LastRejection)" }
    $baseline = $baselineWindow.Ready
    $tracker = New-PpgContactTracker $baseline
    $writer.WriteLine("# no_contact_red=$($baseline.Red)")
    $writer.WriteLine("# no_contact_ir=$($baseline.Ir)")
    $writer.WriteLine("# no_contact_red_min_max=$($baseline.RedMin),$($baseline.RedMax)")
    $writer.WriteLine("# no_contact_ir_min_max=$($baseline.IrMin),$($baseline.IrMax)")
    $writer.WriteLine("# contact_on_red_ir=$($tracker.Limits.RedOn),$($tracker.Limits.IrOn)")
    $writer.WriteLine('# contact_start_source=optical_presence_threshold')
    Write-CapturePhase $baselineWindow.LastMs $tracker.Phase
    $writer.Flush()
    Write-Output "BASELINE $Trial Red=$($baseline.Red) IR=$($baseline.Ir)"
    Write-Output "PLACE_FINGER $Trial"
    Send-CaptureCue 740

    $clock.Restart()
    $start = $null
    $released = $null
    $captureEnd = $null
    $lastSampleAt = 0.0
    $releaseCue = $false
    $deadline = 155
    $phaseIndex = 0
    $phaseStart = $null
    $requestedLevel = $null
    $requestedAt = $null
    $requestedTick = $null
    $ackTick = $null
    while ($clock.Elapsed.TotalSeconds -lt $deadline) {
        $line = Read-CaptureLine
        if ($line -match '^(RAW|STATE|MODE|PPG_DIAG|ERROR|PPG_REGS|PPG_LED_CHANGE),') { $writer.WriteLine($line) }
        if ($null -ne $start) {
            if ($line -match '^STATE,\d+,([023]),' -or $clock.Elapsed.TotalSeconds - $lastSampleAt -gt 0.5) {
                throw 'MAX30102 stopped sending data during contact. Repeat this trial.'
            }
        }
        if ($null -ne $requestedLevel) {
            if ($clock.Elapsed.TotalSeconds - $requestedAt -gt 2 -or $line -like 'ERROR,ppg_*') {
                throw 'LED switch did not get a verified board acknowledgement'
            }
            if ($line -match '^PPG_LED_CHANGE,(\d+),(0x[0-9A-F]{2})$') {
                if ($Matches[2] -ne "0x$($ledCodes[$requestedLevel])" -or
                    [long]$Matches[1] -lt $requestedTick) { throw "Unexpected LED marker: $line" }
                $ackTick = [long]$Matches[1]
            } elseif ($line -like 'PPG_REGS,*') {
                if ($null -eq $ackTick -or $line -ne (Get-CaptureRegisters $requestedLevel)) {
                    throw "LED transition register mismatch: $line"
                }
                $phaseIndex++
                $phaseStart = $ackTick
                $writer.WriteLine("# led_phase_$($phaseIndex + 1)=$phaseStart,0x$($ledCodes[$requestedLevel])")
                Reset-PpgSettling $tracker
                Write-CapturePhase $phaseStart $tracker.Phase
                $watchCueIndex = 0
                $requestedLevel = $null
                $ackTick = $null
            }
        }
        if ($line -notmatch ('^RAW,\d+,\d+,1,1,(\d+),(\d+),(\d+),')) { continue }
        $sampleMs = [long]$Matches[1]
        $red = [int]$Matches[2]
        $ir = [int]$Matches[3]
        if ($red -ge $ppgRailThreshold -or $ir -ge $ppgRailThreshold) {
            $railRun++
            if ($railRun -ge 10) { throw 'Sustained near-full-scale ADC during trial' }
        } else { $railRun = 0 }
        $gap = $sampleMs - $tracker.LastMs
        if ($null -ne $start -and ($gap -lt 0 -or $gap -gt 50)) {
            throw "PPG gap of $gap ms during contact. Repeat this trial."
        }
        $lastSampleAt = $clock.Elapsed.TotalSeconds
        $previousPhase = $tracker.Phase
        Update-PpgContactTracker $tracker $sampleMs $red $ir
        if ($tracker.Phase -ne $previousPhase) { Write-CapturePhase $sampleMs $tracker.Phase }
        if ($null -eq $start) {
            if ($null -ne $tracker.Start) {
                $start = $tracker.Start
                if ($isE -or $isF) { $deadline = $clock.Elapsed.TotalSeconds + $maximumMs / 1000 + 2 }
                $phaseStart = $start
                if ($isF) { $writer.WriteLine("# led_phase_1=$phaseStart,0x$ledCode") }
                $writer.WriteLine("# contact_start_ms=$start")
                Write-Output "CONTACT_STARTED $Trial"
            }
            continue
        }

        if ($null -ne $tracker.Released) { $released = $tracker.Released; break }

        if ($ledCondition) {
            $elapsed = $sampleMs - $phaseStart
            if ($watchCueIndex -lt $watchCues.Count -and $elapsed -ge 1000 * $watchCues[$watchCueIndex]) {
                $mark = $watchCues[$watchCueIndex++]
                $cueKey = if ($isF) { "watch_cue_phase_$($phaseIndex + 1)_$($mark)_s" } else { "watch_cue_$($mark)_s" }
                $writer.WriteLine("# $cueKey=$sampleMs,$([DateTimeOffset]::Now.ToString('o'))")
                $cueLabel = if ($isF) { "phase_$($phaseIndex + 1) $($mark)s" } else { "$($mark)s" }
                Write-Output "WATCH_MARK $Trial $cueLabel"
            }
            if ($isF -and $phaseIndex -lt $order.Count - 1 -and $elapsed -ge $phaseMs -and $null -eq $requestedLevel) {
                $requestedLevel = $order[$phaseIndex + 1]
                $requestedAt = $clock.Elapsed.TotalSeconds
                $requestedTick = $sampleMs
                $writer.WriteLine("# led_request_$($phaseIndex + 2)=$sampleMs,0x$($ledCodes[$requestedLevel]),$([DateTimeOffset]::Now.ToString('o'))")
                $port.WriteLine("led$requestedLevel")
                continue
            }
            $finished = if ($isF) { $phaseIndex -eq $order.Count - 1 -and $elapsed -ge $phaseMs } else { $elapsed -ge $targetMs }
            if ($finished) {
                $endOffset = if ($isF) { $phaseMs } else { $targetMs }
                $captureEnd = if ($null -eq $tracker.FirstOff) { $phaseStart + $endOffset } else { $tracker.FirstOff }
                Write-Output "RELEASE_FINGER $Trial"
                Send-CaptureCue 520
                Send-CaptureCue 520
                break
            }
            continue
        }
        if (!$releaseCue -and $sampleMs - $start -ge 50000) {
            $releaseCue = $true
            Write-Output "RELEASE_FINGER $Trial"
            Send-CaptureCue 520
            Send-CaptureCue 520
        }
        if ($sampleMs - $start -ge 60000) {
            if ($null -eq $tracker.FirstOff) { $captureEnd = $start + 60000; break }
            if ($sampleMs - $start -ge 60400) { $captureEnd = $tracker.FirstOff; break }
        }
    }
    if ($null -ne $released) {
        $stop = $released
        $status = 'complete'
        $writer.WriteLine("# finger_release_ms=$released")
    } elseif ($null -ne $captureEnd) {
        $stop = $captureEnd
        $status = 'complete_timed'
        $writer.WriteLine("# capture_end_ms=$captureEnd")
    } else {
        throw 'Contact or end marker not detected'
    }
    $durationMs = $stop - $start
    if ($durationMs -lt $minimumMs -or $durationMs -gt $maximumMs) {
        throw "Contact was $durationMs ms. Required range $minimumMs to $maximumMs ms."
    }
    if ($isF -and ($phaseIndex -ne 2 -or $stop - $phaseStart -lt $phaseMs)) {
        throw 'F trial ended before all three verified LED phases reached 45 seconds'
    }
    $writer.WriteLine("# capture_status=$status")
    Write-Output "CAPTURE_COMPLETE $Trial $durationMs ms $target"
} catch {
    if ($writer) {
        $writer.WriteLine('# capture_status=incomplete')
        $writer.WriteLine("# capture_error=$($_.Exception.Message -replace '[\r\n]+',' ')")
    }
    throw
} finally {
    if ($writer) {
        $writer.WriteLine("# host_end=$([DateTimeOffset]::Now.ToString('o'))")
        $writer.Dispose()
    }
    if ($port.IsOpen) { try { $port.WriteLine('view') } catch {} }
    $port.Dispose()
}
