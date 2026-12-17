"""Parse an XBRL instance (.xml) into a flat list of facts with dimensions."""
from lxml import etree

def parse_instance(path):
    tree = etree.parse(path, etree.XMLParser(huge_tree=True))
    root = tree.getroot()
    XBRLI = 'http://www.xbrl.org/2003/instance'
    XBRLDI = 'http://xbrl.org/2006/xbrldi'
    ctx = {}
    for c in root.iter(f'{{{XBRLI}}}context'):
        p = c.find(f'{{{XBRLI}}}period')
        inst = p.find(f'{{{XBRLI}}}instant')
        if inst is not None:
            start, end = None, inst.text.strip()
        else:
            start = p.find(f'{{{XBRLI}}}startDate').text.strip()
            end = p.find(f'{{{XBRLI}}}endDate').text.strip()
        dims = {}
        for m in c.iter(f'{{{XBRLDI}}}explicitMember'):
            dims[m.get('dimension').split(':')[-1]] = m.text.strip().split(':')[-1]
        for m in c.iter(f'{{{XBRLDI}}}typedMember'):
            dims[m.get('dimension').split(':')[-1]] = ''.join(m.itertext()).strip()
        ctx[c.get('id')] = (start, end, dims)
    facts = []
    for el in root:
        cref = el.get('contextRef')
        if cref is None or not isinstance(el.tag, str):
            continue
        ns, name = el.tag[1:].split('}')
        txt = (el.text or '').strip()
        try:
            val = float(txt)
        except ValueError:
            continue
        start, end, dims = ctx[cref]
        facts.append(dict(concept=name, prefix=('us-gaap' if 'us-gaap' in ns else 'srt' if 'srt' in ns else 'dei' if 'dei' in ns else 'custom'),
                          start=start, end=end, dims=dims, value=val, unit=el.get('unitRef'), decimals=el.get('decimals')))
    return facts
