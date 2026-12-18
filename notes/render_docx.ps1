param([string]$Docx, [string]$Pdf)
# Convert a .docx to PDF with Word (read-only, no UI), then quit Word.
$word = New-Object -ComObject Word.Application
$word.Visible = $false
try {
    $doc = $word.Documents.Open($Docx, $false, $true)
    $doc.SaveAs([ref]$Pdf, [ref]17)  # 17 = wdFormatPDF
    $doc.Close([ref]0)
} finally {
    $word.Quit()
    [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($word)
}
