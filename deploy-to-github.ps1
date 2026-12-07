# deploy-to-github.ps1
# Скрипт для загрузки проекта XIVIVERITY на GitHub
# Запуск: в PowerShell из папки C:\Users\A\gather выполните .\deploy-to-github.ps1

$ErrorActionPreference = "Stop"

$folder = "C:\Users\A\gather"
$repoName = "xiviverity-server"

Write-Host "=== Проверка Git ===" -ForegroundColor Cyan
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host "Git не установлен. Установите с https://git-scm.com/download/win" -ForegroundColor Red
    exit 1
}
Write-Host "Git найден" -ForegroundColor Green

Write-Host "=== Переход в папку проекта ===" -ForegroundColor Cyan
Set-Location $folder

Write-Host "=== Инициализация git ===" -ForegroundColor Cyan
git init
git config user.name "XIVIVERITY Deploy"
git config user.email "deploy@xiviverity.local"
git add .
git commit -m "Initial commit: XIVIVERITY server" 2>$null

if ($LASTEXITCODE -ne 0) {
    Write-Host "Коммит уже был сделан или ничего не изменилось" -ForegroundColor Yellow
}

Write-Host "=== Введите ваш логин GitHub ===" -ForegroundColor Cyan
$githubUser = Read-Host "Логин"

Write-Host "=== Введите ваш Personal Access Token ===" -ForegroundColor Cyan
$githubToken = Read-Host "Токен" -AsSecureString
$plainToken = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto([System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($githubToken))

# Собираем URL через конкатенацию, чтобы избежать ошибок с двоеточием в PowerShell
$remoteUrl = "https://" + $githubUser + ":" + $plainToken + "@github.com/" + $githubUser + "/" + $repoName + ".git"

Write-Host "=== Привязка репозитория ===" -ForegroundColor Cyan
# Удаляем старый origin, если он есть (не останавливаем скрипт если нет)
try {
    git remote remove origin -ErrorAction SilentlyContinue
} catch {}
git remote add origin $remoteUrl
git branch -M main

Write-Host "=== Загрузка на GitHub ===" -ForegroundColor Cyan
git push -u origin main

if ($LASTEXITCODE -eq 0) {
    Write-Host "УСПЕХ! Код загружен на https://github.com/$githubUser/$repoName" -ForegroundColor Green
    Write-Host "Теперь подключите этот репозиторий на https://render.com" -ForegroundColor Cyan
} else {
    Write-Host "Ошибка при загрузке. Проверьте логин и токен." -ForegroundColor Red
}