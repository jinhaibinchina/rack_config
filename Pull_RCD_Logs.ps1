<#
.SYNOPSIS
    Pull RCD log files from a Siemens S7-1500 Web server Filebrowser via HTTPS.

.DESCRIPTION
    Uses HTTPS Basic Auth to read the Filebrowser page, extracts RCD_*.txt names
    and their real href links from the HTML, downloads each to a date-stamped
    local folder, and skips files whose size is unchanged. No FTP required.

.PARAMETER PlcIp        PLC IP address
.PARAMETER Username     Web server user
.PARAMETER Password     Password
.PARAMETER LocalRoot    Local archive root
.PARAMETER RemoteDir    Directory on the memory card (usually UserFiles)
.PARAMETER UseHttps     Use HTTPS (default on)
.PARAMETER SkipCert     Skip certificate validation (self-signed cert)
.PARAMETER LogFile      Optional log file path

.EXAMPLE
    .\Pull_RCD_Logs.ps1 -PlcIp 192.168.1.100 -Username datalog -Password "xxx" -LocalRoot "D:\RCD_Archive" -SkipCert

.NOTES
    Prerequisite: Web server enabled on CPU, user granted read access to UserFiles,
    hardware config downloaded to CPU.
    Encoding: UTF-8 with BOM (required by Windows PowerShell 5.1 for non-ASCII).
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$PlcIp,
    [Parameter(Mandatory = $true)][string]$Username,
    [Parameter(Mandatory = $true)][string]$Password,
    [string]$LocalRoot = "C:\RCD_Archive",
    [string]$RemoteDir = "UserFiles",
    [switch]$UseHttps = $true,
    [switch]$SkipCert,
    [string]$LogFile = ""
)

$ErrorActionPreference = "Stop"

# ---- Self-signed cert handling ----
if ($SkipCert) {
    [System.Net.ServicePointManager]::ServerCertificateValidationCallback = { $true }
}
[System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12

# NOTE: must use $() around $scheme, otherwise PowerShell parses "$scheme:" as a scope qualifier
$scheme = if ($UseHttps) { "https" } else { "http" }
$baseUrl = "$($scheme)://$PlcIp"

# ---- Basic Auth header ----
$pair = "$($Username):$($Password)"
$encoded = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($pair))
$headers = @{
    "Authorization"   = "Basic $encoded"
    "Accept-Encoding" = "identity"
}

function Write-Log {
    param([string]$Msg, [string]$Level = "INFO")
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') [$Level] $Msg"
    Write-Host $line
    if ($LogFile -ne "") {
        Add-Content -Path $LogFile -Value $line -Encoding UTF8
    }
}

function Invoke-Web {
    param([string]$Url, [string]$OutFile = "")
    if ($OutFile -ne "") {
        Invoke-WebRequest -Uri $Url -Headers $headers -OutFile $OutFile -TimeoutSec 30 -UseBasicParsing
    } else {
        return (Invoke-WebRequest -Uri $Url -Headers $headers -TimeoutSec 30 -UseBasicParsing).Content
    }
}

# ---- Check whether downloaded bytes are actually a file, not an HTML error/login page ----
function Test-IsHtml {
    param([string]$Path)
    $fs = [System.IO.File]::OpenRead($Path)
    try {
        $buf = New-Object byte[] 256
        $n = $fs.Read($buf, 0, 256)
        $head = [Text.Encoding]::ASCII.GetString($buf, 0, $n).TrimStart()
        if ($head -match '^\<\!?DOCTYPE|^\<html|^\<HTML') { return $true }
        # RCD files are UTF-16LE (WString); a plain ASCII text page is also suspicious
        if ($head -notmatch '^\xFF\xFE') { return $true }
        return $false
    } finally {
        $fs.Close()
    }
}

# ============================================================
# Main
# ============================================================
Write-Log "===== 开始拉取 $baseUrl ====="

$today = Get-Date -Format "yyyy-MM-dd"
$destDir = Join-Path $LocalRoot $today
if (-not (Test-Path $destDir)) {
    New-Item -ItemType Directory -Path $destDir -Force | Out-Null
}

