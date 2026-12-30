# Is a rebuilt .ko the same driver as the shipped one? .ko files are not bit-reproducible, so compare what
# matters: vermagic, depends, compiler, parameters, imports + CRCs, exports + CRCs, function names and sizes.
# Usage: python3 -I kocheck.py <shipped.ko> <rebuilt.ko>       exit 0 = load-equivalent (ABI identical)
import re, struct, sys


def load(path):
    d = open(path, 'rb').read()
    shoff, = struct.unpack_from('<Q', d, 0x28)
    es, n, stx = struct.unpack_from('<HHH', d, 0x3A)
    h = [struct.unpack_from('<IIQQQQIIQQ', d, shoff + i * es) for i in range(n)]
    cstr = lambda o: d[o:d.index(b'\0', o)].decode(errors='replace')
    raw = lambda x: b'' if x[1] == 8 else d[x[4]:x[4] + x[5]]
    names = [cstr(h[stx][4] + x[0]) for x in h]
    sec = dict(zip(names, map(raw, h)))
    mi = [x.decode(errors='replace') for x in sec['.modinfo'].split(b'\0') if x]
    v = sec['__versions']
    imports = {v[i + 8:i + 64].split(b'\0')[0].decode(): struct.unpack_from('<Q', v, i)[0] & 0xffffffff
               for i in range(0, len(v), 64)}
    crc, funcs = {}, {}
    for x in h:
        if x[1] != 2:
            continue
        so = h[x[6]][4]
        for i in range(x[4], x[4] + x[5], 24):
            nm, info, _, shndx, val, sz = struct.unpack_from('<IBBHQQ', d, i)
            s = cstr(so + nm)
            if s.startswith('__crc_') and shndx == 0xfff1:
                crc[s[6:]] = val & 0xffffffff
            elif info & 15 == 2 and shndx:
                # compiler-generated suffixes (LTO/CFI hashes, .123 clones) are not stable names
                funcs.setdefault(re.sub(r'(\.[0-9a-f]+|\.llvm\.\d+)+(?=$|\.)', '', s), []).append(sz)
    get = lambda k: sorted(m for m in mi if m.split('=')[0] == k)
    return dict(vermagic=get('vermagic'), depends=get('depends'), name=get('name'), compiler=sec.get('.comment'),
                parm=get('parm'), parmtype=get('parmtype'), imports=imports, exports=crc,
                this_module=len(sec.get('.gnu.linkonce.this_module', b''))), funcs, \
        {k: len(sec.get(k, b'')) for k in ('.text', '.data', '.rodata')}


a, fa, za = load(sys.argv[1])
b, fb, zb = load(sys.argv[2])
bad = 0
for k in a:
    same = a[k] == b[k]
    bad += not same
    size = '' if k in ('vermagic', 'depends', 'name', 'compiler', 'this_module') else f' ({len(a[k])} vs {len(b[k])})'
    print(f'{"same" if same else "DIFF"}  {k}{size}')
    if not same:
        if isinstance(a[k], dict):
            for n in sorted(set(a[k]) | set(b[k])):
                if a[k].get(n) != b[k].get(n):
                    print('      ', n, *(('0x%08x' % x[k][n]) if n in x[k] else '-' for x in (a, b)))
        else:
            print('       shipped:', a[k]); print('       rebuilt:', b[k])
# code: informative, not part of the verdict
gone, new = sorted(set(fa) - set(fb)), sorted(set(fb) - set(fa))
diff = [n for n in fa if n in fb and sorted(fa[n]) != sorted(fb[n])]
print(f'code: {len(fa)} function names shipped, {len(fb)} rebuilt; only shipped {len(gone)}, only rebuilt '
      f'{len(new)}, different size {len(diff)}')
for t, l in (('only shipped', gone), ('only rebuilt', new), ('size differs', diff)):
    if l:
        print(f'   {t}:', ' '.join(l[:25]), '...' if len(l) > 25 else '')
print('sections shipped/rebuilt:', ' '.join(f'{k}={za[k]}/{zb[k]}' for k in za))
sys.exit(1 if bad else 0)
