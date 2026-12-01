<#
.SYNOPSIS
    Generate the standalone learning-project Keil file from the local N32 SDK example.
.DESCRIPTION
    The SDK is a separately licensed dependency and is not included in this repository.
    This script reuses the installed SDK example's target configuration, rewrites source
    paths to the repository SDK directory, and points Modbus TCP at mcu/app/.
#>
[CmdletBinding()]
param(
    [string]$RepositoryRoot = ''
)

$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($RepositoryRoot)) {
    $RepositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
}
$sdkExample = Join-Path $RepositoryRoot 'vendor/N32H49x_Library/projects/n32h49x_EVAL/examples/ETH/Modbus_TCP'
$sdkProjectDirectory = Join-Path $sdkExample 'MDK-ARM'
$sdkProjectFile = Join-Path $sdkProjectDirectory 'project.uvprojx'
$outputDirectory = Join-Path $RepositoryRoot 'mcu'
$outputFile = Join-Path $outputDirectory 'N32H497_ETH.uvprojx'
$sdkAppSource = Join-Path $sdkExample 'src/modbus_tcp.c'
$projectAppSource = Join-Path $outputDirectory 'app/modbus_tcp.c'

if (-not (Test-Path -LiteralPath $sdkProjectFile)) {
    throw "N32 SDK project not found: $sdkProjectFile. Install the licensed SDK under vendor/N32H49x_Library first."
}
if (-not (Test-Path -LiteralPath $projectAppSource)) {
    throw "Application source not found: $projectAppSource. Check out this repository's mcu/app directory."
}

function Get-RelativeWindowsPath([string]$BaseDirectory, [string]$TargetPath) {
    $baseUri = [Uri]($BaseDirectory.TrimEnd('\') + '\')
    $targetUri = [Uri]([IO.Path]::GetFullPath($TargetPath))
    return [Uri]::UnescapeDataString($baseUri.MakeRelativeUri($targetUri).ToString()).Replace('/', '\')
}

function Resolve-ProjectPath([string]$ProjectDirectory, [string]$RelativePath) {
    return [IO.Path]::GetFullPath((Join-Path $ProjectDirectory $RelativePath))
}

[xml]$project = Get-Content -LiteralPath $sdkProjectFile -Raw

# Keil resolves each project source path from the directory containing the .uvprojx.
foreach ($fileNode in $project.SelectNodes('//FilePath')) {
    $resolvedFile = Resolve-ProjectPath $sdkProjectDirectory $fileNode.InnerText
    if ($resolvedFile -eq [IO.Path]::GetFullPath($sdkAppSource)) {
        $resolvedFile = [IO.Path]::GetFullPath($projectAppSource)
    }
    $fileNode.InnerText = Get-RelativeWindowsPath $outputDirectory $resolvedFile
}

# Preserve the SDK headers and add the app folder so SDK main.c finds modbus_tcp.h.
$includeNode = $project.SelectSingleNode('//TargetArmAds/Cads/VariousControls/IncludePath')
$includePaths = @()
foreach ($includePath in ($includeNode.InnerText -split ';')) {
    if ($includePath.Trim().Length -gt 0) {
        $resolvedInclude = Resolve-ProjectPath $sdkProjectDirectory $includePath.Trim()
        $includePaths += Get-RelativeWindowsPath $outputDirectory $resolvedInclude
    }
}
$includePaths += '.\app'
$includeNode.InnerText = $includePaths -join ';'

# Give the generated target and app group names that are recognizable to a learner.
$outputName = $project.SelectSingleNode('//TargetCommonOption/OutputName')
$outputName.InnerText = 'N32H497_ZHM22'
foreach ($commandNode in $project.SelectNodes('//UserProg1Name')) {
    $commandNode.InnerText = $commandNode.InnerText.Replace('MSP_Board_Modbus', 'N32H497_ZHM22')
}
foreach ($group in $project.SelectNodes('//Group')) {
    switch ($group.GroupName) {
        'APP' { $group.GroupName = 'Application - ZHM22 Modbus TCP' }
        'USER' { $group.GroupName = 'N32 SDK Example - main and interrupts' }
        'ETH\bsp' { $group.GroupName = 'N32 SDK Example - Ethernet BSP' }
        'FWLB' { $group.GroupName = 'N32 SDK - peripheral drivers' }
    }
}

# Keil accepts UTF-8 XML; write without a BOM to match the SDK project format.
$writerSettings = New-Object System.Xml.XmlWriterSettings
$writerSettings.Encoding = New-Object System.Text.UTF8Encoding($false)
$writerSettings.Indent = $true
$writerSettings.IndentChars = '  '
$writerSettings.NewLineChars = [Environment]::NewLine
$writerSettings.NewLineHandling = [System.Xml.NewLineHandling]::Replace
$writer = [System.Xml.XmlWriter]::Create($outputFile, $writerSettings)
try {
    $project.Save($writer)
}
finally {
    $writer.Dispose()
}

Write-Output "Generated $outputFile"

