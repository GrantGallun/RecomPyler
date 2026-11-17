#ifndef RECOMPYLER_NATIVE_BUFFER_SLOTS_H
#define RECOMPYLER_NATIVE_BUFFER_SLOTS_H
/* Per-process raw slots, owned by the same image owner as source entries.
 * No registry, Python source binding, relocation, code patch or compilation. */
typedef struct {RecompylerBufferBodyV1 body;} RPBufferSlot;
static const char *rp_slot_capsule="recompyler.buffer_slot.v1";
static void rp_slot_free(PyObject *capsule){
    void *slot=PyCapsule_GetPointer(capsule,rp_slot_capsule);
    if(slot)PyMem_Free(slot);
}
static int rp_slot_view(PyObject *object,Py_buffer *view,char format,Py_ssize_t count,Py_ssize_t width){
    if(!PyMemoryView_Check(object)){PyErr_SetString(PyExc_TypeError,"native control memoryview required");return -1;}
    if(PyObject_GetBuffer(object,view,PyBUF_FULL)<0)return -1;
    PyObject *base=PyMemoryView_GET_BASE(object);
    if(!base || !Py_IS_TYPE(base,&RPArenaBufferType)){
        PyErr_SetString(PyExc_TypeError,"native control arena owner required");return -1;
    }
    RPArenaBuffer *owner=(RPArenaBuffer*)base;
    if(owner->format[0]!=format || owner->count!=count || owner->itemsize!=width ||
       view->buf!=owner->data || view->len!=count*width || view->itemsize!=width ||
       view->ndim!=1 || !view->format || view->format[0]!=format || view->format[1] ||
       !view->shape || view->shape[0]!=count || !view->strides || view->strides[0]!=width || view->suboffsets){
        PyErr_SetString(PyExc_ValueError,"full native control view required");return -1;
    }
    return 0;
}
static PyObject *rp_slot_call(PyObject *self,PyObject *args){
    if(!Py_IS_TYPE(self,&ArtifactOwnerType)){PyErr_SetString(PyExc_TypeError,"canonical native slot owner required");return NULL;}
    ArtifactOwner *owner=(ArtifactOwner*)self;
    RPBufferSlot *slot=owner->resources?PyCapsule_GetPointer(owner->resources,rp_slot_capsule):NULL;
    if(!slot || !slot->body){if(!PyErr_Occurred())PyErr_SetString(PyExc_RuntimeError,"native slot unavailable");return NULL;}
    Py_INCREF(self);
    PyObject *floats,*ints,*top,*status,*result=NULL;
    Py_buffer F={0},I={0},T={0},S={0};
    if(!PyArg_UnpackTuple(args,"heap_kernel",4,4,&floats,&ints,&top,&status))goto done;
    if(rpm_views(floats,ints,&F,&I)<0)goto done;
    if(F.readonly || I.readonly){PyErr_SetString(PyExc_BufferError,"writable native arena views required");goto done;}
    if(rp_slot_view(top,&T,'q',4,8)<0 || rp_slot_view(status,&S,'B',1,1)<0)goto done;
    ++rploader_events.buffer_kernel_calls;
    int64_t handle=slot->body((double*)F.buf,F.len/8,(int64_t*)I.buf,I.len/8,
                              (int64_t*)T.buf,T.len/8,(uint8_t*)S.buf,S.len);
    result=PyLong_FromLongLong(handle);
 done:
    if(F.obj)PyBuffer_Release(&F);if(I.obj)PyBuffer_Release(&I);
    if(T.obj)PyBuffer_Release(&T);if(S.obj)PyBuffer_Release(&S);
    Py_DECREF(self);return result;
}
static PyMethodDef rp_slot_method={"heap_kernel",rp_slot_call,METH_VARARGS,
    "Run a validated raw buffer slot. Check status before materializing its result; no Python source admission."};
