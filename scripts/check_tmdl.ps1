param([Parameter(Mandatory)][string]$Definition)
# Usage: check_tmdl.ps1 -Definition <export>\<name>.SemanticModel\definition. Exit 1 on parse or validation errors, 2 without the library.
# Parse a TMDL folder with the library installed with Power BI Desktop. Read-only.
$ErrorActionPreference = 'Stop'
$bin = (Get-AppxPackage *MicrosoftPowerBIDesktop*).InstallLocation + '\bin'
if (-not (Test-Path "$bin\Microsoft.PowerBI.Tabular.dll")) { "Power BI Desktop library not found"; exit 2 }
[AppDomain]::CurrentDomain.add_AssemblyResolve({
    param($s, $e)
    $name = (New-Object System.Reflection.AssemblyName($e.Name)).Name
    $file = Join-Path $bin "$name.dll"
    if (Test-Path $file) { return [Reflection.Assembly]::LoadFrom($file) }
    return $null
})
$asm = [Reflection.Assembly]::LoadFrom("$bin\Microsoft.PowerBI.Tabular.dll")
$type = $asm.GetExportedTypes() | Where-Object { $_.Name -eq 'TmdlSerializer' }
if (-not $type) { "TmdlSerializer not found"; $asm.FullName; exit 2 }
try {
    $db = $type.GetMethod('DeserializeDatabaseFromFolder', [Type[]]@([string])).Invoke($null, @($Definition))
    "PARSED OK: tables=$($db.Model.Tables.Count) relationships=$($db.Model.Relationships.Count) expressions=$($db.Model.Expressions.Count)"
    foreach ($t in $db.Model.Tables) {
        "$($t.Name): columns=$($t.Columns.Count) measures=$($t.Measures.Count) partitions=$($t.Partitions.Count)"
        foreach ($m in $t.Measures) { "   [$($m.Name)] = $($m.Expression)" }
    }
    $v = $db.Model.Validate()
    "validation errors: $($v.Errors.Count)"; $v.Errors | ForEach-Object { $_.Message }
    if ($v.Errors.Count) { exit 1 }
} catch {
    $x = $_.Exception; while ($x) { "$($x.GetType().Name): $($x.Message)"; $x = $x.InnerException }; exit 1
}
