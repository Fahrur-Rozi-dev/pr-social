<#
.SYNOPSIS
  Deterministic OpenCLI follow-task runner for pr.social.
  Two click modes: Native (default, OpenCLI native click - Chrome window must
  be visible/uncovered) and Js (click via page JS - works in background).

.DESCRIPTION
  Per task: [Next task] -> Start -> reused worker tab navigates to profile
  -> Follow -> back to the still-loaded pr.social tab -> Check my follow /
  Check again -> verify "On review". Two tabs total, however many tasks.
  State is re-read before every click, so the script is resumable: if it stops
  (e.g. Chrome window covered/minimized, native click refused), fix that and
  re-run; it detects the current stage from the page and continues.

  Native OpenCLI clicks are refused while the Chrome window is covered or
  minimized (native_input_hidden). Keep the Chrome window visible/uncovered
  while running in Native mode. The script tries to foreground the Chrome
  window itself; Windows may block that for background processes - then click
  Chrome manually and re-run (or add -PromptOnHidden to pause for Enter
  between retries). Use -ClickMode Js to click via page JS instead, which
  also works while Chrome is covered/minimized (background).

.EXAMPLE
  ./follow-loop.ps1 -Count 1
  ./follow-loop.ps1 -Count 5 -PromptOnHidden
  ./follow-loop.ps1 -Count 5 -ClickMode Js
  ./follow-loop.ps1 -Count 5 -ClickMode Js -Fast
  ./follow-loop.ps1 -Profiles acc1,acc2,acc3 -Count 3 -ClickMode Js

.NOTES
  Multi-account: one Chrome profile per account (Browser Bridge extension
  installed + logged in per profile; see `opencli profile list` / `rename`).
  -Profiles spawns one child process per profile in parallel (requires
  -ClickMode Js when >1 account; Count is tasks per account). Child logs go
  to ./logs/<profile>-<stamp>.{out,err}.log and are replayed at the end.
  Single account with an explicit profile: -Profile <alias-or-contextId>.
#>
[CmdletBinding()]
param(
    [int]$Count = 1,
    [string]$Session = 'prsocial',
    [string]$TasksUrl = 'https://pr.social/tasks',
    [int]$MaxNativeRetries = 3,
    [ValidateSet('Native', 'Js')]
    [string]$ClickMode = 'Native',
    [switch]$Fast,
    [string]$Profile,
    [string[]]$Profiles = @(),
    [switch]$Worker,
    [string]$DoneFile,
    [switch]$PromptOnHidden
)

$ErrorActionPreference = 'Continue'
if (-not (Get-Command opencli -ErrorAction SilentlyContinue)) {
    $env:PATH = "$(npm prefix -g);$env:PATH"
}

$script:ProfileArgs = @()
if ($Profile) { $script:ProfileArgs = @('--profile', $Profile) }

