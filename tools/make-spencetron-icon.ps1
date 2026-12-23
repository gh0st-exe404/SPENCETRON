# Generates the SPENCETRON app icon (Interspence Solutions logo palette: orange #EE9E20,
# arcs in light warm gray #D0D3D7 on a charcoal #16181B tile with a faint #58595B grid).
# Writes a multi-size .ico (16..256) to SpencetronDesktop\app.ico.
param([string]$Out = (Join-Path (Split-Path $PSScriptRoot -Parent) 'SpencetronDesktop\app.ico'))
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase

function Color([string]$hex) { [System.Windows.Media.ColorConverter]::ConvertFromString($hex) }

function Draw-Arc($dc, $pen, [double]$x0, [double]$y0, [double]$x1, [double]$y1, [double]$r, [bool]$large) {
  $geo = New-Object System.Windows.Media.StreamGeometry
  $ctx = $geo.Open()
  $ctx.BeginFigure((New-Object System.Windows.Point($x0, $y0)), $false, $false)
  $ctx.ArcTo((New-Object System.Windows.Point($x1, $y1)), (New-Object System.Windows.Size($r, $r)), 0, $large,
             [System.Windows.Media.SweepDirection]::Clockwise, $true, $true)
  $ctx.Close()
  $dc.DrawGeometry($null, $pen, $geo)
}

function New-LogoDrawing([double]$s) {
  $dv = New-Object System.Windows.Media.DrawingVisual
  $dc = $dv.RenderOpen()
  $dc.PushTransform((New-Object System.Windows.Media.ScaleTransform(($s / 64.0), ($s / 64.0))))

  # charcoal tile
  $bg = New-Object System.Windows.Media.SolidColorBrush((Color '#16181b'))
  $dc.DrawRoundedRectangle($bg, $null, (New-Object System.Windows.Rect(0, 0, 64, 64)), 13, 13)

  # faint gray grid (brand gray #58595B)
  $gridBrush = New-Object System.Windows.Media.SolidColorBrush([System.Windows.Media.Color]::FromArgb(85, 88, 89, 91))
  $gridPen = New-Object System.Windows.Media.Pen($gridBrush, 0.8)
  foreach ($y in 53, 59.5) { $dc.DrawLine($gridPen, (New-Object System.Windows.Point(0, $y)), (New-Object System.Windows.Point(64, $y))) }
  foreach ($x in 18, 32, 46) { $dc.DrawLine($gridPen, (New-Object System.Windows.Point($x, 42)), (New-Object System.Windows.Point($x, 64))) }

  # SPENCETRON mark: two arcs + orange dot and bar (Interspence Solutions logo based)
  $light = New-Object System.Windows.Media.SolidColorBrush((Color '#d0d3d7'))
  $arcPen = New-Object System.Windows.Media.Pen($light, 5)
  $arcPen.StartLineCap = [System.Windows.Media.PenLineCap]::Round
  $arcPen.EndLineCap = [System.Windows.Media.PenLineCap]::Round
  Draw-Arc $dc $arcPen 22.04 30.36 44.8 24.26 13 $true
  Draw-Arc $dc $arcPen 41.96 33.64 19.2 39.74 13 $true

  $orange = New-Object System.Windows.Media.SolidColorBrush((Color '#ee9e20'))
  $dc.DrawEllipse($orange, $null, (New-Object System.Windows.Point(32, 21.5)), 5.6, 5.6)
  $dc.DrawRoundedRectangle($orange, $null, (New-Object System.Windows.Rect(29.2, 30, 5.6, 20)), 2, 2)

  $dc.Pop()
  $dc.Close()
  return $dv
}

$sizes = 16, 24, 32, 48, 64, 256
$frames = New-Object System.Collections.Generic.List[byte[]]
foreach ($s in $sizes) {
  $dv = New-LogoDrawing $s
  $rtb = New-Object System.Windows.Media.Imaging.RenderTargetBitmap($s, $s, 96, 96, [System.Windows.Media.PixelFormats]::Pbgra32)
  $rtb.Render($dv)
  $enc = New-Object System.Windows.Media.Imaging.PngBitmapEncoder
  $enc.Frames.Add([System.Windows.Media.Imaging.BitmapFrame]::Create($rtb))
  $ms = New-Object System.IO.MemoryStream
  $enc.Save($ms)
  $frames.Add($ms.ToArray())
  $ms.Dispose()
}

$dir = Split-Path $Out -Parent
if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
$fs = [System.IO.File]::Create($Out)
$bw = New-Object System.IO.BinaryWriter($fs)
$bw.Write([uint16]0); $bw.Write([uint16]1); $bw.Write([uint16]$frames.Count)
$offset = 6 + 16 * $frames.Count
for ($i = 0; $i -lt $frames.Count; $i++) {
  $s = $sizes[$i]
  $dim = if ($s -ge 256) { 0 } else { $s }
  $bw.Write([byte]$dim); $bw.Write([byte]$dim); $bw.Write([byte]0); $bw.Write([byte]0)
  $bw.Write([uint16]1); $bw.Write([uint16]32)
  $bw.Write([uint32]$frames[$i].Length); $bw.Write([uint32]$offset)
  $offset += $frames[$i].Length
}
foreach ($f in $frames) { $bw.Write($f) }
$bw.Flush(); $bw.Dispose(); $fs.Dispose()
Write-Output "icon written: $Out ($((Get-Item $Out).Length) bytes, $($frames.Count) sizes)"
