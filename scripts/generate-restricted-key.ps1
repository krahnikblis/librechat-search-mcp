[CmdletBinding()]
param(
    [Alias('o')]
    [string] $Output,

    [switch] $Force
)

$ErrorActionPreference = 'Stop'

# This script is intended to be called from the LibreChat directory.
$WorkingDirectory = (Get-Location).Path
$EnvFile = Join-Path $WorkingDirectory '.env'

$MeiliContainer = if ($env:MEILI_CONTAINER) {
    $env:MEILI_CONTAINER
}
else {
    'chat-meilisearch'
}

$MessagesIndex = if ($env:MEILI_MESSAGES_INDEX) {
    $env:MEILI_MESSAGES_INDEX
}
else {
    'messages'
}

$ConvosIndex = if ($env:MEILI_CONVOS_INDEX) {
    $env:MEILI_CONVOS_INDEX
}
else {
    'convos'
}

function Fail {
    param(
        [Parameter(Mandatory)]
        [string] $Message
    )

    Write-Error $Message
    exit 1
}

function Write-Info {
    param(
        [Parameter(Mandatory)]
        [string] $Message
    )

    Write-Host "[info] $Message" -ForegroundColor Cyan
}

function Write-WarningMessage {
    param(
        [Parameter(Mandatory)]
        [string] $Message
    )

    Write-Host "[warning] $Message" -ForegroundColor Yellow
}

function Get-Sha256Fingerprint {
    param(
        [Parameter(Mandatory)]
        [AllowEmptyString()]
        [string] $Value
    )

    $sha = [Security.Cryptography.SHA256]::Create()

    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($Value)
        $hash = $sha.ComputeHash($bytes)

        return ([BitConverter]::ToString($hash) -replace '-', '').ToLowerInvariant()
    }
    finally {
        $sha.Dispose()
    }
}

