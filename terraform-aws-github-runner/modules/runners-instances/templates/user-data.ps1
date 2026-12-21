<powershell>
$ErrorActionPreference = "Continue"
$VerbosePreference = "Continue"
Start-Transcript -Path "C:\UserData.log" -Append

${pre_install}

# %{~ if enable_cloudwatch_agent ~}
## --- cloudwatch-agent ----
Write-Host "Setting up cloudwatch agent..."
curl -sSLo C:\amazon-cloudwatch-agent.msi https://s3.amazonaws.com/amazoncloudwatch-agent/windows/amd64/latest/amazon-cloudwatch-agent.msi
$cloudwatchParams = '/i', 'C:\amazon-cloudwatch-agent.msi', '/qn', '/L*v', 'C:\CloudwatchInstall.log'
Start-Process "msiexec.exe" $cloudwatchParams -Wait -NoNewWindow
Remove-Item C:\amazon-cloudwatch-agent.msi
# %{~ endif ~}
## --- cloudwatch-agent ----

# Source Chocolatey Powershell profile
. "$PsHome\Microsoft.PowerShell_profile.ps1"

${install_config_runner}

Stop-Transcript
</powershell>
