# The disposable window of desktop_acceptance.py on Windows. See desktop_acceptance_window.py:
# the same controls under the same names, and the same lines in the log file.
param([Parameter(Mandatory)][string]$Title, [Parameter(Mandatory)][string]$Log)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

$utf8 = New-Object System.Text.UTF8Encoding $false
function Write-Event([hashtable]$what) {
    [System.IO.File]::AppendAllText($Log, (ConvertTo-Json $what -Compress) + "`n", $utf8)
}

$form = New-Object System.Windows.Forms.Form
$form.Text = $Title
$form.ClientSize = New-Object System.Drawing.Size 360, 420
$form.KeyPreview = $true
$form.Add_KeyDown({ Write-Event @{ event = 'key'; key = $_.KeyCode.ToString() } })
$form.Add_Shown({ Write-Event @{ event = 'ready' } })

$script:row = 10
function Add-Control($control, [string]$name) {
    $control.Name = $name
    $control.AccessibleName = $name
    $control.SetBounds(20, $script:row, 320, 40)
    $script:row += 55
    $form.Controls.Add($control)
}

$save = New-Object System.Windows.Forms.Button
$save.Text = 'Save'
$save.Add_Click({ Write-Event @{ event = 'clicked'; name = 'Save' } })
Add-Control $save 'Save'

$field = New-Object System.Windows.Forms.TextBox
$field.Add_TextChanged({ Write-Event @{ event = 'text'; value = $this.Text } })
Add-Control $field 'Title'

$slider = New-Object System.Windows.Forms.TrackBar
$slider.Maximum = 100
$slider.Add_ValueChanged({ Write-Event @{ event = 'value'; value = $this.Value } })
Add-Control $slider 'Volume'

$lines = New-Object System.Windows.Forms.ListBox
foreach ($n in 0..199) { [void]$lines.Items.Add("Line $n") }
Add-Control $lines 'Lines'
$script:top = 0
$watch = New-Object System.Windows.Forms.Timer
$watch.Interval = 100
$watch.Add_Tick({
    if ($lines.TopIndex -ne $script:top) {
        $script:top = $lines.TopIndex
        Write-Event @{ event = 'scrolled'; down = ($script:top -gt 0) }
    }
})
$watch.Start()

$script:places = @()
foreach ($name in 'Pad', 'Card', 'Tray') {
    $place = New-Object System.Windows.Forms.Label
    $place.Text = $name
    $place.BorderStyle = 'FixedSingle'
    $place.TextAlign = 'MiddleCenter'
    $place.Add_MouseDown({
        Write-Event @{ event = 'pressed'; name = $this.Text; button = $_.Button.ToString().ToLower(); count = $_.Clicks }
    })
    $place.Add_MouseUp({
        $at = [System.Windows.Forms.Cursor]::Position
        $on = ''
        foreach ($one in $script:places) {
            if ($one.RectangleToScreen($one.ClientRectangle).Contains($at)) { $on = $one.Text }
        }
        Write-Event @{ event = 'released'; name = $this.Text; on = $on; button = $_.Button.ToString().ToLower() }
    })
    Add-Control $place $name
    $script:places += $place
}
[System.Windows.Forms.Application]::Run($form)
