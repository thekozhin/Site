"""Fill the three fixed single-sheet BIFF8 templates without recreating Excel drawings."""
from io import BytesIO
from struct import pack, unpack_from, iter_unpack

import xlrd
from xlrd.compdoc import CompDoc
from xlwt.BIFFRecords import SharedStringTable
from xlwt.CompoundDoc import XlsDoc

BOF, EOF, BOUNDSHEET, SST, EXTSST = 0x809, 0xA, 0x85, 0xFC, 0xFF
ROW, DIMENSIONS, INDEX, DBCELL, MERGES = 0x208, 0x200, 0x20B, 0xD7, 0xE5
TXO, CONTINUE = 0x1B6, 0x3C


def records(stream):
    offset = 0
    while offset + 4 <= len(stream):
        kind, size = unpack_from('<HH', stream, offset)
        if not kind and not size:
            break
        offset += 4
        yield kind, stream[offset:offset + size]
        offset += size


def record(kind, data):
    return pack('<HH', kind, len(data)) + data


def text_boxes(items, replacements):
    # TXO stores UTF-16 length. Its two CONTINUE records hold text and font runs.
    for i, (kind, data) in enumerate(items):
        if kind != TXO:
            continue
        raw = items[i+1][1]
        label, sep, _ = raw[1:].decode('utf-16le').partition('\n')
        if label not in replacements:
            continue
        encoded = (label + sep + replacements[label]).encode('utf-16le')
        length = pack('<H', len(encoded)//2)
        runs = items[i+2][1]
        items[i] = (TXO, data[:10] + length + data[12:])
        items[i+1] = (CONTINUE, b'\x01' + encoded)
        items[i+2] = (CONTINUE, runs[:-8] + length + runs[-6:])


def fill(path, values, boxes, repeats):
    raw = path.read_bytes()
    sheet = xlrd.open_workbook(file_contents=raw, formatting_info=True).sheet_by_index(0)
    items = list(records(CompDoc(raw).get_named_stream('Workbook')))
    split = next(i for i, (kind, _) in enumerate(items) if kind == EOF) + 1
    header, body = items[:split], items[split:]
    text_boxes(body, boxes)
    strings = SharedStringTable('utf-8')

    def shifted(row):
        return row + sum(n-1 for pos,n in repeats.items() if pos < row)

    def cells(src, dest):
        if src >= sheet.nrows:
            return
        for col, cell in enumerate(sheet.row(src)):
            if cell.ctype == xlrd.XL_CELL_EMPTY:
                continue
            prefix = pack('<HHH', dest, col, cell.xf_index)
            value = values.get((src, dest-shifted(src), col), cell.value)
            if cell.ctype == xlrd.XL_CELL_BLANK or value == '':
                yield record(0x201, prefix)
            elif isinstance(value, str):
                yield record(0xFD, prefix + pack('<I', strings.add_str(value)))
            else:
                yield record(0x203, prefix + pack('<d', float(value)))

    def table():
        # Keep original row heights and XF styles, group rows in BIFF blocks of 32.
        rows = [(i, d[2:]) for k,d in body if k == ROW
                for i in [unpack_from('<H', d)[0]]]
        expanded = [(src, shifted(src)+j, props) for src,props in rows
                    for j in range(repeats.get(src, 1))]
        for pos in range(0, len(expanded), 32):
            block = expanded[pos:pos+32]
            for _, dest, props in block:
                yield record(ROW, pack('<H', dest) + props)
            for src, dest, _ in block:
                yield from cells(src, dest)

    output = bytearray()
    in_table = False
    for kind, data in body:
        # Optional random-access indices refer to old byte positions. As in xlwt,
        # omit these and let the reader build its own index.
        if kind == INDEX:
            continue
        if kind == DIMENSIONS:
            data = data[:4] + pack('<I', shifted(unpack_from('<I', data, 4)[0])) + data[8:]
        if kind == ROW and not in_table:
            output.extend(b''.join(table()))
            in_table = True
        if in_table and kind not in (0xEC, 0x23E):  # MSODRAWING or WINDOW2
            continue
        in_table = False
        if kind == MERGES:
            ranges = [pack('<4H', shifted(a)+j, shifted(b)+j, c, d)
                      for a,b,c,d in iter_unpack('<4H', data[2:])
                      for j in range(repeats.get(a,1))]
            data = pack('<H', len(ranges)) + b''.join(ranges)
        output.extend(record(kind, data))
        if kind == EOF:
            break

    chunks = []
    for kind, data in header:
        if kind == EXTSST:
            continue
        if kind == BOUNDSHEET:
            pointer = len(chunks)
        chunks.append(strings.get_biff_record() if kind == SST else record(kind, data))
    bound = chunks[pointer]
    chunks[pointer] = bound[:4] + pack('<I', sum(map(len,chunks))) + bound[8:]
    result = BytesIO()
    XlsDoc().save(result, b''.join(chunks) + bytes(output))
    return result.getvalue()
