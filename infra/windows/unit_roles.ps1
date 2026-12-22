# Роли процессов юнита и правило снятия лишних экземпляров.
#
# Файл **без побочных эффектов и без привязки к корню репозитория** — чтобы его
# можно было подключить откуда угодно, включая прогон на CI (Linux), где
# `common.ps1` не грузится: он резолвит корень виндовым путём
# `Join-Path $PSScriptRoot "..\.."` и на Linux падает.
#
# Юнит — это цепочка: wscript → cmd → powershell (супервизор) → python
# (служба). Снимать юнит — значит снять всю цепочку. Но **экземпляр** юнита —
# это только служба: процесс, который держит порт или забирает очередь.
#
# ⚠️ Именно здесь 22.12.2026 ронялся живой веб (инцидент P302): скрипт
# перезапуска считал экземплярами **все** процессы юнита и снимал «лишние»
# по дате создания. Держатель порта 8000 — процесс сессии 0, его командная
# строка не читается, дата пустая ⇒ пустая дата вставала первой при сортировке,
# и «лишним» оказывался **супервизор**: его снимали, а юнит оставался без
# менеджера. Отсюда правило: обёртки (супервизор и цепочка запуска) — не
# экземпляры, и снимать их как «лишние» нельзя.

#: Обёртки юнита: супервизор и цепочка запуска.
$script:UnitWrapperImages = @("powershell.exe", "cmd.exe", "wscript.exe")

function Get-UnitProcessRole {
    param([string]$ImageName = "", [string]$CommandLine = "")
    # Роль процесса: service — сам юнит, wrapper — его цепочка запуска.
    #
    # ⚠️ Все сравнения здесь — **ASCII**: PowerShell 5.1 читает .ps1 без BOM как
    # ANSI, и кириллица в проверке молча перестаёт совпадать (проверено
    # 22.12.2026). Роль «holder» (держатель порта) не вычисляется, а задаётся
    # явно при создании записи — см. `Get-UnitProcess` в stop-unit.ps1.
    if ($ImageName) {
        $name = $ImageName.ToLower()
        if ($script:UnitWrapperImages -contains $name) { return "wrapper" }
    }
    return "service"
}

function ConvertTo-UnitPid {
    param([string]$Text = "")
    # Из текста pid-файла — целое > 0 или 0, если файл протух/испорчен.
    # Вынесено сюда, чтобы правило читалось одинаково в start-web и stop-unit.
    if (-not $Text) { return 0 }
    $trimmed = $Text.Trim()
    $value = 0
    if ([int]::TryParse($trimmed, [ref]$value) -and $value -gt 0) { return $value }
    return 0
}

function Test-UnitSupervisorProcessName {
    param([string]$ImageName = "")
    # Супервизор юнита — это powershell.exe/pwsh.exe. Чужой pid из
    # переиспользованного номера не должен приниматься за супервизора.
    if (-not $ImageName) { return $false }
    $name = $ImageName.ToLower()
    if (-not $name.EndsWith(".exe")) { $name = $name + ".exe" }
    return ($name -eq "powershell.exe" -or $name -eq "pwsh.exe")
}

function Select-UnitExtraInstances {
    param([object[]]$Processes = @())
    # Кого можно снять как «лишний экземпляр».
    #
    # Возвращает пусто, если снимать нечего: один экземпляр — это норма, а
    # два — тот самый класс отказа (P255: 11 веб-инстансов за вечер).
    #
    # Правила:
    # * обёртки (супервизор, цепочка запуска) — не экземпляры и не трогаются;
    # * если порт держит процесс (holder) — остаётся он: он единственный
    #   работающий, второй кандидат не смог занять порт и должен уйти;
    # * иначе остаётся старейший по дате создания.
    $instances = @($Processes | Where-Object { $_.Role -ne "wrapper" })
    if ($instances.Count -le 1) { return @() }

    $holders = @($instances | Where-Object { $_.Role -eq "holder" })
    if ($holders.Count -gt 0) {
        $keep = $holders | Select-Object -First 1
    }
    else {
        $keep = $instances | Sort-Object CreationDate | Select-Object -First 1
    }
    return @($instances | Where-Object { $_.ProcessId -ne $keep.ProcessId })
}
