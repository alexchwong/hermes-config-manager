$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $project 'hermes-config-manager-windows.ps1'), [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw ($parseErrors | Out-String) }

$mergeAst = $ast.Find({ param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Merge-Mirrored'
}, $true)
. ([scriptblock]::Create($mergeAst.Extent.Text))

$before = "# example`r`n[wsl2]`r`nmemory=8GB`r`nnetworkingMode = NAT  ; note`r`n"
$expected = "# example`r`n[wsl2]`r`nmemory=8GB`r`nnetworkingMode = mirrored  ; note`r`n"
$result = Merge-Mirrored $before
if ($result -cne $expected) { throw 'The mirrored setting changed unrelated content or formatting.' }
if ((Merge-Mirrored $result) -cne $result) { throw 'A second merge changed the file.' }
$refused = $false
try { [void](Merge-Mirrored "[wsl2]`nnetworkingMode=NAT`nnetworkingMode=mirrored") }
catch { $refused = $true }
if (-not $refused) { throw 'An ambiguous networkingMode directive was accepted.' }
Write-Output 'PASS: PowerShell parse, preserving merge, repeat and duplicate-key refusal'
