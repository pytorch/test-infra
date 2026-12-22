param(
    [Parameter(Mandatory)][ValidateSet('clang-tidy', 'clang-format', 'actionlint')][string]$Tool,
    [Parameter(Mandatory)][string]$Version,
    [string]$Revision,
    [string]$ArchiveSha256
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$dist = New-Item -ItemType Directory -Path dist

if ($Tool -eq 'actionlint') {
    $url = "https://github.com/rhysd/actionlint/releases/download/v$Version/actionlint_${Version}_windows_amd64.zip"
    Invoke-WebRequest $url -OutFile actionlint.zip
    if ((Get-FileHash actionlint.zip).Hash -ne $ArchiveSha256) {
        throw 'Unexpected actionlint archive SHA-256'
    }
    Expand-Archive actionlint.zip -DestinationPath actionlint
    Copy-Item actionlint\actionlint.exe, actionlint\LICENSE.txt $dist
    return
}

$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vs = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
& "$vs\Common7\Tools\Launch-VsDevShell.ps1" -Arch amd64 -HostArch amd64 -SkipAutomaticLocation

# Keep the source and object paths short for MSVC and Ninja.
$root = New-Item -ItemType Directory -Path "$env:RUNNER_TEMP\llvm-build"
Set-Location $root
git -c core.longpaths=true clone --depth 1 --branch "llvmorg-$Version" https://github.com/llvm/llvm-project.git src
if ((git -C src rev-parse HEAD) -ne $Revision) {
    throw "Unexpected LLVM revision for $Version"
}

cmake -S src\llvm -B build -G Ninja `
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded `
    -DCMAKE_C_FLAGS_INIT=/Brepro -DCMAKE_CXX_FLAGS_INIT=/Brepro `
    '-DCMAKE_EXE_LINKER_FLAGS_INIT=/Brepro /INCREMENTAL:NO' `
    '-DLLVM_ENABLE_PROJECTS=clang;clang-tools-extra' -DLLVM_TARGETS_TO_BUILD=X86 `
    -DCLANG_ENABLE_STATIC_ANALYZER=OFF -DCLANG_ENABLE_ARCMT=OFF `
    -DLLVM_INCLUDE_TESTS=OFF -DLLVM_INCLUDE_BENCHMARKS=OFF `
    -DLLVM_ENABLE_ZLIB=OFF -DLLVM_ENABLE_ZSTD=OFF -DLLVM_PARALLEL_LINK_JOBS=1
cmake --build build --target $Tool --parallel 4
$dependencies = dumpbin /DEPENDENTS "build\bin\$Tool.exe"
if ($dependencies -match '^\s+(MSVCP|VCRUNTIME|ucrtbase|api-ms-win-crt-|LLVM|libclang).*\.dll') {
    throw "Unexpected runtime dependency: $dependencies"
}
Copy-Item "build\bin\$Tool.exe", src\llvm\LICENSE.TXT $dist
