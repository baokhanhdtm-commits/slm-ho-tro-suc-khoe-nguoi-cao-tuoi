param(
    [Parameter(Mandatory)][string]$RunDirectory,
    [ValidateSet('bpm30', 'bpmad')][string]$Mode = 'bpm30',
    [string]$PortName = 'COM9'
)

$ErrorActionPreference = 'Stop'
$directory = (Resolve-Path -LiteralPath $RunDirectory).Path
$log = Join-Path $directory 'board.log'
$control = Join-Path $directory 'command.txt'
$live = Join-Path $directory 'live.json'
$encoding = [Text.UTF8Encoding]::new($false)
$serial = [IO.Ports.SerialPort]::new($PortName, 460800, 'None', 8, 'One')
$serial.NewLine = "`n"
$serial.ReadBufferSize = 65536
$serial.ReadTimeout = 175
$serial.WriteTimeout = 1000
$clock = [Diagnostics.Stopwatch]::StartNew()
$state = [ordered]@{ state = 'CONNECTING'; reason = ''; bpm = $null; mode = $Mode; contact = $null;
    tick = 0L; expiry = -1L; reset = $null; registers = ''; latestEvaluation = $null; evaluations = 0;
    ppgSamples = 0; diagnostic = ''; fifo = ''; serialState = ''; hostTime = ''; red = $null; ir = $null }
$stream = [IO.File]::Open($log, 'CreateNew', 'Write', 'Read')
$writer = [IO.StreamWriter]::new($stream, $encoding)
$heartbeat = -1000L
$lastControl = ''

function Save-Status {
    $state.hostTime = [DateTimeOffset]::Now.ToString('o')
    $status = ConvertTo-Json -InputObject $state -Compress
    [IO.File]::WriteAllText($live, $status, $encoding)
    $writer.Flush()
}

try {
    $serial.Open()
    $writer.WriteLine("HOST,OPEN,$([DateTimeOffset]::Now.ToString('o')),$PortName")
    $serial.WriteLine('raw')
    $serial.WriteLine('regs')
    while ($true) {
        $line = ''
        try { $line = $serial.ReadLine().Trim() } catch [TimeoutException] {}
        if ($line) {
            $writer.WriteLine($line)
            $fields = $line.Split(',')
            switch ($fields[0]) {
                'RESET_REASON' { $state.reset = $fields[1] }
                'PPG_REGS' {
                    $state.registers = $line
                    if ($state.state -eq 'CONNECTING') {
                        $state.state = 'WAITING_TO_START'
                        $writer.WriteLine("HOST,SEND,$([DateTimeOffset]::Now.ToString('o')),$Mode")
                        $serial.WriteLine($Mode)
                    }
                }
                'BPM_START' {
                    $state.mode = $fields[2]
                    $state.contact = $null
                    $state.bpm = $null
                    $state.latestEvaluation = $null
                }
                'RAW' {
                    $state.tick = [long]$fields[2]
                    if ($fields[4] -eq '1') {
                        $state.ppgSamples++
                        $state.red = [int]$fields[6]
                        $state.ir = [int]$fields[7]
                    }
                    if ($state.expiry -ge 0 -and $state.tick -ge $state.expiry) { $state.bpm = $null }
                }
                'BPM' {
                    $state.state = $fields[2]
                    $state.reason = $fields[3]
                    $state.expiry = [long]$fields[4]
                    $state.bpm = if ($fields[7] -eq 'null' -or $state.tick -ge $state.expiry) { $null }
                                 else { [double]::Parse($fields[7], [Globalization.CultureInfo]::InvariantCulture) }
                    if ($state.state -eq 'CONTACT_DETECTED') { $state.contact = [long]$fields[1] }
                    if ($state.state -in 'CONTACT_LOST', 'NO_CONTACT', 'AWAIT_BASELINE') { $state.contact = $null }
                    if ($fields[5] -ne '-1' -and $state.state -ne 'EVALUATING') {
                        $state.latestEvaluation = [long]$fields[1]
                        $state.evaluations++
                    }
                    Write-Host ('[{0:HH:mm:ss}] {1} | BPM={2} | {3}' -f (Get-Date), $state.state, $fields[7], $state.reason)
                    $writer.WriteLine("HOST_EVENT,$([DateTimeOffset]::Now.ToString('o')),$($fields[1]),$($fields[2])")
                }
                'BPM_DIAG' { $state.diagnostic = $line }
                'PPG_DIAG' { $state.fifo = $line }
                'STATE' { $state.serialState = $line }
                'ERROR' { Write-Host $line; $state.reason = $line }
            }
        }

        if ($clock.ElapsedMilliseconds - $heartbeat -ge 250) {
            $heartbeat = $clock.ElapsedMilliseconds
            if (Test-Path -LiteralPath $control) {
                $entry = [IO.File]::ReadAllText($control, $encoding).Trim()
                if ($entry -and $entry -ne $lastControl) {
                    $lastControl = $entry
                    $instruction = ($entry -split ' ', 2)[-1]
                    $writer.WriteLine("HOST,SEND,$([DateTimeOffset]::Now.ToString('o')),$instruction")
                    if ($instruction -match '^(bpm30|bpmad|bpmoff|regs)$') { $serial.WriteLine($instruction) }
                    if ($instruction -eq 'end') { break }
                }
            }
            Save-Status
        }
    }
} finally {
    $state.state = 'DISCONNECTED'
    $state.bpm = $null
    Save-Status
    $writer.Dispose()
    $serial.Dispose()
}
