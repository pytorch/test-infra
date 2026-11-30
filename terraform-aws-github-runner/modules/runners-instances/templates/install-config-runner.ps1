Write-Host "Installing GitHub Actions runner..."
New-Item -ItemType Directory -Path C:\actions-runner ; Set-Location C:\actions-runner

aws s3 cp ${s3_location_runner_distribution} actions-runner.zip
arc -folder-safe=false unarchive actions-runner.zip
Remove-Item actions-runner.zip

$InstanceId = Get-EC2InstanceMetadata -Category InstanceId
$Region = Get-EC2InstanceMetadata -Category IdentityDocument | ConvertFrom-Json | Select-Object -ExpandProperty region

Write-Host "Waiting for configuration..."

$config = "null"
$i = 0
do {
    $config = aws ssm get-parameters --names "${environment}-$InstanceId" --with-decryption --region $Region | jq -r ".Parameters | .[0] | .Value"
    Write-Host "Waiting for configuration... ($i/30)"
    Start-Sleep 1
    $i++
} while ((([string]::IsNullOrEmpty($config)) -or ($config -eq "null")) -and ($i -lt 30))

if (([string]::IsNullOrEmpty($config)) -or ($config -eq "null")) {
    Write-Error "Timeout waiting for configuration in SSM parameter ${environment}-$InstanceId"
    exit 1
}

aws ssm delete-parameter --name "${environment}-$InstanceId" --region $REGION

# Create or update user
Add-Type -AssemblyName "System.Web"
$password = [System.Web.Security.Membership]::GeneratePassword(24, 4)
$securePassword = ConvertTo-SecureString $password -AsPlainText -Force
$username = "runneruser"
if (!(Get-LocalUser -Name $username -ErrorAction Ignore)) {
    New-LocalUser -Name $username -Password $securePassword
    Write-Host "Created $username"
}
else {
    Set-LocalUser -Name $username -Password $securePassword
    Write-Host "Changed password for $username"
}
# Add user to groups
foreach ($group in @("Administrators", "docker-users")) {
    if ((Get-LocalGroup -Name "$group" -ErrorAction Ignore) -and
        !(Get-LocalGroupMember -Group "$group" -Member $username -ErrorAction Ignore)) {
        Add-LocalGroupMember -Group "$group" -Member $username
        Write-Host "Added $username to $group group"
    }
}

# Disable User Access Control (UAC)
Set-ItemProperty HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System -Name ConsentPromptBehaviorAdmin -Value 0 -Force
Write-Host "Disabled User Access Control (UAC)"

# We add a tag to the instance to signal that the ephemeral runner has finished
# this is useful to hint the scale up lambda that this instance might be reused
if ($config -match '--ephemeral') {
    Add-Content -Path .\.env -Value "ACTIONS_RUNNER_HOOK_JOB_COMPLETED=C:\actions-runner\jobcompleted.ps1"
@"
`$DateTime = (Get-Date).ToUniversalTime()
`$UnixTimeStamp = [System.Math]::Truncate((Get-Date -Date `$DateTime -UFormat %s))
aws ec2 create-tags --region $Region --resource $InstanceId --tags "Key=EphemeralRunnerFinished,Value=`$UnixTimeStamp"
"@ | Add-Content -Path C:\actions-runner\jobcompleted.ps1
}

$configCmd = ".\config.cmd --unattended --name $InstanceId --work `"_work`" $config"
Write-Host "Invoking config command..."
Invoke-Expression $configCmd

# Set tag as runner id for scale down later
$ghRunnerId = jq '.agentId' .runner
aws ec2 create-tags --region $Region --resource $InstanceId --tags "Key=GithubRunnerID,Value=$ghRunnerId"

Write-Host "Scheduling runner daemon to run as runneruser..."
$pwd = Get-Location
$action = New-ScheduledTaskAction -WorkingDirectory "$pwd" -Execute "run.cmd"
$trigger = Get-CimClass "MSFT_TaskRegistrationTrigger" -Namespace "Root/Microsoft/Windows/TaskScheduler"
Register-ScheduledTask -TaskName "runnertask" -Action $action -Trigger $trigger -User $username -Password $password -RunLevel Highest -Force
