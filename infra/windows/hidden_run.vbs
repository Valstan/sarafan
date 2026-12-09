' ----- ------: ---------- ---- -- --------- -----.
'
' ----- --- --------- ------. ------ ------------ Windows -- ---- ------
' ----------- - ------ --------- (--- ----- Interactive - ----- - --------
' -- ----- ----, - VK - DeepSeek --- ---- -- --------). ----- ----------
' --------- - ---- ------- (powershell -> python -> CLI ------) ------- --
' ------ ----; `-WindowStyle Hidden` ------ ---, -- -- -------- -------- -
' -- ------- ------- --- ----- --- -------.
'
' wscript.exe - ---------- --- -------, ------- --------- ------- -
' ------- ------, - ---- -- ---------- ------.
'
' -------------: wscript.exe //nologo hidden_run.vbs "<---- - .cmd>"
Option Explicit

Dim shell, fso, scriptPath, command, exitCode

If WScript.Arguments.Count < 1 Then
    WScript.Quit 2
End If

scriptPath = WScript.Arguments(0)
Set fso = CreateObject("Scripting.FileSystemObject")
If Not fso.FileExists(scriptPath) Then
    WScript.Quit 3
End If

Set shell = CreateObject("WScript.Shell")
' ------ -------- 0 - ------- ----; ------ True - ---- ----------.
' --- -------- ------ ------------ -----, --- ------- ----, - ------------
' --- - ----- (- ---- ------ --- --- - ---- ---------- --------).
command = "cmd.exe /c """ & scriptPath & """"
' Exit code MUST be propagated to the scheduler.
' Without it the task always ends as SUCCESS (0x0), so RestartCount=999
' NEVER fires: a crashed unit stays dead until a human intervenes.
' Verified 09.12.2026 -- a killed celery-worker did not come back
' (LastTaskResult 0x0, LastRun unchanged).
exitCode = shell.Run(command, 0, True)

WScript.Quit exitCode
