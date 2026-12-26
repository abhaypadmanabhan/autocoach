#define _GNU_SOURCE
#include <dlfcn.h>
#include <sched.h>
#include <stdlib.h>
#include <unistd.h>
static int n(void){const char*s=getenv("FAKE_CPUS");return s?atoi(s):10;}
long sysconf(int k){static long(*r)(int);if(!r)r=dlsym(RTLD_NEXT,"sysconf");if(k==_SC_NPROCESSORS_CONF||k==_SC_NPROCESSORS_ONLN)return n();return r(k);}
int sched_getaffinity(pid_t p,size_t z,cpu_set_t*m){CPU_ZERO_S(z,m);for(int i=0;i<n();i++)CPU_SET_S(i,z,m);return 0;}
