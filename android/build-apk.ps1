<#
.SYNOPSIS
    Builds the SPENCETRON Android APK and copies it to dist\Spencetron-Android-1.0.1.apk.

.DESCRIPTION
    Needs JDK 17 and the Android SDK (platforms;android-35, build-tools;35.0.0). Override the
    auto-detected locations with the JAVA_HOME, ANDROID_HOME and GRADLE_BAT environment variables.
#>
[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$Lint
)

$ErrorActionPreference = 'Stop'
$androidDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $androidDir

if (-not $env:JAVA_HOME -or -not (Test-Path (Join-Path $env:JAVA_HOME 'bin\java.exe'))) {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Eclipse Adoptium\jdk-17'),
        'C:\Program Files\Eclipse Adoptium\jdk-17',
        'C:\Program Files\Java\jdk-17',
        'C:\Program Files\Microsoft\jdk-17'
    )
    $found = $candidates | Where-Object { Test-Path (Join-Path $_ 'bin\java.exe') } | Select-Object -First 1
    if (-not $found) { throw 'JDK 17 not found. Set JAVA_HOME to a JDK 17 installation.' }
    $env:JAVA_HOME = $found
}

if (-not $env:ANDROID_HOME -or -not (Test-Path (Join-Path $env:ANDROID_HOME 'platforms\android-35'))) {
    $sdk = Join-Path $env:LOCALAPPDATA 'Android\Sdk'
    if (-not (Test-Path (Join-Path $sdk 'platforms\android-35'))) {
        throw "Android SDK platform 35 not found. Set ANDROID_HOME to an SDK with platforms;android-35 and build-tools;35.0.0."
    }
    $env:ANDROID_HOME = $sdk
}
$env:ANDROID_SDK_ROOT = $env:ANDROID_HOME

$gradle = $env:GRADLE_BAT
if (-not $gradle) {
    $localGradle = Join-Path $env:LOCALAPPDATA 'Programs\gradle\gradle-8.11.1\bin\gradle.bat'
    if (Test-Path $localGradle) { $gradle = $localGradle }
    else {
        $cmd = Get-Command gradle.bat -ErrorAction SilentlyContinue
        if ($cmd) { $gradle = $cmd.Source } else { $gradle = 'gradle.bat' }
    }
}

$tasks = @('assembleRelease')
if (-not $SkipTests) { $tasks = @('testDebugUnitTest') + $tasks }
if ($Lint) { $tasks += 'lintRelease' }

Write-Host "JAVA_HOME    = $env:JAVA_HOME"
Write-Host "ANDROID_HOME = $env:ANDROID_HOME"
Write-Host "Gradle       = $gradle"
Write-Host "Tasks        = $($tasks -join ' ')"

& $gradle -p $androidDir --no-daemon @tasks
if ($LASTEXITCODE -ne 0) { throw "Gradle build failed with exit code $LASTEXITCODE" }

$apk = Join-Path $androidDir 'app\build\outputs\apk\release\app-release.apk'
if (-not (Test-Path $apk)) { throw "APK not found at $apk" }

$dist = Join-Path $repoRoot 'dist'
New-Item -ItemType Directory -Force -Path $dist | Out-Null
$target = Join-Path $dist 'Spencetron-Android-1.0.2.apk'
Copy-Item -Path $apk -Destination $target -Force
Write-Host "APK written to $target ($([math]::Round((Get-Item $target).Length / 1KB, 1)) KB)"
