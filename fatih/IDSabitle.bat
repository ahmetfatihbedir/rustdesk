@echo off
setlocal
title FatihDestek ID Sabitleme
set "FD_SELF=%~f0"
set "FD_DIR=%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "[Console]::OutputEncoding=[Text.Encoding]::UTF8;$t=[IO.File]::ReadAllText($env:FD_SELF,[Text.Encoding]::UTF8);& ([ScriptBlock]::Create($t.Substring($t.IndexOf('#PS'+'BASLA'))))"
exit /b
#PSBASLA
$ErrorActionPreference = 'Stop'
$yol = 'HKLM:\SOFTWARE\FatihBilgisayar\FatihDestek'
$regYol = 'HKLM\SOFTWARE\FatihBilgisayar\FatihDestek'

$k = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $k.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    try { Start-Process -FilePath $env:FD_SELF -Verb RunAs } catch { Write-Host 'Yönetici izni verilmedi.' -ForegroundColor Red; Start-Sleep 3 }
    return
}

function SabitId { try { (Get-ItemProperty $yol -Name SabitId).SabitId } catch { $null } }
function ServisYenile {
    $s = Get-Service FatihDestek -ErrorAction SilentlyContinue
    if ($s) { Restart-Service FatihDestek -Force }
}
function Sabitle {
    $exe = Join-Path $env:ProgramFiles 'FatihDestek\FatihDestek.exe'
    if (-not (Test-Path -LiteralPath $exe)) { throw 'FatihDestek bu bilgisayarda kurulu değil. Önce kurun.' }
    if ((Get-Service FatihDestek -ErrorAction SilentlyContinue).Status -ne 'Running') { throw 'FatihDestek servisi çalışmıyor. Programı açıp servisi başlatın.' }
    $id = ((& $exe --get-id | Out-String) -replace '\s', '')
    if ($id -notmatch '^[A-Za-z0-9_-]{6,16}$') { throw "ID okunamadı: $id" }
    Write-Host "`nBu bilgisayarın ID'si: $id" -ForegroundColor Yellow
    if ((Read-Host 'FatihDestek penceresindeki ID ile aynı mı? Aynıysa E yazın') -notmatch '^[Ee]$') { Write-Host 'Vazgeçildi.'; return }
    $uuid = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Cryptography' -Name MachineGuid).MachineGuid
    if (-not (Test-Path $yol)) { [void](New-Item $yol -Force) }
    Set-ItemProperty $yol SabitUuid $uuid -Type String
    Set-ItemProperty $yol SabitId $id -Type String
    $yedek = Join-Path $env:FD_DIR "FatihDestek-ID-$id.reg"
    & reg.exe export $regYol $yedek /y | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'ID sabitlendi ama yedek dosyası yazılamadı.' }
    ServisYenile
    Write-Host "Tamam, ID sabitlendi: $id" -ForegroundColor Green
    Write-Host "Yedek: $yedek"
    Write-Host 'Yedeği USB''de saklayın, format sonrası aynı ID için gerekir.'
}
function Yukle {
    $y = @(Get-ChildItem -LiteralPath $env:FD_DIR -Filter 'FatihDestek-ID-*.reg')
    if ($y.Count -ne 1) { throw "Bu klasörde tam bir yedek dosyası olmalı, bulunan: $($y.Count)" }
    Write-Host "`nYedek: $($y[0].Name)"
    Write-Host 'Aynı yedeği iki bilgisayara yüklemeyin, ID çakışır.' -ForegroundColor Yellow
    if ((Read-Host 'Yüklensin mi? E/H') -notmatch '^[Ee]$') { return }
    & reg.exe import $y[0].FullName 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Yedek yüklenemedi.' }
    ServisYenile
    Write-Host "Tamam, ID: $(SabitId)" -ForegroundColor Green
}
function Kaldir {
    if (-not (SabitId)) { Write-Host 'Zaten sabit değil.'; return }
    Remove-ItemProperty $yol -Name SabitId, SabitUuid -ErrorAction SilentlyContinue
    ServisYenile
    Write-Host 'Sabitleme kaldırıldı.' -ForegroundColor Green
}

while ($true) {
    Write-Host "`n=== FatihDestek ID Sabitleme ===" -ForegroundColor Yellow
    Write-Host 'Fatih Bilgisayar ve Güvenlik Sistemleri - 0507 144 5656'
    $s = SabitId
    Write-Host ("Durum: " + $(if ($s) { "SABİT ($s)" } else { 'sabit değil' }))
    Write-Host "`n1 - ID'yi sabitle`n2 - Format sonrası yedekten geri yükle`n3 - Sabitlemeyi kaldır`n0 - Çık"
    $c = Read-Host 'Seçim'
    try { switch ($c) { '1' { Sabitle } '2' { Yukle } '3' { Kaldir } '0' { return } } }
    catch { Write-Host $_.Exception.Message -ForegroundColor Red }
}
