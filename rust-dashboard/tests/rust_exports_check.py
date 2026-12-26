"""Check synthetic XLSX output against the original openpyxl exports."""
import base64
import io
import json
from pathlib import Path
import sys
import zipfile
import xml.etree.ElementTree as ET

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app import carrier_directory, supplier_directory


def reference(case):
    data = case['data']
    if case['path'] == '/api/carriers.xlsx':
        phrase = case['search'].strip().casefold()
        rows = [r for r in data['rows'] if phrase in ' '.join(str(x or '') for x in r).casefold()]
        return carrier_directory.workbook(rows)
    words = case['search'].casefold().replace('ё', 'е').split()
    selected = []
    for row in data['list']:
        haystack = ' '.join(str(v) for v in row['fields'].values()).casefold().replace('ё', 'е')
        if all(word in haystack for word in words):
            selected.append(row)
    return supplier_directory.xlsx(selected)


def verify(case):
    raw = base64.b64decode(case['xlsx'], validate=True)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        assert archive.testzip() is None
        for name in archive.namelist():
            assert not name.startswith(('xl/externalLinks/', 'xl/embeddings/'))
            root = ET.fromstring(archive.read(name))
            for node in root.iter():
                assert node.tag.split('}')[-1] not in ('f', 'hyperlink')
                assert node.get('TargetMode') != 'External'
    original = load_workbook(io.BytesIO(reference(case)))
    exported = load_workbook(io.BytesIO(raw))
    assert exported.sheetnames == original.sheetnames
    actual, expected = exported.active, original.active
    assert actual.max_row == expected.max_row
    assert actual.max_column == expected.max_column
    assert actual.freeze_panes == expected.freeze_panes
    assert actual.auto_filter.ref == expected.auto_filter.ref
    assert actual.row_dimensions[1].height == expected.row_dimensions[1].height
    for i in range(1, expected.max_column + 1):
        col = get_column_letter(i)
        assert actual.column_dimensions[col].width == expected.column_dimensions[col].width, col
    for row in expected.iter_rows():
        for cell in row:
            result = actual[cell.coordinate]
            assert result.value == cell.value, (cell.coordinate, 'value')
            assert result.data_type == cell.data_type, (cell.coordinate, 'type')
            assert result.data_type != 'f'
            assert result.hyperlink is None
            assert result.alignment.vertical == cell.alignment.vertical
            assert result.alignment.wrap_text == cell.alignment.wrap_text
            assert result.font.bold == cell.font.bold
            assert result.fill.fgColor.rgb == cell.fill.fgColor.rgb
            assert result.number_format == cell.number_format
    original.close()
    exported.close()


if __name__ == '__main__':
    for case in json.load(sys.stdin):
        verify(case)
