<#
.SYNOPSIS
    Assina um arquivo (Jarvis.exe ou o instalador) com assinatura digital Authenticode.

.DESCRIPTION
    Chamado pelo packaging\build.ps1 quando ha um certificado configurado. O certificado e a
    senha NUNCA ficam no repositorio: este script so le variaveis de ambiente.

    Escolha UMA das duas formas:

    1. JARVIS_SIGN_THUMBPRINT = impressao digital (SHA-1, 40 caracteres hexadecimais) de um
       certificado de assinatura de codigo que ja esta no repositorio de certificados do
       Windows (Cert:\CurrentUser\My ou Cert:\LocalMachine\My), inclusive os que ficam em token
       USB/HSM ou em servico em nuvem e aparecem ali. Usa o signtool.exe (Windows SDK) se ele
       existir; senao, o Set-AuthenticodeSignature do PowerShell.

    2. JARVIS_SIGN_CMD = comando completo do provedor, com {arquivo} no lugar do caminho.
       Exemplo (Azure Artifact Signing / signtool com plugin):
         signtool sign /fd SHA256 /tr <url> /td SHA256 /dlib <dll> /dmdf <json> {arquivo}

    Opcional: JARVIS_SIGN_TIMESTAMP = servidor de carimbo de tempo (padrao
    http://timestamp.digicert.com; vazio desliga). O carimbo mantem a assinatura valida
    depois que o certificado vence.

.PARAMETER Arquivo
    Caminho do arquivo a assinar.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Arquivo
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

function Falhar([string]$texto) {
    Write-Host "ERRO (assinatura): $texto" -ForegroundColor Red
    exit 1
}

if (-not (Test-Path -LiteralPath $Arquivo -PathType Leaf)) { Falhar "nao achei o arquivo $Arquivo." }
$Arquivo = (Resolve-Path -LiteralPath $Arquivo).Path

$comando = $env:JARVIS_SIGN_CMD
$digital = $env:JARVIS_SIGN_THUMBPRINT
$carimbo = if ($null -ne $env:JARVIS_SIGN_TIMESTAMP) { $env:JARVIS_SIGN_TIMESTAMP } else { "http://timestamp.digicert.com" }

if ($comando) {
    if ($comando -notmatch '\{arquivo\}') { Falhar "JARVIS_SIGN_CMD precisa conter {arquivo}." }
    $linha = $comando.Replace("{arquivo}", '"' + $Arquivo + '"')
    & cmd.exe /d /s /c "`"$linha`""
    if ($LASTEXITCODE -ne 0) { Falhar "o comando de assinatura terminou com codigo $LASTEXITCODE." }
}
elseif ($digital) {
    $digital = ($digital -replace '\s', '').ToUpper()
    if ($digital -notmatch '^[0-9A-F]{40}$') { Falhar "JARVIS_SIGN_THUMBPRINT deve ter 40 caracteres hexadecimais." }
    $cert = Get-ChildItem Cert:\CurrentUser\My, Cert:\LocalMachine\My -ErrorAction SilentlyContinue |
        Where-Object { $_.Thumbprint -eq $digital } | Select-Object -First 1
    if (-not $cert) { Falhar "certificado $digital nao encontrado em Cert:\CurrentUser\My nem Cert:\LocalMachine\My." }
    if (-not $cert.HasPrivateKey) { Falhar "o certificado nao tem chave privada acessivel (token/HSM conectado?)." }

    $signtool = Get-Command signtool.exe -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty Source
    if (-not $signtool) {
        $kits = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin"
        if (Test-Path $kits) {
            $signtool = Get-ChildItem $kits -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
                Where-Object { $_.FullName -match '\\x64\\' } |
                Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
        }
    }
    if ($signtool) {
        $args_ = @("sign", "/fd", "SHA256", "/sha1", $digital)
        if ($carimbo) { $args_ += @("/tr", $carimbo, "/td", "SHA256") }
        $args_ += $Arquivo
        & $signtool @args_
        if ($LASTEXITCODE -ne 0) { Falhar "o signtool terminou com codigo $LASTEXITCODE." }
    }
    else {
        $parametros = @{ FilePath = $Arquivo; Certificate = $cert; HashAlgorithm = "SHA256" }
        if ($carimbo) { $parametros["TimestampServer"] = $carimbo }
        $r = Set-AuthenticodeSignature @parametros
        if ($r.Status -in @("NotSigned", "HashMismatch", "Incompatible")) { Falhar "Set-AuthenticodeSignature: $($r.Status) $($r.StatusMessage)" }
    }
}
else {
    Falhar "defina JARVIS_SIGN_THUMBPRINT ou JARVIS_SIGN_CMD (veja a ajuda deste script)."
}

# Confere o resultado: tem de haver assinatura e o conteudo nao pode ter mudado depois dela.
$sig = Get-AuthenticodeSignature -LiteralPath $Arquivo
if (-not $sig.SignerCertificate -or $sig.Status -in @("NotSigned", "HashMismatch")) {
    Falhar "o arquivo ficou sem assinatura valida ($($sig.Status))."
}
$nota = if ($sig.Status -eq "Valid") { "valida" } else { "presente, mas nao confiavel neste computador ($($sig.Status))" }
Write-Host "    assinado por '$($sig.SignerCertificate.Subject)': assinatura $nota" -ForegroundColor Green
