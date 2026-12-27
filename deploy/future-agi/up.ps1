#requires -Version 5.1
[CmdletBinding()]
param(
    [switch]$ValidateOnly,
    [switch]$Pull,
    [string]$UpstreamCompose = "",
    [ValidateRange(1, 86400)][int]$HealthTimeoutSec = 90
)
$ErrorActionPreference = 'Stop'
$overlay = Join-Path $PSScriptRoot 'compose.override.yaml'
$template = Join-Path $PSScriptRoot '.env.example'
$envFile = Join-Path $PSScriptRoot '.env'
$defaults = [ordered]@{
    BACKEND_PORT = 18000
    FRONTEND_PORT = 13000
    FI_COLLECTOR_OTLP_HTTP_PORT = 4318
    FI_COLLECTOR_OTLP_PORT = 4317
    AGENTCC_GATEWAY_PORT = 8090
    MINIO_API_PORT = 9005
}
$targets = @(8000, 3000, 4318, 4317, 8080, 9005)
$services = @('app', 'postgres', 'clickhouse')
$secrets = @('SECRET_KEY', 'ID_TOKEN_SECRET', 'PG_PASSWORD', 'CH_PASSWORD',
    'MINIO_ROOT_PASSWORD', 'REDIS_PASSWORD', 'INTEGRATION_ENCRYPTION_KEY',
    'AGENTCC_ADMIN_TOKEN', 'AGENTCC_INTERNAL_API_KEY', 'AGENTCC_WEBHOOK_SECRET',
    'PROPERTY_CATALOG_API_PASSWORD', 'PROPERTY_CATALOG_CONSUMER_PASSWORD')

