# Native libraries for the Vercel function

The Fabric SQL client (`mssql-python`) loads the Microsoft ODBC Driver 18 that its
`mssql-python-odbc` dependency ships. That driver needs a few system libraries that Vercel's
Python runtime (Amazon Linux 2023, Lambda image) does not have, so on Vercel every Fabric query
failed with `DDBC Error: Failed to load the driver` (2026-12-18).

`api/index.py` loads these copies at cold start, only for a library the runtime cannot find
itself. The VM and any machine with the system packages installed never use them.

| File | What it is | Source | License |
|---|---|---|---|
| `libltdl.so.7` | Small stand-in for GNU libltdl: the `lt_dl*` calls `libodbcinst.so.2` imports, over `dlopen` | `ltdl_shim.c` (this folder) | Axioma's own code |
| `libgssapi_krb5.so.2`, `libkrb5.so.3`, `libk5crypto.so.3`, `libkrb5support.so.0`, `libcom_err.so.2` | MIT Kerberos 5 | psycopg2-binary 2.9.13 wheel (`psycopg2_binary.libs/`), renamed by `rename_libs.py` | MIT (Kerberos) |
| `libkeyutils.so.1` | keyutils | same wheel | LGPL-2.1+ |
| `libselinux.so.1` | libselinux | same wheel | Public domain |
| `libpcre.so.1` | PCRE 8 | same wheel | BSD |

All of them need glibc 2.17 or newer (Amazon Linux 2023 has 2.34).

Rebuild: unpack the wheel (`pip download --no-deps --only-binary=:all: --platform manylinux2014_x86_64
--python-version 3.12 psycopg2-binary==2.9.13`), run `python rename_libs.py <wheel>/psycopg2_binary.libs`
here, and compile `ltdl_shim.c` with the command at its top.
