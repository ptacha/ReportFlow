param(
    [Parameter(Mandatory=$true)][ValidateSet('inspect','read')][string]$Mode,
    [Parameter(Mandatory=$true)][string]$Database,
    [string]$Table = '',
    [string]$ColumnsBase64 = '',
    [int]$RowLimit = 0
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

function Write-JsonLine([object]$Value) {
    $json = $Value | ConvertTo-Json -Compress -Depth 8
    [Console]::Out.WriteLine($json)
}

function Quote-Identifier([string]$Name) {
    return '[' + $Name.Replace(']', ']]') + ']'
}

function Convert-CellValue($Value) {
    if ($null -eq $Value -or $Value -is [DBNull]) { return $null }
    if ($Value -is [byte[]]) {
        return [ordered]@{ '__reportflow_type' = 'bytes'; 'base64' = [Convert]::ToBase64String($Value) }
    }
    if ($Value -is [DateTime]) {
        return [ordered]@{ '__reportflow_type' = 'datetime'; 'value' = $Value.ToString('o', [Globalization.CultureInfo]::InvariantCulture) }
    }
    if ($Value -is [Guid]) { return $Value.ToString() }
    try {
        if ($Value.GetType().IsArray) {
            $bytes = New-Object byte[] $Value.Length
            [Array]::Copy($Value, $bytes, $Value.Length)
            return [ordered]@{ '__reportflow_type' = 'bytes'; 'base64' = [Convert]::ToBase64String($bytes) }
        }
    } catch { }
    return $Value
}

$providers = @(
    'Microsoft.Jet.OLEDB.4.0',
    'Microsoft.ACE.OLEDB.16.0',
    'Microsoft.ACE.OLEDB.12.0'
)

$connection = $null
$providerUsed = $null
$errors = @()
foreach ($provider in $providers) {
    try {
        $candidate = New-Object -ComObject ADODB.Connection
        $candidate.ConnectionTimeout = 10
        $candidate.CommandTimeout = 30
        $connectionString = "Provider=$provider;Data Source=$Database;Mode=Read;Persist Security Info=False;"
        $candidate.Open($connectionString)
        $connection = $candidate
        $providerUsed = $provider
        break
    } catch {
        $errors += ($provider + ': ' + $_.Exception.Message)
        if ($candidate) {
            try { $candidate.Close() } catch { }
            try { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($candidate) } catch { }
        }
    }
}

if ($null -eq $connection) {
    throw ('Kein ADO/OLEDB-Provider konnte die MDB-Datei öffnen. ' + ($errors -join ' | '))
}

try {
    if ($Mode -eq 'inspect') {
        $schema = $connection.OpenSchema(20) # adSchemaTables
        $tables = @()
        try {
            while (-not $schema.EOF) {
                $name = [string]$schema.Fields.Item('TABLE_NAME').Value
                $type = [string]$schema.Fields.Item('TABLE_TYPE').Value
                if ($type -eq 'TABLE' -and $name -and -not $name.StartsWith('MSys', [StringComparison]::OrdinalIgnoreCase)) {
                    $tables += $name
                }
                $schema.MoveNext()
            }
        } finally {
            try { $schema.Close() } catch { }
            try { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($schema) } catch { }
        }

        $result = [ordered]@{}
        foreach ($tableName in ($tables | Sort-Object -Unique)) {
            $rs = New-Object -ComObject ADODB.Recordset
            try {
                $sql = 'SELECT * FROM ' + (Quote-Identifier $tableName) + ' WHERE 1=0'
                $rs.Open($sql, $connection, 0, 1) # adOpenForwardOnly, adLockReadOnly
                $columns = @()
                for ($i = 0; $i -lt $rs.Fields.Count; $i++) {
                    $columns += [string]$rs.Fields.Item($i).Name
                }
                $result[$tableName] = $columns
            } finally {
                try { if ($rs.State -ne 0) { $rs.Close() } } catch { }
                try { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($rs) } catch { }
            }
        }
        Write-JsonLine ([ordered]@{ type='inspect'; provider=$providerUsed; tables=$result })
        exit 0
    }

    if ([string]::IsNullOrWhiteSpace($Table)) { throw 'MDB-Tabelle fehlt' }
    $columns = @()
    if (-not [string]::IsNullOrWhiteSpace($ColumnsBase64)) {
        $json = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($ColumnsBase64))
        $decoded = ConvertFrom-Json $json
        foreach ($item in $decoded) { $columns += [string]$item }
    }
    $selectClause = '*'
    if ($columns.Count -gt 0) {
        $selectClause = (($columns | ForEach-Object { Quote-Identifier $_ }) -join ', ')
    }
    $topClause = ''
    if ($RowLimit -gt 0) { $topClause = 'TOP ' + $RowLimit + ' ' }
    $sql = 'SELECT ' + $topClause + $selectClause + ' FROM ' + (Quote-Identifier $Table)

    $recordset = New-Object -ComObject ADODB.Recordset
    try {
        $recordset.Open($sql, $connection, 0, 1)
        $resultColumns = @()
        for ($i = 0; $i -lt $recordset.Fields.Count; $i++) {
            $resultColumns += [string]$recordset.Fields.Item($i).Name
        }
        Write-JsonLine ([ordered]@{ type='meta'; provider=$providerUsed; columns=$resultColumns })
        while (-not $recordset.EOF) {
            $values = @()
            for ($i = 0; $i -lt $recordset.Fields.Count; $i++) {
                $values += ,(Convert-CellValue $recordset.Fields.Item($i).Value)
            }
            Write-JsonLine ([ordered]@{ type='row'; values=$values })
            $recordset.MoveNext()
        }
    } finally {
        try { if ($recordset.State -ne 0) { $recordset.Close() } } catch { }
        try { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($recordset) } catch { }
    }
} finally {
    try { $connection.Close() } catch { }
    try { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($connection) } catch { }
}
