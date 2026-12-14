$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    if (Test-Path -LiteralPath '.env.langfuse') {
        throw '.env.langfuse уже существует. Текущие ключи сохранены.'
    }
    function New-LocalSecret {
        $secretBytes = New-Object byte[] 32
        $secretRng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        try {
            $secretRng.GetBytes($secretBytes)
            return [BitConverter]::ToString($secretBytes).Replace('-', '').ToLowerInvariant()
        } finally {
            $secretRng.Dispose()
        }
    }

    $envLines = @(
        "LANGFUSE_DB_PASSWORD=$(New-LocalSecret)"
        "LANGFUSE_CLICKHOUSE_PASSWORD=$(New-LocalSecret)"
        "LANGFUSE_REDIS_PASSWORD=$(New-LocalSecret)"
        "LANGFUSE_S3_PASSWORD=$(New-LocalSecret)"
        "LANGFUSE_WEB_SECRET=$(New-LocalSecret)"
        "LANGFUSE_SALT=$(New-LocalSecret)"
        "LANGFUSE_ENCRYPTION_KEY=$(New-LocalSecret)"
        "LANGFUSE_INIT_USER_EMAIL=instructor@example.com"
        "LANGFUSE_INIT_USER_PASSWORD=$(New-LocalSecret)"
        "LANGFUSE_PUBLIC_KEY=pk-lf-$(New-LocalSecret)"
        "LANGFUSE_SECRET_KEY=sk-lf-$(New-LocalSecret)"
    )
    Set-Content -LiteralPath '.env.langfuse' -Value $envLines -Encoding ASCII
    Write-Output 'Создан .env.langfuse.'
} finally {
    Pop-Location
}