# ---- 1. Get Filebrowser page (try known path variants) ----
$listUrls = @(
    "$baseUrl/Filebrowser/Storage%20Card%20PLC/$RemoteDir/",
    "$baseUrl/Filebrowser/$RemoteDir/",
    "$baseUrl/$RemoteDir/"
)

$html = ""
foreach ($u in $listUrls) {
    try {
        $html = Invoke-Web -Url $u
        Write-Log "目录列表获取成功: $u"
        break
    } catch {
        Write-Log "尝试失败 $u : $($_.Exception.Message)" "WARN"
    }
}

if ($html -eq "") {
    Write-Log "无法访问 Filebrowser，请检查：1)Web服务器是否启用 2)用户名密码 3)-SkipCert参数 4)防火墙" "ERROR"
    exit 1
}

# ---- 2. Extract RCD file names AND their real href links ----
# Match anchors whose link or text contains RCD_*.txt
$pattern = '(?is)<a[^>]*href\s*=\s*["'']([^"'']+)["''][^>]*>([^<]*RCD_[^<]*\.txt[^<]*)</a>'
$reMatches = [regex]::Matches($html, $pattern)

$files = @()
foreach ($m in $reMatches) {
    $href = $m.Groups[1].Value
    $nameMatch = [regex]::Match($m.Groups[2].Value, '(?i)(RCD_[^<>"''\s/\\]+?\.txt)')
    if (-not $nameMatch.Success) { continue }
    $name = $nameMatch.Groups[1].Value

    # Resolve relative href against the page URL
    $link = ""
    if ($href -match '^https?://') {
        $link = $href
    } elseif ($href -match '^/') {
        $link = "$baseUrl$href"
    } else {
        $link = "$baseUrl/$($href.TrimStart('./'))"
    }
    $files += [pscustomobject]@{ Name = $name; Url = $link }
}

# Fallback: names found in raw text, download via known templates
if ($files.Count -eq 0) {
    $nameMatches = [regex]::Matches($html, '(?i)(RCD_[^<>"''\s/\\]+?\.txt)')
    foreach ($nm in $nameMatches) {
        $name = $nm.Groups[1].Value
        $files += [pscustomobject]@{ Name = $name; Url = "" }
    }
}

if ($files.Count -eq 0) {
    Write-Log "目录里没找到 RCD_*.txt，检查 RemoteDir 参数" "WARN"
    exit 0
}
Write-Log "找到 $($files.Count) 个 RCD 文件"

$downloadTemplates = @(
    "$baseUrl/UserFiles/?Name={0}&Action=DOWNLOAD",
    "$baseUrl/Filebrowser/Storage%20Card%20PLC/$RemoteDir/{0}"
)

# ---- 3. Download each file ----
foreach ($f in $files) {
    $name = $f.Name
    $dest = Join-Path $destDir $name
    $tmp  = $dest + ".tmp"
    $ok = $false

    $urls = @()
    if ($f.Url -ne "") { $urls += $f.Url }
    foreach ($tpl in $downloadTemplates) {
        $urls += ($tpl -f [uri]::EscapeDataString($name))
    }

    foreach ($url in $urls) {
        try {
            if (Test-Path $tmp) { Remove-Item $tmp -Force }
            Invoke-Web -Url $url -OutFile $tmp
            if (Test-IsHtml -Path $tmp) {
                Write-Log "响应是 HTML 页面（登录/错误页）: $url" "WARN"
                continue
            }
            $ok = $true
            break
        } catch {
            Write-Log "下载失败 $url : $($_.Exception.Message)" "WARN"
        }
    }
    if (-not $ok) {
        Write-Log "文件 $name 所有下载方式均失败" "ERROR"
        if (Test-Path $tmp) { Remove-Item $tmp -Force }
        continue
    }

    $tmpLen = (Get-Item $tmp).Length
    if (Test-Path $dest) {
        if ((Get-Item $dest).Length -eq $tmpLen) {
            Remove-Item $tmp -Force
            Write-Log "$name 大小未变($tmpLen B)，跳过"
            continue
        }
        Remove-Item $dest -Force
    }
    Move-Item $tmp $dest -Force
    Write-Log "$name 已更新 ($tmpLen B) -> $dest"
}

Write-Log "===== 完成，归档目录: $destDir ====="
