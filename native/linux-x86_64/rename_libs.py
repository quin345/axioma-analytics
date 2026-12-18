"""Rebuild the Kerberos libraries in this folder from a psycopg2-binary wheel.

psycopg2-binary 2.9.13 (cp312, manylinux2014_x86_64) ships MIT Kerberos and its helpers under
psycopg2_binary.libs/ with hashed names (auditwheel). The Microsoft ODBC driver asks for the
standard names (libkrb5.so.3, libgssapi_krb5.so.2) and their symbol versions, so each hashed name
is rewritten in place in .dynstr to the standard one (shorter, NUL-padded: offsets and file sizes
stay the same). Usage: python rename_libs.py <unpacked wheel>/psycopg2_binary.libs
"""
import subprocess, sys, re, shutil
SRC = sys.argv[1]
MAP = {"libcom_err-2abe824b.so.2.1": "libcom_err.so.2", "libgssapi_krb5-497db0c6.so.2.2": "libgssapi_krb5.so.2",
       "libk5crypto-b1f99d5c.so.3.1": "libk5crypto.so.3", "libkeyutils-dfe70bd6.so.1.5": "libkeyutils.so.1",
       "libkrb5-fcafa220.so.3.3": "libkrb5.so.3", "libkrb5support-d0bcff84.so.0.1": "libkrb5support.so.0",
       "libselinux-0922c95c.so.1": "libselinux.so.1", "libpcre-9513aab5.so.1.2.0": "libpcre.so.1"}
def dynstr_range(path):
    out = subprocess.run(["readelf", "-SW", path], capture_output=True, text=True).stdout
    for line in out.splitlines():
        m = re.search(r"\]\s+\.dynstr\s+\S+\s+[0-9a-f]+\s+([0-9a-f]+)\s+([0-9a-f]+)", line)
        if m:
            off, size = int(m.group(1), 16), int(m.group(2), 16)
            return off, off + size
    raise SystemExit("no .dynstr in " + path)
for old, new in MAP.items():
    data = bytearray(open(f"{SRC}/{old}", "rb").read())
    lo, hi = dynstr_range(f"{SRC}/{old}")
    for o2, n2 in MAP.items():
        pat = o2.encode() + b"\0"
        start = 0
        while (i := data.find(pat, start)) != -1:
            assert lo <= i < hi and data[i - 1] == 0, (old, o2, i)
            data[i:i + len(pat)] = n2.encode() + b"\0" * (len(pat) - len(n2))
            start = i + len(pat)
    open(new, "wb").write(data)
    shutil.copymode(f"{SRC}/{old}", new)
