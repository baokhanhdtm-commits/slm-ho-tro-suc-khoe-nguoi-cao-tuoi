# Host acquisition checks. These constants do not participate in BPM scoring.
$ppgAdcMax = 262143
$ppgRailThreshold = [Math]::Ceiling(0.99 * $ppgAdcMax)
$ppgOffCeiling = 20000
$ppgBaselineCount = 160
$ppgPresenceMs = 350
$ppgMaxGapMs = 50

function Get-PpgContactLimits([int]$Red, [int]$Ir) {
    $redMargin = [Math]::Max(3000, 0.3 * $Red)
    $irMargin = [Math]::Max(3000, 0.3 * $Ir)
    [pscustomobject]@{
        RedOn = [Math]::Ceiling($Red + $redMargin)
        IrOn = [Math]::Ceiling($Ir + $irMargin)
        RedOff = $Red + $redMargin / 2
        IrOff = $Ir + $irMargin / 2
    }
}

function Get-PpgBaselineRejection($Baseline) {
    if ($Baseline.RedMin -lt 0 -or $Baseline.IrMin -lt 0 -or
        $Baseline.RedMax -gt $ppgAdcMax -or $Baseline.IrMax -gt $ppgAdcMax) {
        return 'adc_out_of_range'
    }
    $limits = Get-PpgContactLimits $Baseline.Red $Baseline.Ir
    if ($limits.RedOn -ge $ppgRailThreshold -or $limits.IrOn -ge $ppgRailThreshold) {
        return 'contact_threshold_without_adc_headroom'
    }
    if ($Baseline.RedMax -ge $ppgOffCeiling -or $Baseline.IrMax -ge $ppgOffCeiling) {
        return 'off_finger_level_too_high'
    }
    if ($Baseline.RedMax - $Baseline.RedMin -gt [Math]::Max(600, 0.1 * $Baseline.Red) -or
        $Baseline.IrMax - $Baseline.IrMin -gt [Math]::Max(600, 0.1 * $Baseline.Ir)) {
        return 'off_finger_level_unstable'
    }
    return $null
}

function New-PpgBaselineWindow {
    @{
        Red = [System.Collections.Generic.List[int]]::new()
        Ir = [System.Collections.Generic.List[int]]::new()
        LastMs = $null
        LastRejection = 'insufficient_off_finger_samples'
        HighSamples = 0
        Ready = $null
    }
}

function Add-PpgBaselineSample($Window, [long]$TimeMs, [int]$Red, [int]$Ir) {
    $gap = $TimeMs - $Window.LastMs
    $discontinuity = $null -ne $Window.LastMs -and ($gap -lt 0 -or $gap -gt $ppgMaxGapMs)
    $Window.LastMs = $TimeMs
    if ($discontinuity) {
        $Window.Red.Clear()
        $Window.Ir.Clear()
        $Window.LastRejection = 'off_finger_timestamps_discontinuous'
    }
    if ($Red -lt 0 -or $Ir -lt 0 -or $Red -ge $ppgOffCeiling -or $Ir -ge $ppgOffCeiling) {
        $Window.Red.Clear()
        $Window.Ir.Clear()
        $Window.LastRejection = 'off_finger_level_too_high_or_invalid'
        $Window.HighSamples++
        return
    }
    $Window.Red.Add($Red)
    $Window.Ir.Add($Ir)
    if ($Window.Red.Count -lt $ppgBaselineCount) { return }
    $Window.Red.Sort()
    $Window.Ir.Sort()
    $mid = [int]($ppgBaselineCount / 2)
    $candidate = [pscustomobject]@{
        Red = $Window.Red[$mid]; RedMin = $Window.Red[0]; RedMax = $Window.Red[-1]
        Ir = $Window.Ir[$mid]; IrMin = $Window.Ir[0]; IrMax = $Window.Ir[-1]
    }
    $Window.LastRejection = Get-PpgBaselineRejection $candidate
    if ($null -eq $Window.LastRejection) { $Window.Ready = $candidate }
    $Window.Red.Clear()
    $Window.Ir.Clear()
}

