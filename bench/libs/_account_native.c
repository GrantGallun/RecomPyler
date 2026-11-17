/* Neutral, process-local benchmark audit/import counters. No product imports. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#include <psapi.h>
#include <tlhelp32.h>
#endif
static uint64_t compile_calls, compile_source_calls, audit_events, import_events;
static int started;
static PyObject *initial_names;
static int audit_event(const char *event, PyObject *args, void *context){
    (void)args; (void)context;
    audit_events++;
    if(!strcmp(event,"compile")){
        compile_calls++;
        if(PyTuple_CheckExact(args) && PyTuple_GET_SIZE(args)>=2){
            PyObject *filename=PyTuple_GET_ITEM(args,1);
            if(PyUnicode_CheckExact(filename)){
                Py_ssize_t n=PyUnicode_GET_LENGTH(filename);
                if((n>=3 && PyUnicode_READ_CHAR(filename,n-3)=='.' && PyUnicode_READ_CHAR(filename,n-2)=='p' && PyUnicode_READ_CHAR(filename,n-1)=='y') ||
                   (n>=4 && PyUnicode_READ_CHAR(filename,n-4)=='.' && PyUnicode_READ_CHAR(filename,n-3)=='p' && PyUnicode_READ_CHAR(filename,n-2)=='y' && PyUnicode_READ_CHAR(filename,n-1)=='w'))compile_source_calls++;
            }
        }
    }
    if(!strcmp(event,"import"))import_events++;
    return 0;
}
static PyObject *start(PyObject *self,PyObject *ignored){
    (void)self;(void)ignored;
    if(started)Py_RETURN_NONE;
    PyObject *modules=PySys_GetObject("modules");
    if(!modules || !PyDict_CheckExact(modules)){PyErr_SetString(PyExc_RuntimeError,"exact sys.modules required");return NULL;}
    initial_names=PySet_New(NULL);
    if(!initial_names)return NULL;
    Py_ssize_t position=0;PyObject *key,*value;
    while(PyDict_Next(modules,&position,&key,&value))
        if(PyUnicode_CheckExact(key) && PySet_Add(initial_names,key)<0){Py_CLEAR(initial_names);return NULL;}
    if(PySys_AddAuditHook(audit_event,NULL)<0){Py_CLEAR(initial_names);return NULL;}
    started=1;Py_RETURN_NONE;
}
static PyObject *snapshot(PyObject *self,PyObject *ignored){
    (void)self;(void)ignored;
    PyObject *modules=PySys_GetObject("modules");
    if(!modules || !PyDict_CheckExact(modules)){PyErr_SetString(PyExc_RuntimeError,"exact sys.modules required");return NULL;}
    Py_ssize_t position=0,ours=0,stock=0,new_ours=0,new_stock=0;PyObject *key,*value;
    while(PyDict_Next(modules,&position,&key,&value)){
        if(!PyUnicode_CheckExact(key))continue;
        int own=PyUnicode_CompareWithASCIIString(key,"recompyler")==0;
        if(!own && PyUnicode_GET_LENGTH(key)>10){
            own=1;const char *prefix="recompyler.";
            for(int i=0;i<11;i++)if(PyUnicode_READ_CHAR(key,i)!=(unsigned char)prefix[i]){own=0;break;}
        }
        int known=initial_names?PySet_Contains(initial_names,key):0;
        if(known<0)return NULL;
        if(own){ours++;if(!known)new_ours++;}else{stock++;if(!known)new_stock++;}
    }
    return Py_BuildValue("{sK,sK,sK,sK,sn,sn,sn,sn}",
        "compile_calls_after_bootstrap",compile_calls,"compile_source_calls_after_bootstrap",compile_source_calls,"audit_events_after_bootstrap",audit_events,
        "import_events_after_bootstrap",import_events,"modules_imported_ours",new_ours,
        "modules_imported_stock",new_stock,"modules_total_ours",ours,"modules_total_stock",stock);
}
/* One observation of this process only; never starts the audit hook. */
static int resource_value(PyObject *row,const char *key,unsigned long long value){
    PyObject *number=PyLong_FromUnsignedLongLong(value);if(!number)return -1;
    int result=PyDict_SetItemString(row,key,number);Py_DECREF(number);return result;
}
static PyObject *exit_resources(PyObject *self,PyObject *ignored){
    (void)self;(void)ignored;
    PyObject *row=Py_BuildValue("{ss,ss,sO,sO,sO,sO,sO,sO}",
        "status","unavailable","scope","process exit snapshot before JSON/teardown; cumulative faults, current private/threads/modules",
        "private_bytes",Py_None,"page_faults",Py_None,"os_threads",Py_None,"os_modules",Py_None,
        "working_set_bytes",Py_None,"peak_working_set_bytes",Py_None);
    if(!row)return NULL;
    PyObject *modules=PySys_GetObject("modules");
    if(!modules || !PyDict_CheckExact(modules)){Py_DECREF(row);PyErr_SetString(PyExc_RuntimeError,"exact sys.modules required");return NULL;}
    if(resource_value(row,"python_modules",(unsigned long long)PyDict_Size(modules))<0)goto error;
#ifdef _WIN32
    int memory_ok=0,threads_ok=0,modules_ok=0;
    PROCESS_MEMORY_COUNTERS_EX memory={0};memory.cb=sizeof(memory);
    if(K32GetProcessMemoryInfo(GetCurrentProcess(),(PROCESS_MEMORY_COUNTERS*)&memory,sizeof(memory))){
        memory_ok=1;
        if(resource_value(row,"private_bytes",memory.PrivateUsage)<0 ||
           resource_value(row,"page_faults",memory.PageFaultCount)<0 ||
           resource_value(row,"working_set_bytes",memory.WorkingSetSize)<0 ||
           resource_value(row,"peak_working_set_bytes",memory.PeakWorkingSetSize)<0)goto error;
    }
    HANDLE snapshot=CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD,0);
    if(snapshot!=INVALID_HANDLE_VALUE){
        THREADENTRY32 entry={0};entry.dwSize=sizeof(entry);
        unsigned long long count=0;DWORD pid=GetCurrentProcessId();
        if(Thread32First(snapshot,&entry)){
            do{if(entry.th32OwnerProcessID==pid)++count;entry.dwSize=sizeof(entry);}while(Thread32Next(snapshot,&entry));
            threads_ok=GetLastError()==ERROR_NO_MORE_FILES && count>0;
        }
        CloseHandle(snapshot);
        if(threads_ok && resource_value(row,"os_threads",count)<0)goto error;
    }
    DWORD needed=0;
    if(K32EnumProcessModules(GetCurrentProcess(),NULL,0,&needed) && needed>0){
        modules_ok=1;if(resource_value(row,"os_modules",needed/sizeof(HMODULE))<0)goto error;
    }
    PyObject *status=PyUnicode_FromString(memory_ok && threads_ok && modules_ok?"ok":"partial");
    if(!status)goto error;
    int result=PyDict_SetItemString(row,"status",status);Py_DECREF(status);if(result<0)goto error;
