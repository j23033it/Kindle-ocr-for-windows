param(
    [Parameter(Mandatory, Position = 0)][string]$Version,
    [switch]$Push
)
$ErrorActionPreference = 'Stop'
if ($Version -cnotmatch '^v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$') {
    throw 'バージョンは 1.0.1 または v1.0.1 の形式で指定してください。'
}
$Version = $Version.TrimStart('v')
$tag = "v$Version"
function Invoke-ReleaseGit {
    git @args
    if ($LASTEXITCODE -ne 0) { throw "git $args に失敗しました。" }
}

Push-Location (Join-Path $PSScriptRoot '..')
try {
    if ((Invoke-ReleaseGit rev-parse --abbrev-ref HEAD) -cne 'main') {
        throw 'main ブランチで実行してください。'
    }
    $trackedChanges = Invoke-ReleaseGit status --porcelain --untracked-files=no
    $releaseChanges = Invoke-ReleaseGit status --porcelain '--' src-tauri ui src .github scripts package.json package-lock.json
    if ($trackedChanges -or $releaseChanges) {
        throw 'リリース対象に未コミットの変更または未追跡ファイルがあります。'
    }
    $current = (Get-Content -Raw -Encoding UTF8 src-tauri/tauri.conf.json | ConvertFrom-Json).version
    if ([version]$Version -le [version]$current) {
        throw "現在のバージョン $current より大きい値を指定してください。"
    }
    if (Invoke-ReleaseGit tag --list $tag) { throw "$tag は作成済みです。" }
    $files = @('package.json', 'package-lock.json', 'src-tauri/tauri.conf.json', 'src-tauri/Cargo.toml')
    $utf8 = [System.Text.UTF8Encoding]::new($false)
    $changes = @{}
    foreach ($file in $files) {
        $path = (Resolve-Path $file).Path
        $source = [IO.File]::ReadAllText($path)
        $pattern = if ($file.EndsWith('.toml')) { '(?m)^(version\s*=\s*")[^"]+"' }
                   else { '(?m)^( +"version"\s*:\s*")[^"]+"' }
        $count = if ($file -eq 'package-lock.json') { 2 } else { 1 }
        $regex = [regex]::new($pattern)
        if ($regex.Matches($source).Count -lt $count) { throw "$file の version が見つかりません。" }
        $changes[$path] = $regex.Replace($source, ('${1}' + $Version + '"'), $count)
    }
    $files += 'src-tauri/Cargo.lock'
    try {
        foreach ($path in $changes.Keys) {
            [IO.File]::WriteAllText($path, $changes[$path], $utf8)
        }
        cargo check --manifest-path src-tauri/Cargo.toml
        if ($LASTEXITCODE -ne 0) { throw 'cargo check に失敗しました。' }
        Invoke-ReleaseGit add '--' @files
        Invoke-ReleaseGit commit -m "chore(release): $tag" '--' @files
    } catch {
        Invoke-ReleaseGit reset HEAD '--' @files
        Invoke-ReleaseGit checkout '--' @files
        throw
    }
    Invoke-ReleaseGit tag $tag
    if ($Push) {
        try {
            Invoke-ReleaseGit push --atomic origin HEAD $tag
        } catch {
            Write-Warning "再実行するには git push --atomic origin HEAD $tag を実行してください。"
            throw
        }
    } else {
        Write-Host "公開するには git push --atomic origin HEAD $tag を実行してください。"
    }
} finally {
    Pop-Location
}
