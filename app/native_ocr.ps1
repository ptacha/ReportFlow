# SPDX-License-Identifier: AGPL-3.0-only
# Windows PowerShell 5.1 WinRT bridge, adapted from RefFlow 0.3.4.
param([Parameter(Mandatory=$true)][string]$RequestFile)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

function Write-Reply($Value) {
    [Console]::Out.WriteLine((ConvertTo-Json -InputObject $Value -Compress -Depth 8))
}

function Get-OcrLanguageCandidates($Profiles) {
    foreach ($preferred in @('de-DE', 'en-US')) {
        $primary = $preferred.Split('-')[0]
        $Profiles | Where-Object { $_.LanguageTag -eq $preferred }
        $Profiles | Where-Object { $_.LanguageTag -ne $preferred -and $_.LanguageTag.Split('-')[0] -eq $primary }
    }
}

try {
    $request = [IO.File]::ReadAllText($RequestFile, [Text.Encoding]::UTF8) | ConvertFrom-Json
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapPixelFormat,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapAlphaMode,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
    $rotations = $request.bitmapRotations
    if ($null -ne $rotations) {
        $null = [Windows.Graphics.Imaging.BitmapTransform,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
        $null = [Windows.Graphics.Imaging.BitmapRotation,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
        $null = [Windows.Graphics.Imaging.ExifOrientationMode,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
        $null = [Windows.Graphics.Imaging.ColorManagementMode,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
    }

    $available = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages)
    $engine = $null
    foreach ($candidate in (Get-OcrLanguageCandidates $available)) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($candidate)
        if ($null -ne $engine) { break }
    }
    if ($null -eq $engine) {
        Write-Reply @{ ok = $false; kind = 'language'; languages = @($available | ForEach-Object { $_.LanguageTag }) }
        exit 0
    }
    $language = $engine.RecognizerLanguage.LanguageTag
    $maxSide = [Windows.Media.Ocr.OcrEngine]::MaxImageDimension

    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $parameters = $_.GetParameters()
        $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and
        $_.GetGenericArguments().Length -eq 1 -and $parameters.Length -eq 1 -and
        $parameters[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    if ($null -eq $asTask) { throw 'Windows-Texterkennung konnte nicht gestartet werden.' }
    $decoderTask = $asTask.MakeGenericMethod([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmapTask = $asTask.MakeGenericMethod([Windows.Graphics.Imaging.SoftwareBitmap])
    $recognitionTask = $asTask.MakeGenericMethod([Windows.Media.Ocr.OcrResult])

    function Wait-OcrOperation($Operation, [Reflection.MethodInfo]$TaskMethod) {
        $task = $TaskMethod.Invoke($null, @($Operation))
        $task.Wait()
        return $task.Result
    }

    $grayHelperLoaded = $null
    $pages = [System.Collections.Generic.List[object]]::new()
    $fileIndex = 0
    foreach ($file in $request.files) {
        $rotation = if ($null -ne $rotations) { [int]$rotations[$fileIndex] } else { 0 }
        $fileIndex++
        $source = $null
        $stream = $null
        $bitmap = $null
        $result = $null
        try {
            $alpha = [Windows.Graphics.Imaging.BitmapAlphaMode]::Ignore
            if ([IO.Path]::GetExtension($file) -ieq '.bmp') {
                if ($null -eq $grayHelperLoaded) {
                    $grayHelperLoaded = $false
                    try {
                        $library = Join-Path $PSScriptRoot 'GrayBmpReader.dll'
                        if (Test-Path -LiteralPath $library -PathType Leaf) {
                            Add-Type -LiteralPath $library
                            $grayHelperLoaded = $true
                        }
                    } catch {
                        # Continue with the ordinary decoder.
                    }
                }
                if ($grayHelperLoaded) {
                    $gray = $null
                    $buffer = $null
                    try {
                        $gray = [ReportFlow.Ocr.GrayBmpReader]::TryRead($file, $rotation, $maxSide)
                        if ($null -ne $gray) {
                            $bitmap = [Windows.Graphics.Imaging.SoftwareBitmap]::new(
                                [Windows.Graphics.Imaging.BitmapPixelFormat]::Gray8,
                                $gray.Width, $gray.Height, $alpha)
                            $buffer = [System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions]::AsBuffer(
                                [byte[]]$gray.Pixels)
                            $bitmap.CopyFromBuffer($buffer)
                            $bitmap.DpiX = $gray.Dpi
                            $bitmap.DpiY = $gray.Dpi
                            $result = Wait-OcrOperation ($engine.RecognizeAsync($bitmap)) $recognitionTask
                        }
                    } catch {
                        # Retry the original decoder and recognition path.
                    } finally {
                        $buffer = $null
                        $gray = $null
                    }
                }
            }
            if ($null -eq $result) {
                if ($null -ne $bitmap) { ([IDisposable]$bitmap).Dispose(); $bitmap = $null }
                $source = [IO.File]::OpenRead($file)
                $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($source)
                $decoder = Wait-OcrOperation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) $decoderTask
                $format = [Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8
                if ($rotation -ne 0) {
                    $transform = [Windows.Graphics.Imaging.BitmapTransform]::new()
                    $transform.Rotation = [Windows.Graphics.Imaging.BitmapRotation]([int]($rotation / 90))
                    $operation = $decoder.GetSoftwareBitmapAsync($format, $alpha, $transform,
                        [Windows.Graphics.Imaging.ExifOrientationMode]::IgnoreExifOrientation,
                        [Windows.Graphics.Imaging.ColorManagementMode]::DoNotColorManage)
                } else {
                    $operation = $decoder.GetSoftwareBitmapAsync($format, $alpha)
                }
                $bitmap = Wait-OcrOperation $operation $bitmapTask
                $result = Wait-OcrOperation ($engine.RecognizeAsync($bitmap)) $recognitionTask
            }
            $lines = [System.Collections.Generic.List[object]]::new()
            foreach ($line in $result.Lines) {
                $left = [double]::PositiveInfinity
                $top = [double]::PositiveInfinity
                $right = 0
                $bottom = 0
                if ($request.wordPositions) { $words = [System.Collections.Generic.List[object]]::new() }
                foreach ($word in $line.Words) {
                    $rect = $word.BoundingRect
                    $left = [Math]::Min($left, $rect.X)
                    $top = [Math]::Min($top, $rect.Y)
                    $right = [Math]::Max($right, $rect.X + $rect.Width)
                    $bottom = [Math]::Max($bottom, $rect.Y + $rect.Height)
                    if ($request.wordPositions) {
                        $words.Add(@{ text = $word.Text; box = @($rect.X, $rect.Y, ($rect.X + $rect.Width), ($rect.Y + $rect.Height)) })
                    }
                }
                if ($right -gt $left -and $bottom -gt $top) {
                    $entry = @{ text = $line.Text; box = @($left, $top, $right, $bottom) }
                    if ($request.wordPositions) { $entry.words = $words.ToArray() }
                    $lines.Add($entry)
                }
            }
            $page = @{ lines = $lines.ToArray() }
            if ($request.textAngle) { $page.textAngle = $result.TextAngle }
            $pages.Add($page)
        } catch {
            $pages.Add(@{ error = $_.Exception.GetBaseException().Message })
        } finally {
            if ($null -ne $bitmap) { ([IDisposable]$bitmap).Dispose() }
            if ($null -ne $stream) { ([IDisposable]$stream).Dispose() }
            if ($null -ne $source) { $source.Dispose() }
        }
    }
    Write-Reply @{ ok = $true; language = $language; maxSide = $maxSide; bitmapRotation = $true; pages = $pages.ToArray() }
} catch {
    Write-Reply @{ ok = $false; kind = 'system'; detail = $_.Exception.GetBaseException().Message }
}
