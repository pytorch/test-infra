param(
    [Parameter(Mandatory)][ValidateSet('clang-tidy', 'clang-format', 'actionlint')][string]$Tool,
    [Parameter(Mandatory)][string]$Version
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$exe = (Resolve-Path ".\$Tool.exe").Path
$reader = [IO.BinaryReader]::new([IO.File]::OpenRead($exe))
try {
    $reader.BaseStream.Position = 0x3c
    $reader.BaseStream.Position = $reader.ReadUInt32()
    if ($reader.ReadUInt32() -ne 0x4550 -or $reader.ReadUInt16() -ne 0x8664) {
        throw "$Tool is not a Windows x64 executable"
    }
} finally {
    $reader.Dispose()
}

# Do not accidentally load LLVM DLLs from the runner's toolchain.
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
$versionFlag = if ($Tool -eq 'actionlint') { '-version' } else { '--version' }
$output = & $exe $versionFlag | Out-String
if ($output -notmatch "\b$([regex]::Escape($Version))\b") {
    throw "Expected $Tool $Version, got $output"
}

switch ($Tool) {
    'clang-tidy' {
        $source = "$env:RUNNER_TEMP\lint.cpp"
        'int *p = 0;' | Set-Content $source
        $result = & $exe '--checks=-*,modernize-use-nullptr' $source -- -std=c++17 | Out-String
        if ($result -notmatch '\[modernize-use-nullptr\]') {
            throw "Missing clang-tidy diagnostic: $result"
        }
    }
    'clang-format' {
        $result = 'int  x=1;' | & $exe --style=LLVM
        if ($result -ne 'int x = 1;') {
            throw "Unexpected formatting: $result"
        }
    }
    'actionlint' {
        'on: push
jobs:
  test:
    runs-on: windows-2022
    steps:
      - run: echo ok' | & $exe -
    }
}

$hash = (Get-FileHash $exe).Hash.ToLowerInvariant()
[IO.File]::WriteAllText("$exe.sha256", "$hash *$Tool.exe`n")
