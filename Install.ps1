[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'LocalSubtitles'),
    [string]$CacheDir = (Join-Path $env:LOCALAPPDATA 'LocalSubtitles-Cache'),
    [string]$PotPlayerDir,
    [switch]$PotPlayerMenu,
    [switch]$NoShellIntegration
)
$ErrorActionPreference = 'Stop'
if (-not [Environment]::Is64BitOperatingSystem) { throw '需要 64 位 Windows。' }
$InstallDir = [IO.Path]::GetFullPath($InstallDir)
$CacheDir = [IO.Path]::GetFullPath($CacheDir)
$src = Join-Path $PSScriptRoot 'src'
$framework = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$compiler = Join-Path $framework 'csc.exe'
if (-not (Test-Path -LiteralPath $compiler)) { throw '找不到 .NET Framework 4.x 的 C# 编译器。' }
$exe = Join-Path $InstallDir '本地字幕.exe'
if (Get-Process -Name '本地字幕' -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }) {
    throw '请先让生成任务完成并关闭本地字幕窗口，再更新。'
}
$scratch = Join-Path ([IO.Path]::GetTempPath()) ('local-subtitles-install-' + [Guid]::NewGuid().ToString('N'))
foreach ($path in @($InstallDir, $CacheDir, $scratch, (Join-Path $InstallDir 'models'))) {
    [IO.Directory]::CreateDirectory($path) | Out-Null
}

