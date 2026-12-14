$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = Join-Path $root "src"
Set-Location $root

# Wave 1 additions first, then the prior eight for full regression.
$contracts = @(
    "examples/todomvc/contract.md",
    "examples/results-database/contract.md",
    "examples/git-status/contract.md",
    "examples/wordtool/contract.md",
    "examples/inventory-api/contract.md",
    "examples/herokuapp-dynamic-controls/contract.md",
    "examples/hello/contract.md",
    "examples/selenium-web-form/contract.md",
    "examples/jquery-checkboxradio/contract.md",
    "examples/datatables/contract.md",
    "examples/saucedemo/contract.md"
)

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$summary = Join-Path $root "runs\regression-summary-$stamp.txt"
"Regression suite $stamp (post failure-fix; commit only if all qualify)" | Out-File $summary -Encoding utf8
Write-Host "Regression suite $stamp"

$allOk = $true
foreach ($rel in $contracts) {
    $name = Split-Path (Split-Path $rel -Parent) -Leaf
    $out = "runs/regression-$stamp-$name"
    $line = "`n==== $name -> $out ===="
    Add-Content $summary $line
    Write-Host $line
    $log = Join-Path $root "runs\regression-$stamp-$name-console.log"
    & python -m specai run $rel --call-timeout 600 --out $out *> $log
    $code = $LASTEXITCODE
    $qualified = "unknown"
    $counts = ""
    if (Test-Path $log) {
        $text = Get-Content $log -Raw -ErrorAction SilentlyContinue
        if ($text -match '"qualified":\s*(true|false)') { $qualified = $Matches[1] }
        if ($text -match '"PASS":\s*(\d+)') { $counts += " PASS=$($Matches[1])" }
        if ($text -match '"FAIL":\s*(\d+)') { $counts += " FAIL=$($Matches[1])" }
        if ($text -match '"INCONCLUSIVE":\s*(\d+)') { $counts += " INC=$($Matches[1])" }
        if ($text -match '(?m)^error: (.+)$') {
            $err = $Matches[1]
            $counts += " err=$($err.Substring(0, [Math]::Min(120, $err.Length)))"
        }
    }
    $resultLine = "exit=$code qualified=$qualified$counts"
    Add-Content $summary $resultLine
    Write-Host $resultLine
    if ($qualified -ne "true" -or $code -ne 0) { $allOk = $false }
}

$final = if ($allOk) { "ALL_QUALIFIED" } else { "NOT_ALL_QUALIFIED" }
Add-Content $summary "`n$final"
Add-Content $summary "Done. Summary: $summary"
Write-Host "`n$final"
Write-Host "Done. Summary: $summary"
if (-not $allOk) { exit 1 }
