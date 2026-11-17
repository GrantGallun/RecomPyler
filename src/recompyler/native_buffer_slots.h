#ifndef RECOMPYLER_NATIVE_BUFFER_SLOTS_H
#define RECOMPYLER_NATIVE_BUFFER_SLOTS_H
/* Per-process raw slots, owned by the same image owner as source entries.
 * No registry, Python source binding, relocation, code patch or compilation. */
typedef struct {
    RecompylerBufferBodyV1 body;
    void *arena;
    Py_ssize_t slots;
    uint32_t schema_size;
    char schema[32];
} RPBufferSlot;
static const char *rp_slot_capsule="recompyler.buffer_slot.v1";
static void rp_slot_free(PyObject *capsule){
    RPBufferSlot *slot=PyCapsule_GetPointer(capsule,rp_slot_capsule);
    if(slot){
        if(slot->arena){
            PyMem_Free(slot->arena);++rploader_events.arena_backing_frees;
            rploader_events.arena_backing_bytes_live-=(unsigned long long)slot->slots*8;
        }
        PyMem_Free(slot);
    }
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
static int rp_slot_arena(RPBufferSlot *slot,Py_ssize_t count){
    void *arena=PyMem_Calloc((size_t)count,8);
    if(!arena){PyErr_NoMemory();return -1;}
    void *old=slot->arena;Py_ssize_t previous=slot->slots;
    slot->arena=arena;slot->slots=count;
    ++rploader_events.arena_backing_allocations;rploader_events.arena_backing_bytes_live+=(unsigned long long)count*8;
    if(old){PyMem_Free(old);++rploader_events.arena_backing_frees;rploader_events.arena_backing_bytes_live-=(unsigned long long)previous*8;}
    return 0;
}
static PyObject *rp_slot_program(RPBufferSlot *slot){
    if(!slot->arena && rp_slot_arena(slot,1<<16)<0)return NULL;
    while(1){
        int64_t top[4]={0};uint8_t status=0;
        ++rploader_events.buffer_kernel_calls;
        int64_t handle=slot->body((double*)slot->arena,slot->slots,(int64_t*)slot->arena,slot->slots,top,4,&status,1);
        if(status==2){
            if(slot->slots>=(1<<27)){PyErr_SetString(PyExc_MemoryError,"native program arena limit reached");return NULL;}
            if(rp_slot_arena(slot,slot->slots*2)<0)return NULL;
            continue;
        }
        if(status){PyErr_SetString(PyExc_RuntimeError,"raw native program declined; source fallback required");return NULL;}
        if(top[0]<0 || top[0]>slot->slots){PyErr_SetString(PyExc_ValueError,"invalid used native program size");return NULL;}
        return rpm_private_result(slot->arena,(Py_ssize_t)top[0],handle,slot->schema,(int)slot->schema_size);
    }
}
static PyObject *rp_slot_call(PyObject *self,PyObject *args){
    if(!Py_IS_TYPE(self,&ArtifactOwnerType)){PyErr_SetString(PyExc_TypeError,"canonical native slot owner required");return NULL;}
    ArtifactOwner *owner=(ArtifactOwner*)self;
    PyObject *resource=owner->resources;
    if(resource && PyTuple_CheckExact(resource) && PyTuple_GET_SIZE(resource)==2)resource=PyTuple_GET_ITEM(resource,1);
    RPBufferSlot *slot=resource?PyCapsule_GetPointer(resource,rp_slot_capsule):NULL;
    if(!slot || !slot->body){if(!PyErr_Occurred())PyErr_SetString(PyExc_RuntimeError,"native slot unavailable");return NULL;}
    if(PyTuple_GET_SIZE(args)==0){
        if(!slot->schema_size){PyErr_SetString(PyExc_TypeError,"unsealed raw kernel requires four native views");return NULL;}
        Py_INCREF(self);
        if(Py_EnterRecursiveCall(" while running a native heap program")){Py_DECREF(self);return NULL;}
        PyObject *result=rp_slot_program(slot);
        Py_LeaveRecursiveCall();Py_DECREF(self);return result;
    }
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
    "Run a sealed zero-argument native list program, or an explicit four-view raw kernel. No Python source admission."};
static int rp_slot_executable(HMODULE image,const void *address){
    MEMORY_BASIC_INFORMATION info;
    if(!address || VirtualQuery(address,&info,sizeof(info))!=sizeof(info))return 0;
    DWORD protection=info.Protect&0xff;
    return info.AllocationBase==image && info.State==MEM_COMMIT && info.Type==MEM_IMAGE &&
        !(info.Protect&PAGE_GUARD) && (protection==PAGE_EXECUTE || protection==PAGE_EXECUTE_READ);
}
static const char *rp_image_capsule="recompyler.buffer_image.v1";
static int rp_slot_readonly(HMODULE image,const void *address,size_t length){
    MEMORY_BASIC_INFORMATION info;
    if(!address || VirtualQuery(address,&info,sizeof(info))!=sizeof(info) || info.AllocationBase!=image ||
       info.State!=MEM_COMMIT || info.Type!=MEM_IMAGE || (info.Protect&0xff)!=PAGE_READONLY || info.Protect&PAGE_GUARD)return 0;
    uintptr_t offset=(uintptr_t)address-(uintptr_t)info.BaseAddress;
    return offset<=info.RegionSize && length<=info.RegionSize-offset;
}
static int rp_slot_name(HMODULE image,const char *name){
    MEMORY_BASIC_INFORMATION info;
    if(!name || VirtualQuery(name,&info,sizeof(info))!=sizeof(info) || info.AllocationBase!=image ||
       info.State!=MEM_COMMIT || info.Type!=MEM_IMAGE || (info.Protect&0xff)!=PAGE_READONLY || info.Protect&PAGE_GUARD)return -1;
    uintptr_t offset=(uintptr_t)name-(uintptr_t)info.BaseAddress;
    if(offset>=info.RegionSize)return -1;
    size_t available=info.RegionSize-offset;if(available>129)available=129;
    const char *end=memchr(name,0,available);
    return end && end>name?(int)(end-name):-1;
}
static const RecompylerBufferArtifactV1 *rp_slot_manifest(HMODULE image){
    RecompylerBufferGetterV1 getter=(RecompylerBufferGetterV1)(uintptr_t)GetProcAddress(image,"Recompyler_BufferKernelsV1");
    const RecompylerBufferArtifactV1 *manifest=getter && rp_slot_executable(image,(const void*)(uintptr_t)getter)?getter():NULL;
    if(!manifest || ((uintptr_t)manifest&(sizeof(void*)-1)) || !rp_slot_readonly(image,manifest,sizeof(*manifest)) ||
       manifest->struct_size!=sizeof(*manifest) || manifest->version!=1 ||
       !rp_slot_readonly(image,manifest->runtime_stamp,sizeof(RECOMPYLER_RUNTIME_STAMP)) ||
       memcmp(manifest->runtime_stamp,RECOMPYLER_RUNTIME_STAMP,sizeof(RECOMPYLER_RUNTIME_STAMP)) ||
       manifest->entry_count>4096 || (manifest->entry_count &&
       (((uintptr_t)manifest->entries&(sizeof(void*)-1)) || !rp_slot_readonly(image,manifest->entries,manifest->entry_count*sizeof(*manifest->entries)))))return NULL;
    return manifest;
}
static int rp_slot_schema(HMODULE image,const RecompylerBufferEntryV1 *entry){
    if(!entry->result_schema_size)return 1;
    if(entry->result_schema_size<2 || entry->result_schema_size>32 ||
       !rp_slot_readonly(image,entry->result_schema,entry->result_schema_size))return 0;
    const char *code=entry->result_schema;
    for(uint32_t i=0;i+1<entry->result_schema_size;i++)if(code[i]!='L')return 0;
    char leaf=code[entry->result_schema_size-1];return leaf=='f' || leaf=='i' || leaf=='b';
}
static int rp_slot_arguments(PyObject *name,PyObject *digest,const char **text,Py_ssize_t *length){
    if(!PyUnicode_CheckExact(name) || !PyUnicode_IS_ASCII(name)){
        PyErr_SetString(PyExc_TypeError,"exact ASCII raw kernel name required");return -1;
    }
    *length=PyUnicode_GET_LENGTH(name);*text=PyUnicode_AsUTF8(name);
    if(!*text)return -1;
    if(*length<1 || *length>128 || (Py_ssize_t)strlen(*text)!=*length){PyErr_SetString(PyExc_ValueError,"invalid raw kernel name");return -1;}
    if(!PyBytes_CheckExact(digest) || PyBytes_GET_SIZE(digest)!=32){PyErr_SetString(PyExc_TypeError,"exact 32-byte source digest required");return -1;}
    if(PyInterpreterState_GetID(PyInterpreterState_Get())!=0){PyErr_SetString(PyExc_RuntimeError,"native slots require main interpreter");return -1;}
    return 0;
}
static int rp_slot_selected(HMODULE image,const RecompylerBufferEntryV1 *entry,const char *name,Py_ssize_t length,PyObject *digest){
    return entry->struct_size==sizeof(*entry) && entry->version==1 && rp_slot_name(image,entry->name)==length &&
        !memcmp(entry->name,name,(size_t)length+1) && !memcmp(entry->source_digest,PyBytes_AS_STRING(digest),32) &&
        rp_slot_executable(image,(const void*)(uintptr_t)entry->body) && rp_slot_schema(image,entry);
}
static ArtifactOwner *rp_slot_owner(HMODULE image){
    if(!(ArtifactOwnerType.tp_flags & Py_TPFLAGS_READY) && PyType_Ready(&ArtifactOwnerType)<0)return NULL;
    ArtifactOwner *owner=PyObject_GC_New(ArtifactOwner,&ArtifactOwnerType);
    if(!owner)return NULL;
    owner->image=image;owner->resources=NULL;if(image)++rploader_events.artifact_owners_live;PyObject_GC_Track(owner);
    return owner;
}
static PyObject *rp_slot_make(HMODULE image,PyObject *parent,const RecompylerBufferEntryV1 *selected){
    ArtifactOwner *owner=rp_slot_owner(parent?NULL:image);
    if(!owner){if(!parent)rploader_release_image(image);return NULL;}
    RPBufferSlot *slot=PyMem_Malloc(sizeof(*slot));PyObject *result=NULL,*capsule=NULL;
    if(!slot){PyErr_NoMemory();goto done;}
    *slot=(RPBufferSlot){0};slot->body=selected->body;slot->schema_size=selected->result_schema_size;
    if(slot->schema_size)memcpy(slot->schema,selected->result_schema,slot->schema_size);
    capsule=PyCapsule_New(slot,rp_slot_capsule,rp_slot_free);
    if(!capsule){PyMem_Free(slot);goto done;}
    owner->resources=parent?PyTuple_Pack(2,parent,capsule):Py_NewRef(capsule);
    if(owner->resources)result=PyCFunction_NewEx(&rp_slot_method,(PyObject*)owner,NULL);
 done:
    Py_XDECREF(capsule);Py_DECREF(owner);return result;
}
static PyObject *rploader_open_heap_image(PyObject *module,PyObject *filename){
    if(PyInterpreterState_GetID(PyInterpreterState_Get())!=0){PyErr_SetString(PyExc_RuntimeError,"native images require main interpreter");return NULL;}
    HMODULE image=load_image(filename);
    if(!image){if(PyErr_Occurred())return NULL;Py_RETURN_NONE;}
    const RecompylerBufferArtifactV1 *manifest=rp_slot_manifest(image);
    if(!manifest){rploader_release_image(image);Py_RETURN_NONE;}
    ArtifactOwner *owner=rp_slot_owner(image);
    if(!owner){rploader_release_image(image);return NULL;}
    owner->resources=PyCapsule_New((void*)manifest,rp_image_capsule,NULL);
    if(!owner->resources){Py_DECREF(owner);return NULL;}
    return (PyObject*)owner;
}
static PyObject *rploader_bind_heap_kernel(PyObject *module,PyObject *args){
    PyObject *parent,*index,*name,*digest;const char *text;Py_ssize_t length;
    if(!PyArg_UnpackTuple(args,"bind_heap_kernel",4,4,&parent,&index,&name,&digest))return NULL;
    if(rp_slot_arguments(name,digest,&text,&length)<0)return NULL;
    if(!PyLong_CheckExact(index)){PyErr_SetString(PyExc_TypeError,"literal native slot index required");return NULL;}
    if(!Py_IS_TYPE(parent,&ArtifactOwnerType) || !((ArtifactOwner*)parent)->image || !((ArtifactOwner*)parent)->resources ||
       !PyCapsule_IsValid(((ArtifactOwner*)parent)->resources,rp_image_capsule)){
        PyErr_SetString(PyExc_TypeError,"canonical shared heap image required");return NULL;
    }
    size_t position=PyLong_AsSize_t(index);
    if(PyErr_Occurred()){if(PyErr_ExceptionMatches(PyExc_OverflowError)){PyErr_Clear();Py_RETURN_NONE;}return NULL;}
    ArtifactOwner *owner=(ArtifactOwner*)parent;
    const RecompylerBufferArtifactV1 *manifest=PyCapsule_GetPointer(owner->resources,rp_image_capsule);
    if(position>=manifest->entry_count)Py_RETURN_NONE;
    const RecompylerBufferEntryV1 *entry=manifest->entries+position;
    if(!rp_slot_selected(owner->image,entry,text,length,digest))Py_RETURN_NONE;
    return rp_slot_make(owner->image,parent,entry);
}
static PyObject *rploader_load_heap_kernel(PyObject *module,PyObject *args){
    PyObject *filename,*name,*digest;const char *text;Py_ssize_t length;
    if(!PyArg_UnpackTuple(args,"load_heap_kernel",3,3,&filename,&name,&digest))return NULL;
    if(rp_slot_arguments(name,digest,&text,&length)<0)return NULL;
    HMODULE image=load_image(filename);
    if(!image){if(PyErr_Occurred())return NULL;Py_RETURN_NONE;}
    const RecompylerBufferArtifactV1 *manifest=rp_slot_manifest(image);
    const RecompylerBufferEntryV1 *selected=NULL;
    if(manifest){
        int valid=1;
        for(size_t i=0;i<manifest->entry_count;i++){
            const RecompylerBufferEntryV1 *entry=manifest->entries+i;
            int size=rp_slot_name(image,entry->name);
            if(entry->struct_size!=sizeof(*entry) || entry->version!=1 || size<0 || !entry->body){valid=0;break;}
            if(size==length && !memcmp(entry->name,text,(size_t)length+1)){if(selected){valid=0;break;}selected=entry;}
        }
        if(!valid)selected=NULL;
    }
    if(!selected || !rp_slot_selected(image,selected,text,length,digest)){rploader_release_image(image);Py_RETURN_NONE;}
    return rp_slot_make(image,NULL,selected);
}
#endif