static int rp_slot_executable(HMODULE image,const void *address){
    MEMORY_BASIC_INFORMATION info;
    if(!address || VirtualQuery(address,&info,sizeof(info))!=sizeof(info))return 0;
    DWORD protection=info.Protect&0xff;
    return info.AllocationBase==image && info.State==MEM_COMMIT && info.Type==MEM_IMAGE &&
        !(info.Protect&PAGE_GUARD) && (protection==PAGE_EXECUTE || protection==PAGE_EXECUTE_READ);
}
static PyObject *rploader_load_heap_kernel(PyObject *module,PyObject *args){
    PyObject *filename,*name,*digest;
    if(!PyArg_UnpackTuple(args,"load_heap_kernel",3,3,&filename,&name,&digest))return NULL;
    if(!PyUnicode_CheckExact(name) || !PyUnicode_IS_ASCII(name)){
        PyErr_SetString(PyExc_TypeError,"exact ASCII raw kernel name required");return NULL;
    }
    Py_ssize_t length=PyUnicode_GET_LENGTH(name);
    const char *text=PyUnicode_AsUTF8(name);
    if(!text)return NULL;
    if(length<1 || length>128 || (Py_ssize_t)strlen(text)!=length){PyErr_SetString(PyExc_ValueError,"invalid raw kernel name");return NULL;}
    if(!PyBytes_CheckExact(digest) || PyBytes_GET_SIZE(digest)!=32){PyErr_SetString(PyExc_TypeError,"exact 32-byte source digest required");return NULL;}
    if(PyInterpreterState_GetID(PyInterpreterState_Get())!=0){PyErr_SetString(PyExc_RuntimeError,"native slots require main interpreter");return NULL;}
    HMODULE image=load_image(filename);
    if(!image){if(PyErr_Occurred())return NULL;Py_RETURN_NONE;}
    RecompylerBufferGetterV1 getter=(RecompylerBufferGetterV1)(uintptr_t)GetProcAddress(image,"Recompyler_BufferKernelsV1");
    const RecompylerBufferArtifactV1 *manifest=getter && rp_slot_executable(image,(const void*)(uintptr_t)getter)?getter():NULL;
    const RecompylerBufferEntryV1 *selected=NULL;
    if(manifest && manifest->struct_size==sizeof(*manifest) && manifest->version==1 &&
       manifest->runtime_stamp && !strcmp(manifest->runtime_stamp,RECOMPYLER_RUNTIME_STAMP) &&
       manifest->entry_count<=4096 && (!manifest->entry_count || manifest->entries)){
        int valid=1;
        for(size_t i=0;i<manifest->entry_count;i++){
            const RecompylerBufferEntryV1 *entry=manifest->entries+i;
            if(entry->struct_size!=sizeof(*entry) || entry->version!=1 || !entry->name || !entry->body){valid=0;break;}
            if(!strcmp(entry->name,text)){if(selected){valid=0;break;}selected=entry;}
        }
        if(!valid)selected=NULL;
    }
    if(!selected || memcmp(selected->source_digest,PyBytes_AS_STRING(digest),32) ||
       !rp_slot_executable(image,(const void*)(uintptr_t)selected->body)){
        rploader_release_image(image);Py_RETURN_NONE;
    }
    if(!(ArtifactOwnerType.tp_flags & Py_TPFLAGS_READY) && PyType_Ready(&ArtifactOwnerType)<0){rploader_release_image(image);return NULL;}
    ArtifactOwner *owner=PyObject_GC_New(ArtifactOwner,&ArtifactOwnerType);
    if(!owner){rploader_release_image(image);return NULL;}
    owner->image=image;owner->resources=NULL;++rploader_events.artifact_owners_live;PyObject_GC_Track(owner);
    RPBufferSlot *slot=PyMem_Malloc(sizeof(*slot));PyObject *result=NULL;
    if(!slot){PyErr_NoMemory();goto done;}
    slot->body=selected->body;
    owner->resources=PyCapsule_New(slot,rp_slot_capsule,rp_slot_free);
    if(!owner->resources){PyMem_Free(slot);goto done;}
    result=PyCFunction_NewEx(&rp_slot_method,(PyObject*)owner,NULL);
 done:
    Py_DECREF(owner);return result;
}
#endif
