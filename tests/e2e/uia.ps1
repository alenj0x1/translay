# UI Automation of the desktop app for tests/e2e/desktop.py (read-only: it searches, it doesn't click).
#   pwsh -File uia.ps1 windows <pid>          the process's top-level windows: hwnd, visible, rectangle, title
#   pwsh -File uia.ps1 find <pid> <id|name>   the element with that AutomationId (or that name) in the main window:
#                                             its rectangle in screen pixels, or nothing
#   pwsh -File uia.ps1 names <pid>            the names of the main window's buttons
# Output: JSON on one line. A read that fails (the tree is being rebuilt) gives [] / null, not an error.
param([string]$Mode, [int]$ProcessId, [string]$Target = "")
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes

function Get-Tops([int]$procId) {
  $cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ProcessIdProperty, $procId)
  [System.Windows.Automation.AutomationElement]::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)
}

function Get-Main([int]$procId) {
  # the main window: the largest visible one (the subtitle strip is short and wide)
  $best = $null; $area = 0
  foreach ($w in (Get-Tops $procId)) {
    $r = $w.Current.BoundingRectangle
    if ($w.Current.IsOffscreen -or $r.IsEmpty) { continue }
    $a = $r.Width * $r.Height
    if ($a -gt $area -and $r.Height -gt 300) { $best = $w; $area = $a }
  }
  $best
}

try {
  switch ($Mode) {
    "windows" {
      $out = foreach ($w in (Get-Tops $ProcessId)) {
        $r = $w.Current.BoundingRectangle
        [pscustomobject]@{ hwnd = $w.Current.NativeWindowHandle; visible = -not $w.Current.IsOffscreen; title = $w.Current.Name
                           x = [int]$r.X; y = [int]$r.Y; w = [int]$r.Width; h = [int]$r.Height }
      }
      ConvertTo-Json -Compress -InputObject @($out)
    }
    "find" {
      $main = Get-Main $ProcessId
      if (-not $main) { "null"; break }
      $byId = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty, $Target)
      $byName = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, $Target)
      $either = New-Object System.Windows.Automation.OrCondition($byId, $byName)
      $e = $main.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $either)
      if (-not $e) { "null"; break }
      $r = $e.Current.BoundingRectangle
      ConvertTo-Json -Compress -InputObject ([pscustomobject]@{ name = $e.Current.Name; x = [int]$r.X; y = [int]$r.Y; w = [int]$r.Width; h = [int]$r.Height
                                                                 main = $main.Current.NativeWindowHandle })
    }
    "names" {
      $main = Get-Main $ProcessId
      if (-not $main) { "[]"; break }
      $btn = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)
      $names = foreach ($e in $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $btn)) { $e.Current.Name }
      ConvertTo-Json -Compress -InputObject @($names | Where-Object { $_ })
    }
  }
} catch {
  if ($Mode -eq "find") { "null" } else { "[]" }
}