function New-PpgContactTracker($Baseline) {
    @{
        Limits = Get-PpgContactLimits $Baseline.Red $Baseline.Ir
        FirstOn = $null
        FirstOff = $null
        Start = $null
        Released = $null
        LastMs = $null
        Phase = 'NO_CONTACT'
        BucketStart = $null
        Red = [System.Collections.Generic.List[int]]::new()
        Ir = [System.Collections.Generic.List[int]]::new()
        PreviousRed = $null
        PreviousIr = $null
        StableBuckets = 0
    }
}

function Reset-PpgSettling($Tracker) {
    $Tracker.Phase = 'CONTACT_SETTLING'
    $Tracker.BucketStart = $null
    $Tracker.Red.Clear()
    $Tracker.Ir.Clear()
    $Tracker.PreviousRed = $null
    $Tracker.PreviousIr = $null
    $Tracker.StableBuckets = 0
}

function Update-PpgContactTracker($Tracker, [long]$TimeMs, [int]$Red, [int]$Ir) {
    $gap = $TimeMs - $Tracker.LastMs
    if ($null -ne $Tracker.LastMs -and ($gap -lt 0 -or $gap -gt $ppgMaxGapMs)) {
        $Tracker.FirstOn = $null
        $Tracker.FirstOff = $null
        if ($null -ne $Tracker.Start) { Reset-PpgSettling $Tracker }
    }
    $Tracker.LastMs = $TimeMs
    if ($null -eq $Tracker.Start) {
        if ($Red -lt $Tracker.Limits.RedOn -or $Ir -lt $Tracker.Limits.IrOn) {
            $Tracker.FirstOn = $null
        } else {
            if ($null -eq $Tracker.FirstOn) { $Tracker.FirstOn = $TimeMs }
            if ($TimeMs - $Tracker.FirstOn -ge $ppgPresenceMs) {
                $Tracker.Start = $Tracker.FirstOn
                $Tracker.Phase = 'CONTACT_DETECTED'
            }
        }
        return
    }

    # A lower release level and a duration bound prevent optical chatter.
    if ($Red -lt $Tracker.Limits.RedOff -and $Ir -lt $Tracker.Limits.IrOff) {
        if ($null -eq $Tracker.FirstOff) { $Tracker.FirstOff = $TimeMs }
        Reset-PpgSettling $Tracker
        if ($TimeMs - $Tracker.FirstOff -ge $ppgPresenceMs) {
            $Tracker.Released = $Tracker.FirstOff
            $Tracker.Phase = 'NO_CONTACT'
        }
        return
    }
    $Tracker.FirstOff = $null
    if ($Tracker.Phase -eq 'CONTACT_DETECTED') { Reset-PpgSettling $Tracker }
    if ($Red -lt $Tracker.Limits.RedOn -or $Ir -lt $Tracker.Limits.IrOn) {
        Reset-PpgSettling $Tracker
        return
    }

    # The settling label uses 3 consecutive one-second DC blocks. It never
    # changes the start/end markers or the quality gate in the Python pipeline.
    if ($null -eq $Tracker.BucketStart) { $Tracker.BucketStart = $TimeMs }
    if ($TimeMs - $Tracker.BucketStart -ge 1000) {
        $Tracker.Red.Sort()
        $Tracker.Ir.Sort()
        $middle = [int][Math]::Floor($Tracker.Red.Count / 2)
        $redDc = $Tracker.Red[$middle]
        $irDc = $Tracker.Ir[$middle]
        $stable = $null -ne $Tracker.PreviousRed -and
            [Math]::Abs($redDc - $Tracker.PreviousRed) -le 0.02 * $Tracker.PreviousRed -and
            [Math]::Abs($irDc - $Tracker.PreviousIr) -le 0.02 * $Tracker.PreviousIr
        $Tracker.StableBuckets = if ($stable) { $Tracker.StableBuckets + 1 } else { 1 }
        $Tracker.Phase = if ($Tracker.StableBuckets -ge 3) { 'ACQUIRING' } else { 'CONTACT_SETTLING' }
        $Tracker.PreviousRed = $redDc
        $Tracker.PreviousIr = $irDc
        $Tracker.Red.Clear()
        $Tracker.Ir.Clear()
        $Tracker.BucketStart = $TimeMs
    }
    $Tracker.Red.Add($Red)
    $Tracker.Ir.Add($Ir)
}
