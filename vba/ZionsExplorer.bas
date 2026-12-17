Attribute VB_Name = "ZionsExplorer"
' Optional helpers for Zions_Earnings_Explorer.xlsm. The workbook works fully without macros.
Option Explicit

' Put every Dashboard toggle back to its default value.
Public Sub ResetToggles()
    With ThisWorkbook.Worksheets("Dashboard")
        .Range("C4").Value = "Quarterly"
        .Range("C5").Value = "Restated (comparable)"
        .Range("C6").Value = 1993
        .Range("C7").Value = 2026
        .Range("C8").Value = "Net income"
        .Range("C9").Value = "Net interest income"
        .Range("C10").Value = "Consolidated"
        .Range("C11").Value = "Interest income ($M, taxable-equivalent)"
    End With
    Application.CalculateFull
End Sub

' Save each Dashboard chart as a PNG next to the workbook (folder "charts_png").
Public Sub ExportChartsToPNG()
    Dim folder As String, co As ChartObject, i As Long
    folder = ThisWorkbook.Path & Application.PathSeparator & "charts_png"
    If Dir(folder, vbDirectory) = "" Then MkDir folder
    For Each co In ThisWorkbook.Worksheets("Dashboard").ChartObjects
        i = i + 1
        co.Chart.Export folder & Application.PathSeparator & "chart_" & Format(i, "00") & ".png", "PNG"
    Next co
    MsgBox i & " charts exported to " & folder, vbInformation
End Sub

' Show or hide the helper sheets (Calc, Lists) that feed the charts.
Public Sub ToggleHelperSheets()
    Dim s As Variant, vis As XlSheetVisibility
    If ThisWorkbook.Worksheets("Calc").Visible = xlSheetVisible Then vis = xlSheetHidden Else vis = xlSheetVisible
    For Each s In Array("Calc", "Lists")
        ThisWorkbook.Worksheets(s).Visible = vis
    Next s
End Sub