# --- multi-account orchestrator: one child process per profile, in parallel ---
if (-not $Worker -and $Profiles.Count -gt 0) {
    $flat = @($Profiles | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    if ($flat.Count -eq 0) { throw '-Profiles is empty' }
    if ($flat.Count -gt 1 -and $ClickMode -ne 'Js') {
        throw 'Multi-account parallel requires -ClickMode Js (native clicks need a visible window per account). Run one profile at a time in Native mode.'
    }
    $logDir = Join-Path $PSScriptRoot 'logs'
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $procs = @()
    foreach ($p in $flat) {
        $childSession = 'pr-' + ($p -replace '[^A-Za-z0-9_-]', '-')
        $outLog = Join-Path $logDir "$p-$stamp.out.log"
        $errLog = Join-Path $logDir "$p-$stamp.err.log"
        $doneFile = Join-Path $logDir "$p-$stamp.done"
        $childArgs = @('-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"",
                       '-Count', $Count, '-ClickMode', $ClickMode,
                       '-Session', $childSession, '-Profile', $p, '-Worker',
                       '-DoneFile', "`"$doneFile`"")
        if ($Fast) { $childArgs += '-Fast' }
        $proc = Start-Process -FilePath (Get-Process -Id $PID).Path -ArgumentList $childArgs `
            -RedirectStandardOutput $outLog -RedirectStandardError $errLog -NoNewWindow -PassThru
        $procs += [pscustomobject]@{ Profile = $p; Proc = $proc; Out = $outLog; Err = $errLog; Done = $doneFile }
        Write-Host "started $p (pid $($proc.Id), session $childSession)"
    }
    $failed = @()
    foreach ($r in $procs) {
        $r.Proc.WaitForExit()
        # NOTE: Process.ExitCode is unreliable (blank) for Start-Process with
        # redirected output in PS 5.1 - success is signalled by the child's
        # DoneFile sentinel instead, written only after a clean finish.
        $exitCode = $null
        try { $r.Proc.Refresh(); $exitCode = $r.Proc.ExitCode } catch {}
        $ok = Test-Path $r.Done
        Write-Host "== $($r.Profile) exitCode=$(if ($null -eq $exitCode) { '?' } else { $exitCode }) success=$ok =="
        if (Test-Path $r.Out) { Get-Content $r.Out | ForEach-Object { Write-Host "[$($r.Profile)] $_" } }
        if (Test-Path $r.Err) { Get-Content $r.Err | ForEach-Object { Write-Warning "[$($r.Profile)] $_" } }
        if (-not $ok) { $failed += $r.Profile }
    }
    if ($failed.Count -gt 0) { throw "failed accounts: $($failed -join ', ')" }
    Write-Host 'all accounts done'
    return
}

Add-Type @'
using System; using System.Runtime.InteropServices;
public static class Win32Fg {
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, IntPtr p);
  [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
  [DllImport("user32.dll")] static extern bool AttachThreadInput(uint a, uint b, bool f);
  [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  public static void Foreground(IntPtr h) {
    if (IsIconic(h)) ShowWindow(h, 9); // SW_RESTORE
    uint fg = GetWindowThreadProcessId(GetForegroundWindow(), IntPtr.Zero);
    uint cur = GetCurrentThreadId();
    AttachThreadInput(cur, fg, true);   // bypass foreground lock
    BringWindowToTop(h); SetForegroundWindow(h);
    AttachThreadInput(cur, fg, false);
  }
}
'@

$script:PageId = $null   # page id of the tab the session is currently bound to
$script:WorkerPageId = $null   # reused profile tab (created once per run)
# Native mode asks OpenCLI to foreground the window; Js mode omits it entirely
# so nothing steals focus (background-friendly).
$script:WindowArgs = @()
if ($ClickMode -eq 'Native') { $script:WindowArgs = @('--window', 'foreground') }
# Fast mode: poll snapshots every 400ms instead of 2s, and shrink the internal
# human-like waits to a few hundred ms. The official 15s pause between platform
# actions on the same account is still enforced (Wait-ServiceDelay below).
$script:PollMs = if ($Fast) { 400 } else { 2000 }
$script:LastActionAt = $null

function Wait-Human([int]$MinSec, [int]$MaxSec) {
    if ($Fast) {
        $ms = Get-Random -Minimum 200 -Maximum 701
        Write-Host "  .. wait ${ms}ms (fast)"
        Start-Sleep -Milliseconds $ms
        return
    }
    $s = if ($MaxSec -gt $MinSec) { Get-Random -Minimum $MinSec -Maximum ($MaxSec + 1) } else { $MinSec }
    Write-Host "  .. wait ${s}s"
    Start-Sleep -Seconds $s
}

function Wait-ServiceDelay {
    if (-not $script:LastActionAt) { return }
    $rem = [int][Math]::Ceiling(15 - ((Get-Date) - $script:LastActionAt).TotalSeconds)
    if ($rem -gt 0) {
        Write-Host "  .. service delay ${rem}s (15s between actions on this account)"
        Start-Sleep -Seconds $rem
    }
}

function Foreground-Chrome([string]$TitleLike) {
    $wins = Get-Process chrome -ErrorAction SilentlyContinue |
        Where-Object { $_.MainWindowTitle -like $TitleLike }
    foreach ($w in $wins) { [Win32Fg]::Foreground($w.MainWindowHandle) }
}

function Get-Snapshot {
    $raw = opencli @script:ProfileArgs browser state --session $Session 2>&1
    if ($LASTEXITCODE -ne 0) { throw "browser state failed: $raw" }
    return ($raw | ConvertFrom-Json).data.snapshot
}

# Poll until the page renders one of the expected markers (SPA load is not instant).
# If the bound tab suddenly went about:blank (automation container reset),
# reopen Tasks in that same tab and keep polling instead of timing out.
function Get-SnapshotUntil([string[]]$Patterns, [int]$TimeoutSec = 30) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    do {
        $snap = Get-Snapshot
        if ($snap -match '^url:\s*about:blank') {
            Write-Warning 'tab is about:blank, reopening tasks in this tab'
            $wasWorker = ($script:PageId -eq $script:WorkerPageId)
            $openRaw = opencli @script:ProfileArgs browser open $TasksUrl --session $Session @script:WindowArgs 2>&1 | Out-String
            try { $script:PageId = ($openRaw | ConvertFrom-Json).data.page } catch {}
            if ($wasWorker) { $script:WorkerPageId = $null }
            Start-Sleep -Milliseconds $script:PollMs
            continue
        }
        foreach ($p in $Patterns) { if ($snap -match $p) { return $snap } }
        Start-Sleep -Milliseconds $script:PollMs
    } while ((Get-Date) -lt $deadline)
    throw "timeout (${TimeoutSec}s) waiting for any of: $($Patterns -join ', ')"
}

# With >1 Chrome profiles connected, bare opencli commands can fail with
# "Multiple Browser Bridge profiles are connected" mid-run. Resolve ONE
# context explicitly (session owner > default > first connected) and pass
# --profile on every call from then on.
function Resolve-DefaultProfile {
    if ($script:ProfileArgs.Count -gt 0) { return }
    try {
        $list = opencli profile list 2>&1 | Out-String | ConvertFrom-Json
        $connected = @($list.data.profiles | Where-Object { $_.connected })
    } catch { return }
    if ($connected.Count -le 1) { return }
    $ctx = $null
    try {
        $sess = opencli browser session list 2>&1 | Out-String | ConvertFrom-Json
        $mine = @($sess.data.sessions | Where-Object { $_.session -eq $Session }) | Select-Object -First 1
        if ($mine) { $ctx = $mine.contextId }
    } catch {}
    if (-not $ctx) {
        $def = @($connected | Where-Object { $_.default }) | Select-Object -First 1
        $ctx = if ($def) { $def.contextId } else { $connected[0].contextId }
    }
    $script:ProfileArgs = @('--profile', $ctx)
    Write-Host "  multiple profiles connected, using $ctx for session $Session (pass -Profile to choose)"
}

function Select-Tab([string]$PageId, [string]$TitleLike) {
    if ($ClickMode -eq 'Native') { Foreground-Chrome $TitleLike }
    $null = opencli @script:ProfileArgs browser tab select $PageId --session $Session @script:WindowArgs 2>&1 | Out-String
    $script:PageId = $PageId
}

# Build a quote-free, space-free JS snippet that clicks the first button whose
# text matches (exact, then prefix, then contains). No spaces/quotes inside, so
# PowerShell passes it to opencli as a single argument without mangling.
function Get-JsClick([string]$Label) {
    if ($Label -eq 'Next page') {
        # Icon-only button: no text, match by aria-label instead.
        $btn = '98,117,116,116,111,110'
        $t = '78,101,120,116,32,112,97,103,101'               # "Next page"
        $aria = '97,114,105,97,45,108,97,98,101,108'          # "aria-label"
        $nf = '110,111,116,45,102,111,117,110,100'
        return "(()=>{e=[...document.querySelectorAll(String.fromCharCode($btn))];t=String.fromCharCode($t);a=String.fromCharCode($aria);b=e.find(x=>x.getAttribute(a)===t);if(!b)return String.fromCharCode($nf);b.scrollIntoView();b.click();return t})()"
    }
    $text = switch ($Label) {
        'Continue task'     { 'Task in progress' }
        'Check follow/again' { 'Check' }
        'Network Instagram' { 'Instagram' }
        'Type filter'       { 'Type' }
        'Type Follows'      { 'Follows' }
        default             { $Label }
    }
    $codes = (($text.ToCharArray() | ForEach-Object { [int]$_ }) -join ',')
    $btn = '98,117,116,116,111,110'          # "button"
    $nf = '110,111,116,45,102,111,117,110,100' # "not-found"
    return "(()=>{e=[...document.querySelectorAll(String.fromCharCode($btn))];t=String.fromCharCode($codes);b=e.find(x=>x.textContent.trim()===t)||e.find(x=>x.textContent.trim().startsWith(t))||e.find(x=>x.textContent.includes(t));if(!b)return String.fromCharCode($nf);b.scrollIntoView();b.click();return b.textContent.trim().slice(0,60)})()"
}

function Click-NativeByPattern([string]$Pattern, [string]$Label, [string]$TitleLike) {
    for ($attempt = 1; $attempt -le $MaxNativeRetries; $attempt++) {
        if ($ClickMode -eq 'Js') {
            $snap = Get-Snapshot
            if (-not [regex]::Match($snap, $Pattern, 'Singleline').Success) {
                if ($attempt -lt $MaxNativeRetries) { Start-Sleep -Milliseconds $script:PollMs; continue }
                throw "pattern not found for ${Label}: $Pattern"
            }
            if ($script:PageId) { Select-Tab $script:PageId $TitleLike }
            $js = Get-JsClick $Label
            $out = opencli @script:ProfileArgs browser eval --session $Session $js 2>&1 | Out-String
            if ($LASTEXITCODE -eq 0 -and $out -match '"ok":\s*true' -and $out -notmatch 'not-found') {
                Write-Host "  clicked (JS) ${Label}"
                return
            }
            Write-Warning "JS click ${Label} attempt $attempt failed: $($out.Trim())"
            Start-Sleep -Milliseconds $script:PollMs
            continue
        }
        $snap = Get-Snapshot
        $m = [regex]::Match($snap, $Pattern, 'Singleline')
        if (-not $m.Success) {
            if ($attempt -lt $MaxNativeRetries) { Start-Sleep -Milliseconds $script:PollMs; continue }
            throw "pattern not found for ${Label}: $Pattern"
        }
        $ref = $m.Groups[1].Value
        if ($script:PageId) { Select-Tab $script:PageId $TitleLike }
        $out = opencli @script:ProfileArgs browser click $ref --session $Session @script:WindowArgs 2>&1 | Out-String
        if ($LASTEXITCODE -eq 0 -and $out -match '"clicked":\s*true') {
            Write-Host "  clicked ${Label} (ref $ref)"
            return
        }
        Write-Warning "native click ${Label} attempt $attempt failed: $($out.Trim())"
        Foreground-Chrome $TitleLike
        Start-Sleep -Milliseconds 800
        if ($attempt -eq $MaxNativeRetries -and $PromptOnHidden) {
            $ans = Read-Host "Bring the Chrome window to the front/uncovered, then press Enter (q=quit)"
            if ($ans -eq 'q') { throw 'aborted by user' }
            $attempt = 0  # retry until it lands (pattern re-read each time)
        }
    }
    throw "click (${ClickMode}) ${Label} failed after $MaxNativeRetries attempts - re-run the script to resume"
}

# Precondition before picking a new task: Networks = Instagram, Type = Follows.
# Without this, a reload resets the filters to All and other task types (TikTok,
# Likes, comments) slip into the selection and error out. Skipped while a task
# is in progress, which must be resumed first.
function Ensure-Filters {
    $checkPatLocal = 'Check (my follow|again)'
    $snap = Get-SnapshotUntil @($checkPatLocal, 'Task in progress', 'All places are taken', 'On review', '\]<button>Start', '<h2>Instagram</h2>', '<h2>All networks</h2>') 30
    if ($snap -match $checkPatLocal -or $snap -match 'Task in progress') {
        Write-Host '  filters skipped (task in progress)'
        return
    }
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        $networkOk = $snap -match '<h2>Instagram</h2>'
        $typeOk = $snap -match '<span>Type</span>\s*<b>Follows</b>'
        if ($networkOk -and $typeOk) {
            Write-Host '  filters: Instagram + Follows'
            return
        }
        if (-not $networkOk) {
            Click-NativeByPattern '\[(\d+)\]<button />[\s\S]{0,120}<b>Instagram</b>' 'Network Instagram' '*PR.SOCIAL*'
            Wait-Human 2 4
        }
        if (-not $typeOk) {
            Click-NativeByPattern '\[(\d+)\]<button />\s+<span>Type</span>' 'Type filter' '*PR.SOCIAL*'
            Wait-Human 1 3
            Click-NativeByPattern '\[(\d+)\]<button />\s+<b>Follows</b>' 'Type Follows' '*PR.SOCIAL*'
            Wait-Human 2 4
        }
        $snap = Get-SnapshotUntil @('<h2>Instagram</h2>', '<h2>All networks</h2>') 20
    }
    throw 'filters not set to Instagram + Follows after 3 attempts'
}

function Complete-OneTask {
    # After a failed first check the button reads "Check again" instead of
    # "Check my follow" - accept both labels everywhere.
    $checkPat = 'Check (my follow|again)'
    Ensure-Filters
    # Selection loop: pick a task that can actually be started. A resumed
    # in-progress task (Continue card / Check button) always wins over Start
    # buttons of other tasks in the list detail - never Start a new task while
    # one is in progress. "All places are taken" (only a Next task button) and
    # "On review" both mean: click Next task and inspect the next selection.
    $ready = $false
    $takenStreak = 0
    for ($sel = 1; $sel -le 30 -and -not $ready; $sel++) {
        $snap = Get-SnapshotUntil @($checkPat, 'Task in progress', 'All places are taken', 'On review', 'Could not start the task', '\]<button>Start') 30
        if ($snap -match $checkPat) {
            $ready = $true
        } elseif ($snap -match 'Task in progress') {
            Click-NativeByPattern '\[(\d+)\]<button />[\s\S]{0,300}Continue' 'Continue task' '*PR.SOCIAL*'
            Wait-Human 2 4
            $snap = Get-SnapshotUntil @($checkPat) 20
            $ready = $true
        } elseif ($snap -match 'All places are taken') {
            $takenStreak++
            if ($takenStreak -ge 4) {
                Write-Host '  all places taken 4x in a row, moving to next page'
                try {
                    Click-NativeByPattern '\[(\d+)\]<button aria-label=Next page' 'Next page' '*PR.SOCIAL*'
                } catch {
                    Write-Warning "next page click failed: $($_.Exception.Message)"
                }
                $takenStreak = 0
                Wait-Human 3 6
            } else {
                Write-Host "  all places taken for this task ($takenStreak/4), trying Next task"
                Click-NativeByPattern '\[(\d+)\]<button />\s+Next task' 'Next task' '*PR.SOCIAL*'
                Wait-Human 3 6
            }
        } elseif ($snap -match 'On review') {
            Click-NativeByPattern '\[(\d+)\]<button />\s+Next task' 'Next task' '*PR.SOCIAL*'
            Wait-Human 3 6
        } elseif ($snap -match 'Could not start the task') {
            Write-Host '  start failed (connection), clicking Try again'
            Click-NativeByPattern '\[(\d+)\]<button[^>]*>[\s\S]{0,30}Try again' 'Try again' '*PR.SOCIAL*'
            Wait-Human 3 6
        } elseif ($snap -match '\[(\d+)\]<button>Start') {
            Click-NativeByPattern '\[(\d+)\]<button>Start' 'Start' '*PR.SOCIAL*'
            Wait-Human 3 6
            try {
                $snap = Get-SnapshotUntil @('www\.instagram\.com', 'www\.tiktok\.com', 'All places are taken', 'Could not start the task') 15
                if ($snap -match 'All places are taken') {
                    Write-Host '  places ran out right after Start, trying Next task'
                    continue
                }
                if ($snap -match 'Could not start the task') {
                    Write-Host '  start failed (connection), clicking Try again'
                    Click-NativeByPattern '\[(\d+)\]<button[^>]*>[\s\S]{0,30}Try again' 'Try again' '*PR.SOCIAL*'
                    Wait-Human 3 6
                    continue
                }
            } catch {
                $snap = Get-Snapshot   # link may just be slow; Stage 4 polls again
            }
            $ready = $true
        }
    }
    if (-not $ready) { throw 'no available task found after 30 selections' }
    # Profile link revealed by Start (poll: it renders a few seconds after Start)
    $snap = Get-SnapshotUntil @('www\.instagram\.com', 'www\.tiktok\.com') 20
    $lm = [regex]::Match($snap, 'href=(https://(?:www\.)?(?:instagram\.com|tiktok\.com)[^\s>]+)>www\.', 'Singleline')
    if (-not $lm.Success) { throw 'profile link not found after Start' }
    $profileUrl = $lm.Groups[1].Value
    Write-Host "  profile: $profileUrl"
    $prPageId = $script:PageId
    if (-not $prPageId) {
        $prPageId = (opencli @script:ProfileArgs browser tab list --session $Session | ConvertFrom-Json).data[0].page
        $script:PageId = $prPageId
    }

    # Stage 5: ONE dedicated worker tab, created once per run and overwritten
    # (navigated) with each profile URL. The pr.social tab stays loaded the
    # whole time, so there are only ever 2 tabs however many tasks run.
    if ($script:WorkerPageId) {
        $null = opencli @script:ProfileArgs browser tab select $script:WorkerPageId --session $Session @script:WindowArgs 2>&1 | Out-String
        if ($LASTEXITCODE -ne 0) {
            Write-Warning 'worker tab select failed; creating a new worker tab'
            $script:WorkerPageId = $null
        }
    }
    if (-not $script:WorkerPageId) {
        $newRaw = opencli @script:ProfileArgs browser tab new $profileUrl --session $Session 2>&1 | Out-String
        if ($LASTEXITCODE -ne 0) { throw "create worker tab failed: $newRaw" }
        try { $script:WorkerPageId = ($newRaw | ConvertFrom-Json).data.page } catch { throw "worker tab page id missing: $newRaw" }
    } else {
        $navRaw = opencli @script:ProfileArgs browser open $profileUrl --session $Session @script:WindowArgs 2>&1 | Out-String
        if ($LASTEXITCODE -ne 0) { throw "navigate worker tab to profile failed: $navRaw" }
        try { $script:WorkerPageId = ($navRaw | ConvertFrom-Json).data.page } catch {}
    }
    $script:PageId = $script:WorkerPageId
    $snap = Get-SnapshotUntil @('<div>Follow</div>', '<div>Following</div>') 15
    if ($snap -match '<div>Following</div>') {
        Write-Host '  already following, skipping Follow click'
    } else {
        Wait-ServiceDelay
        Click-NativeByPattern '\[(\d+)\]<button />[\s\S]{0,120}<div>Follow</div>' 'Follow' '*Instagram*'
        $script:LastActionAt = Get-Date
        try { $snap = Get-SnapshotUntil @('<div>Following</div>') 10 } catch { throw 'Follow click did not turn into Following' }
        Write-Host '  now Following'
    }

    # Stage 6: switch back to the still-loaded pr.social tab (worker tab kept
    # for the next profile). Detail is intact, so Check is normally direct;
    # the Continue branch is only a fallback if the detail somehow reset.
    Wait-Human 2 4
    Write-Host '  switching back to pr.social tab (worker tab kept for reuse)'
    $sel = opencli @script:ProfileArgs browser tab select $prPageId --session $Session @script:WindowArgs 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "tab select back failed ($sel); reopening tasks in current tab"
        $openRaw = opencli @script:ProfileArgs browser open $TasksUrl --session $Session @script:WindowArgs 2>&1 | Out-String
        try { $script:PageId = ($openRaw | ConvertFrom-Json).data.page } catch {}
        $script:WorkerPageId = $null   # worker tab now shows tasks; recreate next time
        Wait-Human 3 5
    } else {
        $script:PageId = $prPageId
    }
    $snap = Get-SnapshotUntil @($checkPat, 'Task in progress') 30
    if ($snap -notmatch $checkPat -and $snap -match 'Task in progress') {
        Click-NativeByPattern '\[(\d+)\]<button />[\s\S]{0,300}Continue' 'Continue task' '*PR.SOCIAL*'
        Wait-Human 2 4
        $snap = Get-SnapshotUntil @($checkPat) 20
    }
    if ($ClickMode -eq 'Native') {
        Foreground-Chrome '*PR.SOCIAL*'
        Start-Sleep -Milliseconds 800
    }

    # Stage 7: Check my follow -> On review (auto-retry up to 3 cycles:
    # verification sometimes takes longer than a single wait to render)
    $snap = Get-SnapshotUntil @($checkPat, 'On review') 20
    for ($try = 1; $try -le 3; $try++) {
        if ($snap -match 'On review') { break }
        if ($snap -match $checkPat) {
            Click-NativeByPattern '\[(\d+)\]<button>Check (my follow|again)' 'Check follow/again' '*PR.SOCIAL*'
            Wait-Human 2 4
        } else {
            Write-Warning "check try $try`: no Check button / On review yet, waiting"
        }
        try {
            $snap = Get-SnapshotUntil @('On review') 15
            break
        } catch {
            Write-Warning "check try $try`: On review not seen yet"
            $snap = Get-Snapshot
            if ($try -lt 3) { Wait-Human 3 6 }
        }
    }
    if ($snap -notmatch 'On review') { throw 'expected On review after Check my follow (3 retries)' }
    Write-Host '  task submitted -> On review'
}

