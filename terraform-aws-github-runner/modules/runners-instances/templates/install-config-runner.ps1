Write-Host "Installing GitHub Actions runner..."
New-Item -ItemType Directory -Path C:\actions-runner ; Set-Location C:\actions-runner

aws s3 cp ${s3_location_runner_distribution} actions-runner.zip
arc -folder-safe=false unarchive actions-runner.zip
Remove-Item actions-runner.zip

$InstanceId = Get-EC2InstanceMetadata -Category InstanceId
$Region = Get-EC2InstanceMetadata -Category IdentityDocument | ConvertFrom-Json | Select-Object -ExpandProperty region

function Test-JobCredentials {
    try {
        $imdsToken = Invoke-RestMethod -Method Put -Uri "http://169.254.169.254/latest/api/token" -Headers @{ "X-aws-ec2-metadata-token-ttl-seconds" = "60" } -TimeoutSec 5
        $imdsHeaders = @{ "X-aws-ec2-metadata-token" = $imdsToken }
        $roles = Invoke-RestMethod -Uri "http://169.254.169.254/latest/meta-data/iam/security-credentials/" -Headers $imdsHeaders -TimeoutSec 5
        if ("$roles".Trim() -ne "${job_role_name}") {
            return $false
        }
        $bootstrapStatus = 0
        try {
            $null = Invoke-WebRequest -UseBasicParsing -Uri "http://169.254.169.254/latest/meta-data/iam/security-credentials/${bootstrap_role_name}" -Headers $imdsHeaders -TimeoutSec 5
            $bootstrapStatus = 200
        } catch {
            if (-not $_.Exception.Response) {
                throw
            }
            $bootstrapStatus = [int]$_.Exception.Response.StatusCode
        }
        if ($bootstrapStatus -ne 404) {
            return $false
        }
        $callerArn = aws sts get-caller-identity --region $Region --query Arn --output text
        if ($LASTEXITCODE -ne 0) {
            return $false
        }
        return ("$callerArn".Trim() -like "*:assumed-role/${job_role_name}/*")
    } catch {
        Write-Host "Job credentials check failed: $($_.Exception.GetType().FullName): $($_.Exception.Message)"
        return $false
    }
}

# Agents that hold AWS credentials stay stopped while the bootstrap profile is attached;
# an agent stopped here or started meanwhile is restarted once the instance runs with the job profile.
$ssmAgentWasActive = $false
$ssmAgent = Get-Service -Name AmazonSSMAgent -ErrorAction SilentlyContinue
if ($ssmAgent -and ($ssmAgent.Status -ne 'Stopped')) {
    $ssmAgentWasActive = $true
    try {
        Stop-Service -Name AmazonSSMAgent -Force -ErrorAction Stop
    } catch {
        Write-Error "Failed to stop AmazonSSMAgent: $($_.Exception.GetType().FullName): $($_.Exception.Message)"
        exit 1
    }
    if ((Get-Service -Name AmazonSSMAgent).Status -ne 'Stopped') {
        Write-Error "AmazonSSMAgent is still running after stopping it"
        exit 1
    }
}

Write-Host "Waiting for configuration..."

$config = "null"
$i = 0
do {
    $config = aws ssm get-parameters --names "${environment}-$InstanceId" --with-decryption --region $Region | jq -r ".Parameters | .[0] | .Value"
    Write-Host "Waiting for configuration... ($i/300)"
    Start-Sleep 1
    $i++
} while ((([string]::IsNullOrEmpty($config)) -or ($config -eq "null")) -and ($i -lt 300))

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

$associationId = aws ec2 describe-iam-instance-profile-associations --region $Region --filters "Name=instance-id,Values=$InstanceId" "Name=state,Values=associated" --query "IamInstanceProfileAssociations[].AssociationId" --output text
$describeExitCode = $LASTEXITCODE
$associationId = "$associationId".Trim()
if (($describeExitCode -ne 0) -or ($associationId -notmatch '^iip-assoc-[0-9a-f]+$')) {
    Write-Error "Expected exactly one associated instance profile, got '$associationId'"
    exit 1
}
aws ec2 replace-iam-instance-profile-association --region $Region --association-id $associationId --iam-instance-profile "Arn=${job_profile_arn}"
if ($LASTEXITCODE -ne 0) {
    Write-Error "Failed to replace the instance profile association $associationId"
    exit 1
}

$jobCredentialsActive = $false
$deadline = (Get-Date).AddSeconds(60)
while ((Get-Date) -lt $deadline) {
    if (Test-JobCredentials) {
        $jobCredentialsActive = $true
        break
    }
    Start-Sleep -Seconds 2
}
if (-not $jobCredentialsActive) {
    Write-Error "Timed out waiting for the job instance profile credentials"
    exit 1
}

$ssmAgent = Get-Service -Name AmazonSSMAgent -ErrorAction SilentlyContinue
if ($ssmAgent -and ($ssmAgentWasActive -or ($ssmAgent.Status -ne 'Stopped'))) {
    try {
        Stop-Service -Name AmazonSSMAgent -Force -ErrorAction Stop
    } catch {
        Write-Error "Failed to stop AmazonSSMAgent: $($_.Exception.GetType().FullName): $($_.Exception.Message)"
        exit 1
    }
    if ((Get-Service -Name AmazonSSMAgent).Status -ne 'Stopped') {
        Write-Error "AmazonSSMAgent is still running after stopping it"
        exit 1
    }
    try {
        Start-Service -Name AmazonSSMAgent -ErrorAction Stop
    } catch {
        Write-Error "Failed to start AmazonSSMAgent: $($_.Exception.GetType().FullName): $($_.Exception.Message)"
        exit 1
    }
    if ((Get-Service -Name AmazonSSMAgent).Status -ne 'Running') {
        Write-Error "AmazonSSMAgent is not running after starting it"
        exit 1
    }
}

# %{ if enable_cloudwatch_agent }
& 'C:\Program Files\Amazon\AmazonCloudWatchAgent\amazon-cloudwatch-agent-ctl.ps1' -a fetch-config -m ec2 -s -c ssm:${ssm_key_cloudwatch_agent_config}
# %{ endif }

Write-Host "Scheduling runner daemon to run as runneruser..."
$pwd = Get-Location
$action = New-ScheduledTaskAction -WorkingDirectory "$pwd" -Execute "run.cmd"
$trigger = Get-CimClass "MSFT_TaskRegistrationTrigger" -Namespace "Root/Microsoft/Windows/TaskScheduler"
Register-ScheduledTask -TaskName "runnertask" -Action $action -Trigger $trigger -User $username -Password $password -RunLevel Highest -Force