#endif
    return row;
error:Py_DECREF(row);return NULL;
}
#ifdef _WIN32
static double clock_seconds(void){LARGE_INTEGER value,frequency;QueryPerformanceCounter(&value);QueryPerformanceFrequency(&frequency);return (double)value.QuadPart/frequency.QuadPart;}
static PyObject *budget(PyObject *self,PyObject *argument){
    long count=PyLong_AsLong(argument);
    if(count<100 || count>1000000 || PyErr_Occurred()){if(!PyErr_Occurred())PyErr_SetString(PyExc_ValueError,"100..1000000 repetitions required");return NULL;}
    if(started){PyErr_SetString(PyExc_RuntimeError,"budget requires fresh counter state");return NULL;}
    double begin=clock_seconds();
    for(long i=0;i<count;i++)if(PySys_Audit("recompyler.benchmark.noop","")<0)return NULL;
    double baseline=(clock_seconds()-begin)/count;
    PyObject *ready=start(self,NULL);if(!ready)return NULL;Py_DECREF(ready);
    begin=clock_seconds();
    for(long i=0;i<count;i++)if(PySys_Audit("recompyler.benchmark.noop","")<0)return NULL;
    double audited=(clock_seconds()-begin)/count;
    begin=clock_seconds();
    for(long i=0;i<count;i++){PyObject *row=snapshot(self,NULL);if(!row)return NULL;Py_DECREF(row);}
    double sampled=(clock_seconds()-begin)/count;
    return Py_BuildValue("{sd,sd,sd,sl}","audit_baseline_seconds",baseline,"audit_enabled_seconds",audited,"snapshot_seconds",sampled,"repetitions",count);
}
#endif
static PyMethodDef methods[]={
    {"exit_resources",exit_resources,METH_NOARGS,NULL},
    {"start",start,METH_NOARGS,NULL},{"snapshot",snapshot,METH_NOARGS,NULL},
#ifdef _WIN32
    {"budget",budget,METH_O,NULL},
#endif
    {NULL,NULL,0,NULL}};
static struct PyModuleDef definition={PyModuleDef_HEAD_INIT,"_account_native",NULL,-1,methods};
PyMODINIT_FUNC PyInit__account_native(void){return PyModule_Create(&definition);}