# --- run ---
Resolve-DefaultProfile
$openOut = opencli @script:ProfileArgs browser open $TasksUrl --session $Session @script:WindowArgs 2>&1 | Out-String
Start-Sleep -Milliseconds $script:PollMs
$script:PageId = ($openOut | ConvertFrom-Json).data.page

for ($i = 1; $i -le $Count; $i++) {
    Write-Host "== task $i / $Count =="
    $done = $false
    for ($attempt = 1; $attempt -le 3 -and -not $done; $attempt++) {
        try {
            Complete-OneTask
            $done = $true
        } catch {
            Write-Warning "task $i attempt $attempt failed: $($_.Exception.Message)"
            if ($attempt -lt 3) {
                # Recover: rebind the session to the tasks page, then retry the
                # same task (stage detection resumes wherever the page is).
                $openOut = opencli @script:ProfileArgs browser open $TasksUrl --session $Session @script:WindowArgs 2>&1 | Out-String
                try { $script:PageId = ($openOut | ConvertFrom-Json).data.page } catch {}
                Wait-Human 3 6
            }
        }
    }
    if (-not $done) { throw "task $i failed after 3 attempts - re-run the script to resume" }
    if ($i -lt $Count) { Wait-Human 8 15 }
}
Write-Host "done: $Count task(s) submitted (On review)"
if ($DoneFile) { Set-Content -Path $DoneFile -Value 'ok' -Encoding ascii }
