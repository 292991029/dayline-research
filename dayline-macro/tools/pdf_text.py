"""Extract page-marked text using the existing Qt PDF runtime."""
import json
import os
import sys

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import qVersion
from PySide6.QtGui import QGuiApplication
from PySide6.QtPdf import QPdfDocument


def main():
    app = QGuiApplication([])
    document = QPdfDocument()
    if document.load(sys.argv[1]) != QPdfDocument.Error.None_:
        return 2
    pages = document.pageCount()
    if not 1 <= pages <= 100:
        return 3
    sections = []
    for page in range(pages):
        text = document.getAllText(page).text().strip()
        if text:
            sections.append(f'〔第 {page+1} 页〕\n{text}')
    body = '\n\n'.join(sections)
    if len(body) < 50:
        return 4
    print(json.dumps({'pages': pages, 'body': body[:290000], 'extractor': 'QtPdf/' + qVersion(),
                      'truncated': len(body) > 290000 or len(sections) != pages}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
