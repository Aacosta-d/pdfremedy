# Security

pdfremedy reads PDFs from untrusted sources, so a crash, a hang or a memory blow-up on a crafted file counts as a security bug. So does a file written outside the output folder, or text from a PDF that reaches the terminal or the HTML report unescaped.

## Reporting

Report it privately through GitHub: the repository's **Security** tab, then **Report a vulnerability**. Please include the PDF, or a script that makes it, and the command you ran. Do not open a public issue.

Only the latest commit on `main` is supported until the first release.

## Limits that are on purpose

Files over 100 MB or 5,000 pages are rejected, and so are files whose fonts, CMaps or metadata inflate past 128 MB. Pages with too much content are skipped. Each file has a time limit of 120 s plus 5 s per page. All of these can be changed with options. See `docs/decisions/0008-resource-limits.md`.