function Get-DotEnvValue {
    param(
        [Parameter(Mandatory)]
        [string] $Path,

        [Parameter(Mandatory)]
        [string] $Name
    )

    $resolvedPath = (Resolve-Path -LiteralPath $Path).Path
    $lineNumber = 0

    foreach ($rawLine in [IO.File]::ReadLines($resolvedPath)) {
        $lineNumber++
        $line = $rawLine.Trim()

        # Remove a UTF-8 BOM if it occurs on the first line.
        if ($lineNumber -eq 1) {
            $line = $line.TrimStart([char]0xFEFF)
        }

        if ([string]::IsNullOrWhiteSpace($line)) {
            continue
        }

        if ($line.StartsWith('#')) {
            continue
        }

        # Permit optional "export NAME=value".
        if ($line.StartsWith('export ')) {
            $line = $line.Substring(7).TrimStart()
        }

        $equalsPosition = $line.IndexOf('=')

        if ($equalsPosition -lt 1) {
            continue
        }

        $key = $line.Substring(0, $equalsPosition).Trim()

        if ($key -cne $Name) {
            continue
        }

        # Everything after the first "=" is the value. This preserves any
        # additional "=" characters in the value.
        $value = $line.Substring($equalsPosition + 1).Trim()

        # Strip matching surrounding quotes.
        if ($value.Length -ge 2) {
            $doubleQuoted =
                $value.StartsWith('"') -and $value.EndsWith('"')

            $singleQuoted =
                $value.StartsWith("'") -and $value.EndsWith("'")

            if ($doubleQuoted -or $singleQuoted) {
                $value = $value.Substring(1, $value.Length - 2)
            }
            else {
                # A likely accidental trailing inline comment.
                $commentMatch = [regex]::Match($value, '\s+#')

                if ($commentMatch.Success) {
                    Write-WarningMessage `
                        "$Name in $Path appears to contain an inline comment. " +
                        'Inline comments are not removed automatically because they may be part of a secret.'
                }
            }
        }

        return [pscustomobject]@{
            Value      = $value
            LineNumber = $lineNumber
        }
    }

    return $null
}

function Invoke-Docker {
    param(
        [Parameter(Mandatory)]
        [string[]] $Arguments,

        [switch] $AllowFailure
    )

    $result = & docker @Arguments 2>&1
    $exitCode = $LASTEXITCODE
    $text = ($result | Out-String).Trim()

    if ($exitCode -ne 0 -and -not $AllowFailure) {
        Fail "docker command failed with exit code $exitCode.`n$text"
    }

    return [pscustomobject]@{
        ExitCode = $exitCode
        Output   = $text
    }
}

function Invoke-MeiliRequest {
    param(
        [Parameter(Mandatory)]
        [ValidateSet('GET', 'POST', 'DELETE')]
        [string] $Method,

        [Parameter(Mandatory)]
        [string] $Path,

        [string] $ApiKey,

        [string] $Body
    )

    $url = "$MeiliHost$Path"

    $dockerArguments = @(
        'exec',
        $MeiliContainer,
        'curl',
        '-sS',
        '-X', $Method,
        '-H', "Authorization: Bearer $ApiKey",
        '-H', 'Accept: application/json',
        '-w', '__HTTP_STATUS__:%{http_code}'
    )

    if (-not [string]::IsNullOrEmpty($Body)) {
        $dockerArguments += @(
            '-H', 'Content-Type: application/json',
            '--data-raw', $Body
        )
    }

    $dockerArguments += $url

    $result = & docker @dockerArguments 2>&1
    $exitCode = $LASTEXITCODE
    $text = ($result | Out-String).Trim()

    $statusMatch = [regex]::Match(
        $text,
        '__HTTP_STATUS__:(\d{3})\s*$'
    )

    if ($statusMatch.Success) {
        $status = $statusMatch.Groups[1].Value
        $bodyText = $text.Substring(
            0,
            $statusMatch.Index
        ).Trim()
    }
    else {
        $status = $null
        $bodyText = $text
    }

    return [pscustomobject]@{
        ExitCode  = $exitCode
        Status    = $status
        Body      = $bodyText
        CurlError = if ($exitCode -ne 0) { $text } else { '' }
    }
}

function Test-ReadOnlyEndpoint {
    param(
        [Parameter(Mandatory)]
        [string] $Path,

        [Parameter(Mandatory)]
        [string] $ApiKey,

        [Parameter(Mandatory)]
        [AllowEmptyCollection()]
        [System.Collections.Generic.List[string]] $Failures
    )

    $response = Invoke-MeiliRequest `
        -Method GET `
        -Path $Path `
        -ApiKey $ApiKey

    if ($response.Status -eq '200') {
        Write-Host "  PASS  $Path -> HTTP 200" -ForegroundColor Green
        return $true
    }

    Write-Host "  FAIL  $Path -> HTTP $($response.Status)" -ForegroundColor Red

    if ($response.Body) {
        Write-Host "        $($response.Body)" -ForegroundColor Red
    }

    if ($response.CurlError) {
        Write-Host "        curl: $($response.CurlError)" -ForegroundColor Red
    }

    [void] $Failures.Add(
        "$Path returned HTTP $($response.Status)"
    )

    return $false
}

# ---------------------------------------------------------------------------
# Initial validation
# ---------------------------------------------------------------------------

Write-Info "Working directory: $WorkingDirectory"
Write-Info "Environment file: $EnvFile"
Write-Info "Meilisearch container: $MeiliContainer"
Write-Info "Messages index: $MessagesIndex"
Write-Info "Conversations index: $ConvosIndex"

if (-not (Test-Path -LiteralPath $EnvFile -PathType Leaf)) {
    Fail @"
Could not find LibreChat's .env file.

Expected:
  $EnvFile

Run this script from the LibreChat directory, for example:
  cd C:\path\to\LibreChat
  powershell.exe -ExecutionPolicy Bypass -File .\librechat-search-mcp\scripts\generate-restricted-key.ps1
"@
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Fail 'The docker command was not found in PATH.'
}

if ([string]::IsNullOrWhiteSpace($MessagesIndex)) {
    Fail 'The messages index name is empty.'
}

if ([string]::IsNullOrWhiteSpace($ConvosIndex)) {
    Fail 'The conversations index name is empty.'
}

# Validate output path before creating a Meilisearch key. This prevents an
# already-existing output file from causing an orphaned newly-created key.
if (-not [string]::IsNullOrWhiteSpace($Output)) {
    $outputLeaf = [IO.Path]::GetFileName($Output)

    if (
        $outputLeaf -eq '.env' -or
        $outputLeaf.StartsWith('.env.')
    ) {
        Fail "Refusing to write the primary .env or an environment override file: $Output"
    }

    if (
        (Test-Path -LiteralPath $Output) -and
        -not $Force
    ) {
        Fail @"
Refusing to overwrite an existing output file:
  $Output

Use -Force only if you intentionally want to replace it.
No Meilisearch key was created.
"@
    }
}

# ---------------------------------------------------------------------------
# Read and inspect .env
# ---------------------------------------------------------------------------

$hostEntry = Get-DotEnvValue -Path $EnvFile -Name 'MEILI_HOST'
$masterEntry = Get-DotEnvValue -Path $EnvFile -Name 'MEILI_MASTER_KEY'

if ($null -eq $hostEntry) {
    Fail "MEILI_HOST was not found in $EnvFile."
}

if ($null -eq $masterEntry) {
    Fail "MEILI_MASTER_KEY was not found in $EnvFile."
}

$MeiliHost = $hostEntry.Value.Trim().TrimEnd('/')

# MEILI_HOST may be configured as 0.0.0.0 for Meilisearch to bind all
# interfaces. That is valid as a server bind address but not as a client
# destination. Since all requests in this script run inside the Meilisearch
# container, use loopback.
if ($MeiliHost -match '^https?://0\.0\.0\.0(?=[:/]|$)') {
    $MeiliHost = $MeiliHost -replace '^https?://0\.0\.0\.0', 'http://127.0.0.1'
    Write-WarningMessage `
        'MEILI_HOST used 0.0.0.0; using http://127.0.0.1:7700 for in-container API requests.'
}
$MasterKey = $masterEntry.Value

if ([string]::IsNullOrWhiteSpace($MeiliHost)) {
    Fail "MEILI_HOST was found in $EnvFile but its value is empty."
}

if ([string]::IsNullOrWhiteSpace($MasterKey)) {
    Fail "MEILI_MASTER_KEY was found in $EnvFile but its value is empty."
}

if ($MeiliHost -notmatch '^https?://') {
    Write-WarningMessage `
        "MEILI_HOST does not appear to start with http:// or https://: $MeiliHost"
}

Write-Info `
    "MEILI_HOST found on .env line $($hostEntry.LineNumber): $($hostEntry.Value)"

Write-Info `
    "API URL used inside $MeiliContainer`: $MeiliHost"
Write-Info "MEILI_MASTER_KEY found on .env line $($masterEntry.LineNumber)."
Write-Info "MEILI_MASTER_KEY length: $($MasterKey.Length)"
Write-Info "MEILI_MASTER_KEY SHA-256: $(Get-Sha256Fingerprint $MasterKey)"

if ($MasterKey.Contains('=')) {
    Write-Info `
        'MEILI_MASTER_KEY contains "="; the parser preserved characters after the first "=".'
}

# ---------------------------------------------------------------------------
# Validate Docker/container state
# ---------------------------------------------------------------------------

$inspect = Invoke-Docker `
    -Arguments @('inspect', $MeiliContainer) `
    -AllowFailure

if ($inspect.ExitCode -ne 0) {
    Fail @"
The Meilisearch container was not found:
  $MeiliContainer

Check the running container name with:
  docker ps --format "{{.Names}}"
"@
}

$running = Invoke-Docker `
    -Arguments @(
        'inspect',
        '-f',
        '{{.State.Running}}',
        $MeiliContainer
    )

if ($running.Output -ne 'true') {
    Fail "The Meilisearch container exists but is not running: $MeiliContainer"
}

Write-Info "Testing Meilisearch connectivity from inside the container."

$containerHealthScript = @'
curl -sS -o /dev/null -w "%{http_code}" "$MEILI_TEST_HOST/health"
'@

$health = Invoke-Docker `
    -Arguments @(
        'exec',
        '-e', "MEILI_TEST_HOST=$MeiliHost",
        $MeiliContainer,
        'sh',
        '-c',
        $containerHealthScript
    ) `
    -AllowFailure

if ($health.ExitCode -ne 0) {
    Fail @"
Could not run curl inside $MeiliContainer.

Docker output:
$($health.Output)

The Meilisearch image must contain curl, or the script must be adapted to use a temporary curl container.
"@
}

$healthStatus = $health.Output.Trim()

if ($healthStatus -ne '200') {
    Fail @"
Meilisearch health check failed.

URL tested:
  $MeiliHost/health

HTTP status:
  $healthStatus

This usually means MEILI_HOST is wrong or Meilisearch is not ready.
"@
}

Write-Host '  PASS  /health -> HTTP 200' -ForegroundColor Green

# ---------------------------------------------------------------------------
# Verify that the .env master key is accepted
# ---------------------------------------------------------------------------

Write-Info 'Testing the MEILI_MASTER_KEY read from .env.'

$envMasterTest = Invoke-MeiliRequest `
    -Method GET `
    -Path '/version' `
    -ApiKey $MasterKey

if ($envMasterTest.Status -ne '200') {
    Fail @"
The MEILI_MASTER_KEY read from .env was rejected by Meilisearch.

HTTP status: $($envMasterTest.Status)
.env file: $EnvFile
.env line: $($masterEntry.LineNumber)
Key length: $($MasterKey.Length)
Key SHA-256: $(Get-Sha256Fingerprint $MasterKey)

Response:
$($envMasterTest.Body)

Possible causes:
- the .env value is not the key used by the running Meilisearch data;
- the value contains accidental whitespace or an inline comment;
- MEILI_HOST points to a different Meilisearch instance;
- the running container was not recreated after its configuration changed;
- the container is using an existing data volume initialized with another key.
"@
}

Write-Host '  PASS  .env master key accepted by /version' -ForegroundColor Green

# ---------------------------------------------------------------------------
# Create restricted key
# ---------------------------------------------------------------------------

$payloadObject = [ordered]@{
    description = 'LibreChat MCP search and read-only diagnostics'
    actions = @(
        'search'
        'stats.get'
        'metrics.get'
        'indexes.get'
        'settings.get'
        'version'
    )
    indexes = @(
        $MessagesIndex
        $ConvosIndex
    )
    expiresAt = $null
}

$payload = $payloadObject | ConvertTo-Json -Compress

Write-Info "Key contract payload: $payload"
Write-Info "Creating restricted key in $MeiliContainer."

$payloadFile = Join-Path $env:TEMP (
    "meilisearch-key-payload-$([Guid]::NewGuid().ToString('N')).json"
)

$containerPayloadFile = "/tmp/meilisearch-key-payload-$([Guid]::NewGuid().ToString('N')).json"

try {
    # Write the JSON locally using UTF-8 without a BOM.
    [IO.File]::WriteAllText(
        $payloadFile,
        $payload,
        [Text.UTF8Encoding]::new($false)
    )

    $copyResult = & docker cp `
        $payloadFile `
        "${MeiliContainer}:$containerPayloadFile" `
        2>&1

    if ($LASTEXITCODE -ne 0) {
        Fail @"
Could not copy the key-creation payload into the Meilisearch container.

Docker output:
$($copyResult | Out-String)
"@
    }

    # Invoke curl directly. There is no sh -c and no multiline shell script.
    $createArguments = @(
        'exec',
        $MeiliContainer,
        'curl',
        '-sS',
        '-X', 'POST',
        '-H', "Authorization: Bearer $MasterKey",
        '-H', 'Content-Type: application/json',
        '--data-binary', "@$containerPayloadFile",
        '-w', "`n__HTTP_STATUS__:%{http_code}",
        "$MeiliHost/keys"
    )

    $createOutput = & docker @createArguments 2>&1
    $createExitCode = $LASTEXITCODE
    $createText = ($createOutput | Out-String).Trim()

    $statusMatch = [regex]::Match(
        $createText,
        '(?m)__HTTP_STATUS__:(\d{3})\s*$'
    )

    if (-not $statusMatch.Success) {
        Fail @"
The key-creation request did not return an HTTP status.

Docker/curl exit code: $createExitCode
Output:
$createText
"@
    }

    $createStatus = $statusMatch.Groups[1].Value
    $createBody = $createText.Substring(
        0,
        $statusMatch.Index
    ).Trim()

    if ($createExitCode -ne 0 -or $createStatus -notin @('200', '201')) {
        Fail @"
Meilisearch rejected restricted-key creation.

HTTP status: $createStatus
Response:
$createBody
"@
    }

    try {
        $createdResponse = $createBody | ConvertFrom-Json
        $createdKey = $createdResponse.key
    }
    catch {
        Fail @"
Meilisearch returned a successful status, but the response was not valid JSON.

Response:
$createBody
"@
    }

    if ([string]::IsNullOrWhiteSpace($createdKey)) {
        Fail "Meilisearch's successful response did not contain a key."
    }

    Write-Info 'Restricted key created successfully.'
    Write-Info "Generated key length: $($createdKey.Length)"
}
finally {
    if (Test-Path -LiteralPath $payloadFile) {
        Remove-Item -LiteralPath $payloadFile -Force -ErrorAction SilentlyContinue
    }

    # Remove the temporary payload from the container. Failure here should not
    # hide a successful key-generation result.
    & docker exec `
        $MeiliContainer `
        rm -f $containerPayloadFile `
        *> $null
}

# ---------------------------------------------------------------------------
# Validate restricted key
# ---------------------------------------------------------------------------

Write-Info 'Validating read-only key contract.'

$paths = @(
    '/health'
    '/version'
    '/stats'
    '/metrics'
    '/indexes'
    "/indexes/$MessagesIndex/settings"
    "/indexes/$ConvosIndex/settings"
)

# simply prints failures without erroring the script:
$validationFailures = New-Object System.Collections.Generic.List[string]

foreach ($path in $paths) {
    [void] (Test-ReadOnlyEndpoint `
        -Path $path `
        -ApiKey $createdKey `
        -Failures $validationFailures)
}

Write-Info 'Testing that document deletion is rejected.'

$deletePath = "/indexes/$MessagesIndex/documents/__mcp_read_only_probe__"

$deleteResponse = Invoke-MeiliRequest `
    -Method DELETE `
    -Path $deletePath `
    -ApiKey $createdKey

if ($deleteResponse.ExitCode -ne 0) {
    Write-Host `
        "  FAIL  DELETE $deletePath -> curl/docker failure" `
        -ForegroundColor Red

    if ($deleteResponse.CurlError) {
        Write-Host "        $($deleteResponse.CurlError)" -ForegroundColor Red
    }

    [void] $validationFailures.Add(
        'Delete probe could not be executed'
    )
}
elseif ($deleteResponse.Status -in @('401', '403')) {
    Write-Host `
        "  PASS  DELETE $deletePath -> HTTP $($deleteResponse.Status)" `
        -ForegroundColor Green
}
else {
    Write-Host `
        "  FAIL  DELETE $deletePath -> HTTP $($deleteResponse.Status)" `
        -ForegroundColor Red

    if ($deleteResponse.Body) {
        Write-Host "        $($deleteResponse.Body)" -ForegroundColor Red
    }

    [void] $validationFailures.Add(
        "Delete probe was not rejected: HTTP $($deleteResponse.Status)"
    )
}

if ($validationFailures.Count -gt 0) {
    Write-Host ''
    Write-Host 'Restricted key was created, but one or more validation checks failed:' `
        -ForegroundColor Red

    foreach ($failure in $validationFailures) {
        Write-Host "  - $failure" -ForegroundColor Red
    }

    Write-Host ''
    Write-Host `
        'The key will still be returned below. Do not deploy it until the failures are understood.' `
        -ForegroundColor Yellow
}
else {
    Write-Host ''
    Write-Host 'Restricted key validation succeeded.' -ForegroundColor Green
}

# ---------------------------------------------------------------------------
# Save or print the generated key
# ---------------------------------------------------------------------------

if ([string]::IsNullOrWhiteSpace($Output)) {
    # Secret goes to stdout only. Diagnostic messages were written with
    # Write-Host/Write-Error and do not contain the key.
    Write-Output $createdKey
    exit 0
}

if ($validationFailures.Count -gt 0) {
    Write-Host `
        'The key was written to the output file but one or more validation checks failed.' `
        -ForegroundColor Yellow

    # Write-Output $createdKey
    # exit 1
}

$parent = Split-Path -Parent $Output

if ($parent) {
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
}

$content = @(
    '# Local secret; do not commit.'
    "MEILI_MCP_KEY=$createdKey"
    ''
) -join "`r`n"

$temp = "$Output.tmp.$([Guid]::NewGuid().ToString('N'))"

try {
    [IO.File]::WriteAllText(
        $temp,
        $content,
        [Text.UTF8Encoding]::new($false)
    )

    if ($Force) {
        Move-Item -LiteralPath $temp -Destination $Output -Force
    }
    else {
        Move-Item -LiteralPath $temp -Destination $Output
    }
}
finally {
    if (Test-Path -LiteralPath $temp) {
        Remove-Item -LiteralPath $temp -Force
    }
}

# Restrict access to the current Windows user where icacls is available.
$icacls = Get-Command icacls.exe -ErrorAction SilentlyContinue

if ($null -ne $icacls) {
    & icacls.exe $Output /inheritance:r /grant:r "${env:USERNAME}:(R,W)" | Out-Null

    if ($LASTEXITCODE -ne 0) {
        Write-WarningMessage `
            "The key file was written, but icacls could not restrict its permissions: $Output"
    }
}

Write-Host "Wrote MEILI_MCP_KEY to $Output."