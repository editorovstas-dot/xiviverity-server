# deploy-to-github.ps1
# Скрипт для загрузки проекта XIVIVERITY на GitHub
# Запуск: в PowerShell из папки C:\Users\A\gather выполните .\deploy-to-github.ps1

$ErrorActionPreference = "Continue"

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

# Проверяем, есть ли изменения для коммита
$status = git status --porcelain
if ($status) {
    git commit -m "Initial commit: XIVIVERITY server"
    Write-Host "Коммит создан" -ForegroundColor Green
} else {
    Write-Host "Нет изменений для коммита (уже закоммичено)" -ForegroundColor Yellow
}

Write-Host "=== Введите ваш логин GitHub ===" -ForegroundColor Cyan
$githubUser = Read-Host "Логин"

Write-Host "=== Введите ваш Personal Access Token ===" -ForegroundColor Cyan
$githubToken = Read-Host "Токен" -AsSecureString
$plainToken = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto([System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($githubToken))

# Проверяем, есть ли уже remote origin
$remotes = git remote
$hasOrigin = ($remotes -contains "origin")

if ($hasOrigin) {
    git remote set-url origin ("https://" + $githubUser + ":" + $plainToken + "@github.com/" + $githubUser + "/" + $repoName + ".git")
} else {
    git remote add origin ("https://" + $githubUser + ":" + $plainToken + "@github.com/" + $githubUser + "/" + $repoName + ".git")
}

Write-Host "=== Переключаем ветку на main ===" -ForegroundColor Cyan
git branch -M main

Write-Host "=== Загрузка на GitHub ===" -ForegroundColor Cyan
git push -u origin main

if ($LASTEXITCODE -eq 0) {
    Write-Host "УСПЕХ! Код загружен на https://github.com/$githubUser/$repoName" -ForegroundColor Green
    Write-Host "Теперь подключите этот репозиторий на https://render.com" -ForegroundColor Cyan
} else {
    Write-Host "Ошибка при загрузке. Проверьте логин и токен." -ForegroundColor Red
}