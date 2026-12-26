import re, json

txt = open('pkhex_ref/StringConverter4Util.cs', encoding='utf-8').read()
m = re.search(r"TableINT\s*=>\s*\[(.*?)\];", txt, re.S)
body = m.group(1)
# entries: char literals 'x' or identifiers like EMP/NUL; strip comments first
body = re.sub(r"//[^\n]*", "", body)
tokens = re.findall(r"'(?:\\u[0-9A-Fa-f]{4}|\\.|[^'])'|\b(?:EMP|NUL)\b", body)
out = []
for c in tokens:
    if c in ("EMP", "NUL"):
        out.append(0)
        continue
    inner = c[1:-1]
    if inner.startswith('\\u'):
        out.append(int(inner[2:], 16))
    elif len(inner) == 2 and inner[0] == '\\':
        mapping = {'\\': 0x5C, "'": 0x27, '0': 0}
        out.append(mapping.get(inner[1], ord(inner[1])))
    else:
        out.append(ord(inner))
print("table entries:", len(out))
print("0x12B =", repr(chr(out[0x12B])), "0x133 =", repr(chr(out[0x133])),
      "0x140 =", repr(chr(out[0x140])), "0x146 =", repr(chr(out[0x146])))
json.dump(out, open('gen4_charset.json', 'w'))
