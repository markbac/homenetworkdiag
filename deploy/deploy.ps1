<#
Deploy MeshLens to a Linux Docker host over SSH, on any network.
Give the host with -HostName, or set the MESHLENS_HOST environment variable once.
Copies the source, builds the image there and (re)starts it. Data in <RemoteDir>/deploy/data is kept.

    .\deploy\deploy.ps1 -Ref main        # deploy a branch, tag or commit (what is committed only)
    .\deploy\deploy.ps1                  # deploy the working tree, including uncommitted changes
    .\deploy\deploy.ps1 -Ref v0.9.4 -HostName user@docker-host -RemoteDir meshlens
#>
param(
    [string]$Ref = "",
    [string]$HostName = $env:MESHLENS_HOST,
    [string]$RemoteDir = "meshlens"
)
$ErrorActionPreference = "Stop"
if (-not $HostName) { throw "Say where to deploy: -HostName user@docker-host, or set MESHLENS_HOST" }
$root = Split-Path -Parent $PSScriptRoot
$tgz = Join-Path ([IO.Path]::GetTempPath()) "meshlens-src.tgz"

$files = "Dockerfile", ".dockerignore", "pyproject.toml", "README.md", "LICENSE", "meshlens", "deploy"
Push-Location $root
try {
  if ($Ref) {
    git archive --format=tar.gz -o $tgz $Ref @files
    if ($LASTEXITCODE) { throw "git archive $Ref failed" }
    Write-Host "Deploying $Ref ($(git rev-parse --short $Ref))"
  } else {
    tar -czf $tgz --exclude=.git --exclude=.venv --exclude=build --exclude=dist --exclude=*.egg-info `
        --exclude=__pycache__ --exclude=.pytest_cache --exclude=deploy/data `
        Dockerfile .dockerignore pyproject.toml README.md LICENSE meshlens deploy
    if ($LASTEXITCODE) { throw "tar failed" }
  }
} finally { Pop-Location }

ssh $HostName "mkdir -p ~/$RemoteDir/deploy/data"
Push-Location (Split-Path $tgz)   # scp reads "C:\..." as a host name, so copy by relative path
try { scp -O (Split-Path -Leaf $tgz) "${HostName}:~/$RemoteDir/meshlens-src.tgz" } finally { Pop-Location }
if ($LASTEXITCODE) { throw "scp failed" }
ssh $HostName "cd ~/$RemoteDir && rm -rf meshlens && tar -xzf meshlens-src.tgz && rm meshlens-src.tgz && cd deploy && docker compose up -d --build && docker compose ps"
if ($LASTEXITCODE) { throw "remote build failed" }
Write-Host "MeshLens: http://$(($HostName -split '@')[-1]):8787/"
