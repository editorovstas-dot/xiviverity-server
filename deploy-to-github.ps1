# deploy-to-github.ps1
# Prepare XIVIVERITY project for GitHub upload
# Run: .\deploy-to-github.ps1 from PowerShell in C:\Users\A\gather

$ErrorActionPreference = "Continue"
$folder = "C:\Users\A\gather"
$repoName = "xiviverity-server"
$githubUser = "editorovstas-dot"

Write-Host "=== Checking Git ===" -ForegroundColor Cyan
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host "Git not installed. Install from https://git-scm.com/download/win" -ForegroundColor Red
    exit 1
}
Write-Host "Git found" -ForegroundColor Green

Write-Host "=== Going to project folder ===" -ForegroundColor Cyan
Set-Location $folder

Write-Host "=== Configuring git ===" -ForegroundColor Cyan
git init
git config user.name "XIVIVERITY Deploy"
git config user.email "deploy@xiviverity.local"
git add .

$status = git status --porcelain
if ($status) {
    git commit -m "Initial commit: XIVIVERITY server"
    Write-Host "Commit created" -ForegroundColor Green
} else {
    Write-Host "No changes to commit (already committed)" -ForegroundColor Yellow
}

$remoteUrl = "https://github.com/" + $githubUser + "/" + $repoName + ".git"
$remotes = git remote
$hasOrigin = ($remotes -contains "origin")

if ($hasOrigin) {
    git remote set-url origin $remoteUrl
} else {
    git remote add origin $remoteUrl
}

Write-Host "=== Switching branch to main ===" -ForegroundColor Cyan
git branch -M main

Write-Host "=== READY TO UPLOAD ===" -ForegroundColor Green
Write-Host ""
Write-Host "Now run this command:" -ForegroundColor Cyan
Write-Host "  git push -u origin main" -ForegroundColor Yellow
Write-Host ""
Write-Host "Git will ask for:"
Write-Host "  - Username: editorovstas-dot"
Write-Host "  - Password: your Personal Access Token (NOT your GitHub password)"
Write-Host ""
Write-Host "Get token at: github.com -> Settings -> Developer settings -> Personal access tokens -> Tokens (classic)"
Write-Host "Check only 'repo' scope, generate, copy it."
Write-Host ""
Write-Host "After push, connect this repo on https://render.com"