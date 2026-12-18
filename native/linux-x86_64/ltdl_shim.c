/* Minimal libltdl.so.7 for the Vercel function: the lt_dl* calls that the Microsoft ODBC
 * driver's libodbcinst.so.2 imports (rhel, suse and debian builds), as thin wrappers over dlopen.
 * Written for Axioma; api/index.py loads it only where the runtime image has no libltdl.so.7.
 * Build: gcc -O2 -fPIC -shared -Wl,-soname,libltdl.so.7 -o libltdl.so.7 ltdl_shim.c */
#include <dlfcn.h>
#include <stddef.h>

__asm__(".symver dlopen,dlopen@GLIBC_2.2.5");
__asm__(".symver dlsym,dlsym@GLIBC_2.2.5");
__asm__(".symver dlclose,dlclose@GLIBC_2.2.5");
__asm__(".symver dlerror,dlerror@GLIBC_2.2.5");

typedef void *lt_dlhandle;

int lt_dlinit(void) { return 0; }
int lt_dlexit(void) { return 0; }
lt_dlhandle lt_dlopen(const char *filename) { return dlopen(filename, RTLD_LAZY | RTLD_GLOBAL); }
lt_dlhandle lt_dlopenext(const char *filename) { return lt_dlopen(filename); }
void *lt_dlsym(lt_dlhandle handle, const char *name) { return dlsym(handle, name); }
int lt_dlclose(lt_dlhandle handle) { return handle ? dlclose(handle) : 1; }
const char *lt_dlerror(void) { return dlerror(); }
int lt_dlsetsearchpath(const char *path) { (void)path; return 0; }
int lt_dladdsearchdir(const char *dir) { (void)dir; return 0; }
const char *lt_dlgetsearchpath(void) { return NULL; }
