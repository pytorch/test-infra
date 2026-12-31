# Install every pending Windows update, so the AMI is at the current OS build
# rather than the build of the pinned base AMI. The vulnerability scanner flags
# runners by OS build (e.g. 17763.9623 on the 2026.12.09 base). windows.pkr.hcl
# runs this as SYSTEM (the Windows Update API refuses remote WinRM sessions) and
# restarts the machine after it.

$ErrorActionPreference = 'Stop'

function Write-OSBuild {
    $cv = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    Write-Output "OS build: $($cv.CurrentBuild).$($cv.UBR)"
}

Write-OSBuild

$session = New-Object -ComObject Microsoft.Update.Session
# BrowseOnly=0 leaves out optional updates, such as the monthly preview.
$found = $session.CreateUpdateSearcher().Search("IsInstalled=0 and IsHidden=0 and Type='Software' and BrowseOnly=0").Updates
if ($found.Count -eq 0) {
    Write-Output 'No pending Windows updates'
    exit 0
}

$updates = New-Object -ComObject Microsoft.Update.UpdateColl
foreach ($update in $found) {
    Write-Output "Pending: $($update.Title)"
    if (-not $update.EulaAccepted) {
        $update.AcceptEula()
    }
    [void]$updates.Add($update)
}

$downloader = $session.CreateUpdateDownloader()
$downloader.Updates = $updates
[void]$downloader.Download()

$installer = $session.CreateUpdateInstaller()
$installer.Updates = $updates
$result = $installer.Install()

# OperationResultCode: 2 succeeded, 3 succeeded with errors, 4 failed, 5 aborted.
$failed = @()
for ($i = 0; $i -lt $updates.Count; $i++) {
    $code = $result.GetUpdateResult($i).ResultCode
    Write-Output "Result $code`: $($updates.Item($i).Title)"
    if ($code -ge 4) {
        $failed += $updates.Item($i).Title
    }
}
if ($failed.Count -gt 0) {
    throw "Windows updates failed to install: $($failed -join '; ')"
}
Write-Output "Reboot required: $($result.RebootRequired)"
