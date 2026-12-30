param(
    [string]$PortName = 'COM9',
    [switch]$FingerOffConfirmed
)

$ErrorActionPreference = 'Stop'
if (!$FingerOffConfirmed) { throw 'Confirm the finger is off the sensor, then pass -FingerOffConfirmed.' }
$expected = 'PPG_REGS,PART_ID=0x15,FIFO_CONFIG=0x00,MODE_CONFIG=0x03,SPO2_CONFIG=0x27,LED1_PA=0x30,LED2_PA=0x30'
$port = [IO.Ports.SerialPort]::new($PortName, 460800, 'None', 8, 'One')
$port.ReadTimeout = 100
$port.WriteTimeout = 1000
$port.ReadBufferSize = 16384
$port.NewLine = [string][char]10

try {
    $port.Open()
    $port.DiscardInBuffer()
    $port.WriteLine('view')
    $port.WriteLine('led3')
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $verified = $false
    while ($clock.Elapsed.TotalSeconds -lt 4) {
        try { $line = $port.ReadLine().Trim() } catch [TimeoutException] { continue }
        if ($line -eq $expected) { $verified = $true; break }
        if ($line -like 'ERROR,*' -or $line -like 'PPG_REGS,*') { throw "Unexpected register response: $line" }
    }
    if (!$verified) { throw 'D3 register readback timed out' }
    $port.WriteLine('raw')
    & {
        while ($port.IsOpen) {
            try { $line = $port.ReadLine().Trim() } catch [TimeoutException] { $line = '' }
            if ($line -like 'BOOT,*' -or
                ($line -like 'PPG_LED_CHANGE,*' -and $line -notlike '*,0x30') -or
                ($line -like 'PPG_REGS,*' -and $line -ne $expected)) {
                # A reset or configuration change invalidates the current calibration.
                "$($clock.ElapsedMilliseconds)|ERROR,ppg_config_changed"
                break
            }
            "$($clock.ElapsedMilliseconds)|$line"
        }
    } | python -X utf8 -B -u "$PSScriptRoot/ppg_realtime.py"
    if ($LASTEXITCODE) { throw "Realtime processor exited with code $LASTEXITCODE" }
} finally {
    if ($port.IsOpen) { try { $port.WriteLine('view') } catch {} }
    $port.Dispose()
}
