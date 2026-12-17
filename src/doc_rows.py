"""Turn a pre-XBRL SEC filing (plain-text 1990s or HTML 2000s) into a uniform list of lines.

Each line is a dict: {'label': str, 'nums': [float|None,...], 'raw': str, 'doc': document type}
- 'nums' are the trailing numeric columns of a table row (None = dash / blank cell shown as "-").
- Non-table text yields lines with nums == [].
"""
import re, html as htmlmod
from lxml import html as lhtml

DOC_RE = re.compile(r'<DOCUMENT>(.*?)</DOCUMENT>', re.S | re.I)
TYPE_RE = re.compile(r'<TYPE>\s*([^\s<]+)', re.I)
NUM_TOKEN = re.compile(r'^\(?-?\$?\(?[\d,]*\.?\d+\)?%?\)?$')
DASH = {'-', '--', '---', '—', '–', '−', '—', '$-', '$—', '$–'}


def split_documents(submission_text):
    """Split an EDGAR full-submission .txt into (type, text) documents."""
    docs = []
    for m in DOC_RE.finditer(submission_text):
        body = m.group(1)
        t = TYPE_RE.search(body)
        docs.append(((t.group(1).upper() if t else '?'), body))
    if not docs:
        docs = [('?', submission_text)]
    return docs


def _num(tok):
    t = tok.replace('$', '').replace(',', '').strip()
    if t in DASH or t == '':
        return None
    neg = t.startswith('(') or t.endswith(')') or t.startswith('-')
    t = t.strip('()%-').replace(')', '').replace('(', '')
    try:
        v = float(t)
    except ValueError:
        return 'X'
    return -v if neg else v


def split_label_nums(line):
    """Split a text line into (label, [numbers]) taking numeric tokens from the right."""
    line = line.replace('\xa0', ' ')
    line = re.sub(r'\.{2,}', ' ', line)            # dot leaders: "Net income ......$52,808"
    line = re.sub(r'(?<=\s)\.(?=\s)', ' ', line)
    # glue "( 148)" / "(148 )" / "$ 1,234" pieces
    line = re.sub(r'\(\s+', '(', line)
    line = re.sub(r'\s+\)', ')', line)
    line = re.sub(r'\$\s+', '$', line)
    toks = line.split()
    nums = []
    i = len(toks)
    while i > 0:
        tok = toks[i - 1]
        if tok in DASH or tok == '$':
            if tok != '$':
                nums.append(None)
            i -= 1
            continue
        if NUM_TOKEN.match(tok):
            v = _num(tok)
            if v == 'X':
                break
            nums.append(v)
            i -= 1
            continue
        break
    label = ' '.join(toks[:i]).strip(' .:$')
    # a trailing footnote marker like "(1)" right after a label is not data
    return label, nums[::-1]


def _html_lines(text):
    """Flatten an HTML document into text lines; each table row becomes one line of cells."""
    text = re.sub(r'^\s*<\?xml[^>]*\?>', '', text)  # lxml refuses str input with an encoding declaration
    try:
        doc = lhtml.fromstring(text)
    except Exception:
        return []
    for bad in doc.xpath('//script|//style'):
        bad.drop_tree()
    lines = []

    def cell_text(el):
        return re.sub(r'\s+', ' ', ''.join(el.itertext())).strip()

    def walk(el):
        tag = el.tag if isinstance(el.tag, str) else ''
        if tag.lower() == 'table':
            for tr in el.iter('tr', 'TR'):
                tds = [td for td in tr if isinstance(td.tag, str) and td.tag.lower() in ('td', 'th')]
                # positional grid (colspan-aware) so wide tables with blank cells can be aligned by column
                grid, pos = [], 0
                for td in tds:
                    try:
                        span = max(1, int(td.get('colspan', '1') or 1))
                    except ValueError:
                        span = 1
                    t = cell_text(td)
                    if t:
                        grid.append((pos, pos + span, t))
                    pos += span
                cells = [t for _, _, t in grid]
                if not cells:
                    continue
                # merge "$" or ")" or "%" cells with neighbours
                merged = []
                for c in cells:
                    if merged and c in (')', '%', ')%'):
                        merged[-1] += c
                    elif merged and merged[-1] == '$':
                        merged[-1] = '$' + c
                    else:
                        merged.append(c)
                # first cell(s) may hold the label; numbers come from the cells
                label_cells, num_cells = [], []
                for c in merged:
                    v = _num(c.replace(' ', '')) if (NUM_TOKEN.match(c.replace(' ', '')) or c in DASH) else 'X'
                    if v == 'X' and not num_cells:
                        label_cells.append(c)
                    elif v != 'X':
                        num_cells.append(v)
                    else:  # text after numbers (rare): treat as new label part
                        label_cells.append(c)
                lines.append(dict(label=' '.join(label_cells).strip(' .:$'), nums=num_cells,
                                  raw=' | '.join(merged), grid=grid))
            return
        if tag.lower() == 'pre' or (tag.lower() in ('p', 'div', 'font') and not el.xpath('.//table')
                                    and ''.join(el.itertext()).count('\n') > 3):
            # preformatted (fixed-width) text: parse line by line like a 1990s text filing
            lines.extend(_text_lines(''.join(el.itertext())))
            return
        if tag.lower() in ('p', 'div', 'br', 'h1', 'h2', 'h3', 'h4', 'center', 'font', 'b') and not el.xpath('.//table'):
            t = cell_text(el)
            if t:
                lines.append(dict(label=t, nums=[], raw=t))
            return
        if el.text and el.text.strip() and tag.lower() not in ('html', 'body'):
            lines.append(dict(label=el.text.strip(), nums=[], raw=el.text.strip()))
        for ch in el:
            walk(ch)
            if ch.tail and ch.tail.strip():
                lines.append(dict(label=ch.tail.strip(), nums=[], raw=ch.tail.strip()))

    walk(doc)
    return lines


def _text_lines(text):
    out = []
    pending = None  # label-only line that may continue onto the next numeric line
    for raw in text.splitlines():
        if re.match(r'\s*<(/?)(S|C|CAPTION|TABLE|PAGE|FN)\b', raw, re.I):
            # SGML table markup lines: drop the tag but keep any text on the same line
            raw = re.sub(r'<[^>]+>', ' ', raw)
        s = raw.strip()
        if not s or set(s) <= set('-=_ '):
            continue
        label, nums = split_label_nums(s)
        if nums and pending is not None and (label == '' or label[:1].islower()):
            # wrapped label: "Income before cumulative effect of change" / "in accounting principle   1,234"
            label = (pending['label'] + ' ' + label).strip()
            out.pop()
        out.append(dict(label=label, nums=nums, raw=s))
        pending = out[-1] if not nums and label and not label.endswith(':') else None
    return out


def document_lines(body):
    """Lines for one EDGAR document body (handles HTML or plain text)."""
    text = body
    m = re.search(r'<TEXT>(.*?)(</TEXT>|$)', body, re.S | re.I)
    if m:
        text = m.group(1)
    if re.search(r'<(html|table|tr)\b', text[:200000], re.I) and re.search(r'<td', text, re.I):
        return _html_lines(text)
    return _text_lines(htmlmod.unescape(text))


def filing_lines(submission_text, doc_types=None):
    """All lines of the filing, tagged with their document type. doc_types filters (e.g. {'10-K','EX-13'})."""
    out = []
    for dtype, body in split_documents(submission_text):
        if doc_types and not any(dtype.startswith(t) for t in doc_types):
            continue
        for ln in document_lines(body):
            ln['doc'] = dtype
            out.append(ln)
    return out