function New-LocalSecret([string]$Key) {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    if ($Key -eq 'INTEGRATION_ENCRYPTION_KEY') {
        return [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_')
    }
    return [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
}

function Invoke-Stack([ValidateSet('config','pull','up')][string]$Action) {
    $options = @('compose', '--env-file', $envFile, '-p', 'huigou-future-agi',
        '-f', $UpstreamCompose, '-f', $overlay, $Action)
    if ($Action -eq 'config') { $options += @('--format', 'json') }
    if ($Action -eq 'up') { $options += '-d' }
    # Windows PowerShell treats Docker progress on stderr as PowerShell errors.
    $ErrorActionPreference = 'Continue'
    $output = & docker @options 2>$null
    if ($LASTEXITCODE -ne 0) { throw "Docker compose $Action failed." }
    $ErrorActionPreference = 'Stop'
    if ($Action -eq 'config') { return ($output -join [Environment]::NewLine | ConvertFrom-Json) }
}

$phase = 'validate version lock and local templates'
$saved = @{}
try {
    $lock = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'version.lock.json') -Raw | ConvertFrom-Json
    if ($lock.repository -ne 'https://github.com/future-agi/future-agi.git' -or
        $lock.tag -notmatch '^v\d+\.\d+\.\d+$' -or $lock.compose_file -ne 'docker-compose.yml' -or
        $lock.compose_sha256 -notmatch '^[a-f0-9]{64}$' -or $lock.min_docker_memory_mib -ne 4096 -or
        $lock.forbidden_host_ports -notcontains 8000 -or @($lock.ports.PSObject.Properties).Count -ne 6) {
        throw 'Invalid lock.'
    }
    foreach ($service in $services) {
        $image = $lock.images.$service
        if (-not $image.name -or -not $image.PSObject.Properties['digest'] -or
            ($image.digest -and $image.digest -notmatch '^sha256:[a-f0-9]{64}$')) { throw 'Invalid image.' }
    }
    $yaml = Get-Content -LiteralPath $overlay
    $structure = ($yaml -notmatch '^\s*#') -join [Environment]::NewLine
    if ((Get-Content -LiteralPath $PSCommandPath -Raw) -match '\bdown\s+.*(-v\b|--volumes)|\bvolume\s+(rm|prune)\b') {
        throw 'Unsafe volume operation.'
    }
    $sample = Get-Content -LiteralPath $template
    $local = $sample
    if (Test-Path -LiteralPath $envFile -PathType Leaf) { $local = Get-Content -LiteralPath $envFile }
    if ($sample -cnotcontains "FUTURE_AGI_VERSION=$($lock.tag)" -or
        $local -cnotcontains "FUTURE_AGI_VERSION=$($lock.tag)") { throw 'Version mismatch.' }
    if ($structure -notmatch '(?m)^  app:\r?\n    env_file: !override \[\]\r?\n    ports: !override\r?\n' -or
        @($yaml -match '^\s*ports:').Count -ne 3 -or @($yaml -match '^\s*-').Count -ne 6) {
        throw 'Unexpected ports.'
    }
    foreach ($db in @('postgres','clickhouse')) {
        if ($structure -notmatch "(?m)^  ${db}:\r?\n    ports: !override \[\]\r?$") { throw 'Database ports.' }
    }
    $ports = @{}
    $i = 0
    foreach ($key in $defaults.Keys) {
        $default = $defaults[$key]
        $target = $targets[$i]
        $i++
        $rule = '      - "127.0.0.1:' + '$' + '{' + $key + ':-' + $default + '}:' + $target + '"'
        if ($lock.ports."$default" -ne $target -or $yaml -cnotcontains $rule -or
            $sample -cnotcontains "$key=$default") { throw 'Port mismatch.' }
        $entries = @($local -cmatch "^$key=")
        if ($entries.Count -ne 1 -or $entries[0] -notmatch '=(\d{1,5})$') { throw 'Invalid port.' }
        $port = [int]$Matches[1]
        if ($port -lt 1 -or $port -gt 65535 -or $lock.forbidden_host_ports -contains $port -or
            $ports.ContainsValue($port)) { throw 'Unsafe port.' }
        $ports["$target"] = $port
    }
    foreach ($key in $secrets) {
        if ($sample -cnotcontains "$key=") { throw 'Missing secret slot.' }
    }
    $phase = 'inspect local TCP listeners'
    $listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    $busy = @($listeners | Where-Object { $ports.ContainsValue($_.Port) } |
        Select-Object -ExpandProperty Port -Unique)
    if ($busy.Count) {
        Write-Warning ("Ports already listening - " + ($busy -join ', '))
        if (-not $ValidateOnly) { throw 'Ports occupied.' }
    }
    if ($ValidateOnly) {
        Write-Output 'Validated lock, loopback bindings, env template and allowed operations (config, pull, up).'
        exit 0
    }

    $phase = 'check upstream Compose path and SHA256'
    if (-not $UpstreamCompose) { $UpstreamCompose = Join-Path $PSScriptRoot "upstream\$($lock.compose_file)" }
    $UpstreamCompose = (Resolve-Path -LiteralPath $UpstreamCompose).Path
    $source = [IO.File]::ReadAllText($UpstreamCompose).Replace("`r`n", "`n")
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($source))) }
    finally { $sha.Dispose() }
    if ($hash.Replace('-', '') -ne $lock.compose_sha256) { throw 'Compose hash mismatch.' }
    $phase = 'check Docker engine and RAM (4096 MiB minimum)'
    $memory = & docker info --format '{{.MemTotal}}' 2>$null
    if ($LASTEXITCODE -ne 0 -or [long]$memory -lt $lock.min_docker_memory_mib * 1MB) { throw 'Docker RAM.' }

    $phase = 'prepare dedicated local secrets'
    $changed = $false
    foreach ($key in $secrets) {
        $entries = @($local -cmatch "^$key=")
        if ($entries.Count -gt 1) { throw 'Duplicate secret.' }
        if (-not $entries.Count -or $entries[0] -eq "$key=") {
            $local = @($local -cnotmatch "^$key=") + "$key=$(New-LocalSecret $key)"
            $changed = $true
        }
    }
    if ($changed) {
        [IO.File]::WriteAllLines($envFile, [string[]]$local, (New-Object Text.UTF8Encoding($false)))
    }
    # Process variables take precedence over --env-file. Isolate the upstream inputs.
    foreach ($match in [regex]::Matches($source, '[$]\{([A-Za-z_][A-Za-z_0-9]*)')) {
        $key = $match.Groups[1].Value
        $value = [Environment]::GetEnvironmentVariable($key)
        if ($null -ne $value) {
            $saved[$key] = $value
            [Environment]::SetEnvironmentVariable($key, $null)
        }
    }
    $phase = 'check merged Compose services and published ports'
    $config = Invoke-Stack config
    if (@($config.services.PSObject.Properties).Count -ne 3) { throw 'Unexpected services.' }
    foreach ($service in $services) {
        $item = $config.services.$service
        if ($item.image -ne $lock.images.$service.name -or ($service -ne 'app' -and $item.ports)) {
            throw 'Unexpected image or port.'
        }
    }
    $remaining = $ports.Clone()
    foreach ($binding in $config.services.app.ports) {
        $target = [string]$binding.target
        if ($binding.host_ip -ne '127.0.0.1' -or -not $remaining.ContainsKey($target) -or
            [int]$binding.published -ne $remaining[$target]) { throw 'Binding mismatch.' }
        $remaining.Remove($target)
    }
    if ($remaining.Count) { throw 'Missing ports.' }
    if ($Pull) { $phase = 'pull images'; Invoke-Stack pull }
    foreach ($service in $services) {
        $image = $lock.images.$service
        if ($image.digest) {
            $phase = "verify $service image digest"
            $refs = & docker image inspect --format '{{json .RepoDigests}}' $image.name 2>$null
            if ($LASTEXITCODE -ne 0 -or $refs -notlike "*@$($image.digest)*") { throw 'Digest mismatch.' }
        }
    }
    $phase = 'start isolated Compose project'
    Invoke-Stack up
    $phase = 'wait for /health/ (check Docker status or increase HealthTimeoutSec)'
    $url = "http://127.0.0.1:$($ports['8000'])/health/"
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($timer.Elapsed.TotalSeconds -lt $HealthTimeoutSec) {
        try {
            $response = Invoke-WebRequest -Uri $url -UseBasicParsing -MaximumRedirection 0 -TimeoutSec 3
            if ($response.StatusCode -eq 200) { Write-Output "Ready at $url"; exit 0 }
        } catch { }
        Start-Sleep -Seconds 2
    }
    throw 'Health timeout.'
} catch {
    [Console]::Error.WriteLine("Future AGI failed to $phase. Volumes preserved.")
    exit 1
} finally {
    foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key]) }
}