function Get-VerifiedFile($Url, $Target, $Digest) {
    if (Test-Path -LiteralPath $Target -PathType Leaf) {
        if ((Get-FileHash -LiteralPath $Target -Algorithm SHA256).Hash -eq $Digest) { return }
        throw "已有文件校验失败，请将它移出后重试：$Target"
    }
    $part = $Target + '.part'
    Write-Host ('正在下载 ' + [IO.Path]::GetFileName($Target))
    if (-not (Test-Path -LiteralPath $part) -or (Get-FileHash -LiteralPath $part).Hash -ne $Digest) {
        & curl.exe --fail --location --retry 3 --connect-timeout 30 --speed-time 90 --speed-limit 1024 --continue-at - --output $part $Url
        if ($LASTEXITCODE -ne 0) { throw "下载未完成，请重新运行安装程序以续传：$Target" }
    }
    if ((Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash -ne $Digest) {
        Remove-Item -LiteralPath $part
        throw "下载文件 SHA-256 校验失败，请重试：$Target"
    }
    [IO.File]::Move($part, $Target)
}

function Install-Archive($Url, $Digest, $Subdir, $Inner, $FilePatterns) {
    $name = ($Url -split '/')[-1]
    $archive = Join-Path $CacheDir $name
    Get-VerifiedFile $Url $archive $Digest
    $unpacked = Join-Path $scratch ($Subdir -replace '[/\\]', '-')
    Expand-Archive -LiteralPath $archive -DestinationPath $unpacked
    $sourceDir = if ($Inner) { Join-Path $unpacked $Inner } else { $unpacked }
    $destination = [IO.Directory]::CreateDirectory((Join-Path $InstallDir $Subdir)).FullName
    foreach ($pattern in $FilePatterns) {
        foreach ($file in Get-ChildItem -LiteralPath $sourceDir -File -Filter $pattern) {
            Copy-Item -LiteralPath $file.FullName -Destination $destination -Force
        }
    }
}

try {
    Install-Archive 'https://www.python.org/ftp/python/3.13.9/python-3.13.9-embed-amd64.zip' '91d828c2da3a029b41699e918674a0cb379c02cf20dab9c501306885f837402a' 'runtime' '' @('*')
    [IO.File]::WriteAllLines((Join-Path $InstallDir 'runtime\python313._pth'), @('python313.zip', '.', '..'), [Text.Encoding]::ASCII)
    Install-Archive 'https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip' 'b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd' 'media' 'ffmpeg-9.1-essentials_build\bin' @('ffmpeg.exe','ffprobe.exe')
    Install-Archive 'https://github.com/ggml-org/llama.cpp/releases/download/b13026/llama-b13026-bin-win-vulkan-x64.zip' '71bd2f346378356ce0bc47fad524d366e6a1e24b6d1d3271f88e5a58ea4143b0' 'llama' '' @('llama-server.exe','*.dll','LICENSE*')
    Install-Archive 'https://github.com/ggml-org/whisper.cpp/releases/download/v1.8.3/whisper-bin-x64.zip' 'd824b1e37599f882b396e73f1ee0bfd5d0529f700314c48311dcbd00b803321d' 'whisper\standalone' 'Release' @('whisper-cli.exe','*.dll')

    if (-not $PotPlayerDir) {
        $potKey = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\DAUM\PotPlayer64' -ErrorAction SilentlyContinue
        if ($potKey.ProgramPath) { $PotPlayerDir = Split-Path -Parent $potKey.ProgramPath }
    }
    if ($PotPlayerDir) {
        $potModules = Join-Path $PotPlayerDir 'Module\Whisper'
        $parts = @('Vulkan\main64.exe','Vulkan\whisper64.dll','CPU\whisper64.dll')
        $missing = @($parts | Where-Object { -not (Test-Path -LiteralPath (Join-Path $potModules $_) -PathType Leaf) })
        if ($missing.Count -eq 0) {
            foreach ($part in $parts) {
                $dest = Join-Path (Join-Path $InstallDir 'whisper') $part
                [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dest)) | Out-Null
                Copy-Item -LiteralPath (Join-Path $potModules $part) -Destination $dest -Force
            }
            Write-Host '已从本机 PotPlayer 导入 Vulkan 语音识别组件。'
        }
    }

    $models = Join-Path $InstallDir 'models'
    Get-VerifiedFile 'https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-large-v3.bin' (Join-Path $models 'ggml-large-v3.bin') '64d182b440b98d5203c4f9bd541544d84c605196c4f7b845dfa11fb23594d1e2'
    Get-VerifiedFile 'https://huggingface.co/ggml-org/whisper-vad/resolve/9ffd54a1e1ee413ddf265af9913beaf518d1639b/ggml-silero-v6.2.0.bin' (Join-Path $models 'silero-v6.bin') '2aa269b785eeb53a82983a20501ddf7c1d9c48e33ab63a41391ac6c9f7fb6987'
    Get-VerifiedFile 'https://huggingface.co/bullerwins/translategemma-12b-it-GGUF/resolve/d7d1d8cc4ff53d4bc883ef33eae3894f07833b63/translategemma-12b-it-Q4_K_M.gguf' (Join-Path $models 'translategemma-12b-it-Q4_K_M.gguf') '9196d728812afbf5efc10b539298585725edc3a4ecc092c22fdde5bbaf41879e'

    $built = Join-Path $scratch '本地字幕.exe'
    $flags = @('/nologo','/target:winexe','/platform:x64','/optimize+','/codepage:65001',
        ('/out:' + $built), ('/win32icon:' + (Join-Path $src 'LocalSubtitles.ico')),
        ('/resource:' + (Join-Path $src 'MainWindow.xaml') + ',MainWindow.xaml'))
    foreach ($ref in @('WPF\WindowsBase.dll','WPF\PresentationCore.dll','WPF\PresentationFramework.dll','System.Xaml.dll','System.Drawing.dll')) {
        $flags += '/r:' + (Join-Path $framework $ref)
    }
    & $compiler @flags (Join-Path $src 'App.cs')
    if ($LASTEXITCODE -ne 0) { throw '桌面应用编译失败。' }
    foreach ($file in @('subtitles.py','timing.py')) {
        Copy-Item -LiteralPath (Join-Path $src $file) -Destination $InstallDir -Force
    }
    Copy-Item -LiteralPath $built -Destination $exe -Force
    'import subtitles as s; assert all(p.is_file() for p in (s.ENGINE, s.VAD_DLL, s.VAD, s.MODEL, s.TRANSLATION_MODEL, s.TRANSLATOR, s.media_tool("ffmpeg"), s.media_tool("ffprobe")))' | & (Join-Path $InstallDir 'runtime\python.exe') -X utf8 -
    if ($LASTEXITCODE -ne 0) { throw '安装文件检查失败。' }

    if (-not $NoShellIntegration) {
        $menu = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Software\Classes\*\shell\PotPlayerLocalChineseSubtitles')
        try {
            $menu.SetValue('MUIVerb', '生成简体中文字幕（高精度）')
            $menu.SetValue('AppliesTo','System.Kind:=video')
            $menu.SetValue('MultiSelectModel','Single')
            $menu.SetValue('Icon', ('"' + $exe + '",0'))
            $command = $menu.CreateSubKey('command')
            try { $command.SetValue('', ('"' + $exe + '" "%1"')) } finally { $command.Close() }
        } finally { $menu.Close() }
        $ws = New-Object -ComObject WScript.Shell
        $link = $ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Programs')) '本地字幕.lnk'))
        $link.TargetPath = $exe
        $link.WorkingDirectory = $InstallDir
        $link.Save()
    }
    if ($PotPlayerMenu) {
        if (-not $PotPlayerDir) { throw '请通过 -PotPlayerDir 指定 PotPlayer 目录，再安装播放器菜单。' }
        $searchDir = Join-Path $PotPlayerDir 'Extension\Subtitle\Search'
        if (-not (Test-Path -LiteralPath $searchDir -PathType Container)) { throw "未找到 PotPlayer 字幕扩展目录：$searchDir" }
        $template = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'potplayer\SubtitleSearch - LocalChinese.as.in'))
        [IO.File]::WriteAllText((Join-Path $searchDir 'SubtitleSearch - LocalChinese.as'), $template.Replace('__APP_EXE__', $exe.Replace('\','\\')), [Text.UTF8Encoding]::new($true))
    }
    Write-Host "安装完成。打开 $exe 即可开始。"
} finally {
    if ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($scratch)) -eq [IO.Path]::GetTempPath().TrimEnd('\')) {
        Remove-Item -LiteralPath $scratch -Recurse -Force
    }
}
