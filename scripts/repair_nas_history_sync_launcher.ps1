param([switch]$BuildOnly)
$ErrorActionPreference = 'Stop'
$runtime = 'G:\Polaris_Runtime\HostedLibrarySync-20261006'
$taskName = 'Project Polaris NAS History Sync'
$wrapper = Join-Path $runtime 'Run.ps1'
$launcher = Join-Path $runtime 'PolarisHistorySyncSilent.exe'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $wrapper -PathType Leaf)) { throw 'Existing sync runner not found; nothing changed.' }
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) { throw 'Windows .NET Framework compiler not found; nothing changed.' }

if (-not $BuildOnly) {
    $task = Get-ScheduledTask -TaskName $taskName -TaskPath '\'
    $old = @($task.Actions)
    $expected = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $wrapper + '"'
    if ($old.Count -ne 1 -or $old[0].Execute -ne 'powershell.exe' -or $old[0].Arguments -ne $expected -or $old[0].WorkingDirectory -ne $runtime) {
        throw 'Existing task does not match the original sync configuration; nothing changed.'
    }
    if ($task.State -eq 'Running') { throw 'Sync is currently running; wait for it to finish and retry.' }
}
if (Test-Path -LiteralPath $launcher) { throw 'Silent launcher already exists; inspect before replacing.' }

$source = @'
using System;
using System.Diagnostics;
using System.IO;
internal static class PolarisHistorySyncSilent
{
    private static int Main()
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        try
        {
            string script = Path.Combine(root, "Run.ps1");
            if (!File.Exists(script)) throw new FileNotFoundException("Sync runner missing.");
            var start = new ProcessStartInfo
            {
                FileName = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
                Arguments = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File \"" + script + "\"",
                WorkingDirectory = root,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            using (var process = Process.Start(start))
            {
                process.WaitForExit();
                return process.ExitCode;
            }
        }
        catch (Exception ex)
        {
            try
            {
                File.AppendAllText(Path.Combine(root, "launcher-error.log"),
                    DateTime.UtcNow.ToString("o") + " " + ex.GetType().Name + ": " + ex.Message + Environment.NewLine);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            return 1;
        }
    }
}
'@
$temp = Join-Path $runtime ('build-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $temp | Out-Null
try {
    $sourcePath = Join-Path $temp 'Launcher.cs'
    $outputPath = Join-Path $temp 'PolarisHistorySyncSilent.exe'
    [IO.File]::WriteAllText($sourcePath, $source, [Text.UTF8Encoding]::new($false))
    & $compiler /nologo /target:winexe "/out:$outputPath" $sourcePath | Out-Host
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $outputPath -PathType Leaf)) { throw 'Silent launcher compilation failed; task unchanged.' }
    Move-Item -LiteralPath $outputPath -Destination $launcher
} finally {
    Remove-Item -LiteralPath $temp -Recurse -Force
}
if ($BuildOnly) { return }

$backup = Join-Path $runtime ('NAS-History-Sync-task-before-silent-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.xml')
Export-ScheduledTask -TaskName $taskName -TaskPath '\' | Out-File -LiteralPath $backup -Encoding Unicode -NoClobber
$action = New-ScheduledTaskAction -Execute $launcher -WorkingDirectory $runtime
Set-ScheduledTask -TaskName $taskName -TaskPath '\' -Action $action | Out-Null
$updated = Get-ScheduledTask -TaskName $taskName -TaskPath '\'
if (@($updated.Actions).Count -ne 1 -or $updated.Actions[0].Execute -ne $launcher) { throw "Task action verification failed. Original XML: $backup" }
Write-Host "Silent launcher installed. Original task backup: $backup"
Write-Host 'Existing triggers, account, and settings were not replaced. Start the task to test synchronization.'
