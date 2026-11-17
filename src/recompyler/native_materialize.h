#ifndef RECOMPYLER_NATIVE_MATERIALIZE_H
#define RECOMPYLER_NATIVE_MATERIALIZE_H
/* Raw numeric/list graph conversion only. This is not source admission.
 * Snapshot native backing before Python allocations can run GC callbacks.
 * Keep newly allocated lists untracked until the entire graph is initialized. */
#include <stdint.h>
#include <string.h>

typedef struct {
    int64_t handle;
    Py_ssize_t length, data;
    int level, state;
    PyObject *value;
} RPMNode;
typedef struct {
    unsigned char *bytes;
    Py_ssize_t slots, count, capacity, table_capacity;
    RPMNode *nodes;
    Py_ssize_t *table;
    char schema[32];
    int depth;
} RPMGraph;

static int rpm_invalid(const char *message){PyErr_SetString(PyExc_ValueError,message);return -1;}
static int64_t rpm_int(RPMGraph *graph,Py_ssize_t slot){
    int64_t value;memcpy(&value,graph->bytes+8*slot,8);return value;
}
static size_t rpm_hash(int64_t handle){return (size_t)((uint64_t)handle*UINT64_C(11400714819323198485));}
static Py_ssize_t rpm_lookup(RPMGraph *graph,int64_t handle){
    if(!graph->table_capacity)return -1;
    size_t mask=(size_t)graph->table_capacity-1,index=rpm_hash(handle)&mask;
    while(graph->table[index]){
        Py_ssize_t found=graph->table[index]-1;
        if(graph->nodes[found].handle==handle)return found;
        index=(index+1)&mask;
    }
    return -1;
}
static Py_ssize_t rpm_add(RPMGraph *graph,int64_t handle,int level,Py_ssize_t length,Py_ssize_t data){
    if(graph->count==graph->capacity){
        if(graph->capacity>PY_SSIZE_T_MAX/2/(Py_ssize_t)sizeof(RPMNode)){PyErr_NoMemory();return -1;}
        Py_ssize_t capacity=graph->capacity?graph->capacity*2:16;
        RPMNode *nodes=PyMem_Realloc(graph->nodes,(size_t)capacity*sizeof(RPMNode));
        if(!nodes){PyErr_NoMemory();return -1;}
        graph->nodes=nodes;graph->capacity=capacity;
    }
    if(!graph->table_capacity || graph->count+1>graph->table_capacity/2){
        if(graph->table_capacity>PY_SSIZE_T_MAX/2/(Py_ssize_t)sizeof(Py_ssize_t)){PyErr_NoMemory();return -1;}
        Py_ssize_t capacity=graph->table_capacity?graph->table_capacity*2:32;
        Py_ssize_t *table=PyMem_Calloc((size_t)capacity,sizeof(Py_ssize_t));
        if(!table){PyErr_NoMemory();return -1;}
        for(Py_ssize_t i=0;i<graph->count;i++){
            size_t slot=rpm_hash(graph->nodes[i].handle)&((size_t)capacity-1);
            while(table[slot])slot=(slot+1)&((size_t)capacity-1);
            table[slot]=i+1;
        }
        PyMem_Free(graph->table);graph->table=table;graph->table_capacity=capacity;
    }
    Py_ssize_t result=graph->count++;
    graph->nodes[result]=(RPMNode){handle,length,data,level,1,NULL};
    size_t slot=rpm_hash(handle)&((size_t)graph->table_capacity-1);
    while(graph->table[slot])slot=(slot+1)&((size_t)graph->table_capacity-1);
    graph->table[slot]=result+1;
    return result;
}
static int rpm_schema(RPMGraph *graph,PyObject *shape){
    while(1){
        if(graph->depth==32)return rpm_invalid("native heap result schema is too deep");
        int level=graph->depth++;
        if(PyUnicode_CheckExact(shape)){
            if(PyUnicode_CompareWithASCIIString(shape,"f")==0)graph->schema[level]='f';
            else if(PyUnicode_CompareWithASCIIString(shape,"i")==0)graph->schema[level]='i';
            else if(PyUnicode_CompareWithASCIIString(shape,"b")==0)graph->schema[level]='b';
            else return rpm_invalid("unsupported native heap scalar kind");
            return 0;
        }
        if(!PyTuple_CheckExact(shape)){
            PyErr_SetString(PyExc_TypeError,"exact tuple or scalar string result schema required");return -1;
        }
        if(PyTuple_GET_SIZE(shape)!=2)return rpm_invalid("native heap list schema requires two items");
        PyObject *kind=PyTuple_GET_ITEM(shape,0);
        if(!PyUnicode_CheckExact(kind)){
            PyErr_SetString(PyExc_TypeError,"exact list kind string required");return -1;
        }
        if(PyUnicode_CompareWithASCIIString(kind,"list")!=0)return rpm_invalid("unsupported native heap container kind");
        graph->schema[level]='L';shape=PyTuple_GET_ITEM(shape,1);
    }
}
static int rpm_validate(RPMGraph *graph,int64_t handle,int level){
    if(handle<0 || handle>=graph->slots)return rpm_invalid("native heap result handle is out of bounds");
    if(graph->schema[level]!='L'){
        if(graph->schema[level]=='b' && rpm_int(graph,(Py_ssize_t)handle)!=0 && rpm_int(graph,(Py_ssize_t)handle)!=1)
            return rpm_invalid("native heap bool payload is not zero or one");
        return 0;
    }
    Py_ssize_t found=rpm_lookup(graph,handle);
    if(found>=0){
        if(graph->nodes[found].level!=level || graph->nodes[found].state!=2)
            return rpm_invalid("native heap cycle or incompatible typed alias");
        return 0;
    }
    if(handle>graph->slots-3)return rpm_invalid("native heap list header is out of bounds");
    int64_t length=rpm_int(graph,(Py_ssize_t)handle),capacity=rpm_int(graph,(Py_ssize_t)handle+1);
    int64_t data=rpm_int(graph,(Py_ssize_t)handle+2);
    if(length<0 || capacity<length || data<0 || data>graph->slots || capacity>graph->slots-data)
        return rpm_invalid("native heap list storage is out of bounds");
    Py_ssize_t index=rpm_add(graph,handle,level,(Py_ssize_t)length,(Py_ssize_t)data);
    if(index<0)return -1;
    for(Py_ssize_t i=0;i<(Py_ssize_t)length;i++){
        if(graph->schema[level+1]=='L'){
            if(rpm_validate(graph,rpm_int(graph,(Py_ssize_t)data+i),level+1)<0)return -1;
        }else if(graph->schema[level+1]=='b'){
            int64_t value=rpm_int(graph,(Py_ssize_t)data+i);
            if(value!=0 && value!=1)return rpm_invalid("native heap bool payload is not zero or one");
        }
    }
    /* Recursive insertion can realloc nodes; retain only an index across it. */
    graph->nodes[index].state=2;return 0;
}
static PyObject *rpm_scalar(RPMGraph *graph,Py_ssize_t slot,char kind){
    if(kind=='f'){
        double value;memcpy(&value,graph->bytes+8*slot,8);return PyFloat_FromDouble(value);
    }
    int64_t value=rpm_int(graph,slot);
    return kind=='b'?PyBool_FromLong((long)value):PyLong_FromLongLong(value);
}
static PyObject *rpm_build(RPMGraph *graph,int64_t handle){
    if(graph->schema[0]!='L')return rpm_scalar(graph,(Py_ssize_t)handle,graph->schema[0]);
    for(Py_ssize_t i=0;i<graph->count;i++){
        graph->nodes[i].value=PyList_New(graph->nodes[i].length);
        if(!graph->nodes[i].value)return NULL;
        PyObject_GC_UnTrack(graph->nodes[i].value);
    }
    for(Py_ssize_t i=0;i<graph->count;i++){
        RPMNode *node=graph->nodes+i;char child=graph->schema[node->level+1];
        for(Py_ssize_t j=0;j<node->length;j++){
            PyObject *value;
            if(child=='L'){
                Py_ssize_t index=rpm_lookup(graph,rpm_int(graph,node->data+j));
                if(index<0){rpm_invalid("validated native heap child disappeared");return NULL;}
                value=Py_NewRef(graph->nodes[index].value);
            }else value=rpm_scalar(graph,node->data+j,child);
            if(!value)return NULL;
            PyList_SET_ITEM(node->value,j,value);
        }
    }
    for(Py_ssize_t i=0;i<graph->count;i++)PyObject_GC_Track(graph->nodes[i].value);
    return Py_NewRef(graph->nodes[rpm_lookup(graph,handle)].value);
}
static void rpm_clear(RPMGraph *graph){
    for(Py_ssize_t i=0;i<graph->count;i++)Py_XDECREF(graph->nodes[i].value);
    PyMem_Free(graph->nodes);PyMem_Free(graph->table);PyMem_Free(graph->bytes);
}
static int rpm_views(PyObject *floats,PyObject *ints,Py_buffer *F,Py_buffer *I){
    if(!PyMemoryView_Check(floats) || !PyMemoryView_Check(ints)){
        PyErr_SetString(PyExc_TypeError,"paired native arena memoryviews required");return -1;
    }
    if(PyObject_GetBuffer(floats,F,PyBUF_FULL_RO)<0 || PyObject_GetBuffer(ints,I,PyBUF_FULL_RO)<0)return -1;
    PyObject *owner=PyMemoryView_GET_BASE(floats);
    if(!owner || !Py_IS_TYPE(owner,&RPArenaBufferType) || PyMemoryView_GET_BASE(ints)!=owner){
        PyErr_SetString(PyExc_TypeError,"matching native arena owners required");return -1;
    }
    RPArenaBuffer *arena=(RPArenaBuffer*)owner;
    if(arena->itemsize!=8 || arena->format[0]!='d' ||
       F->buf!=arena->data || I->buf!=arena->data || F->len!=arena->nbytes || I->len!=arena->nbytes ||
       F->itemsize!=8 || I->itemsize!=8 || F->ndim!=1 || I->ndim!=1 ||
       !F->format || strcmp(F->format,"d") || !I->format || strcmp(I->format,"q") ||
       !F->shape || !I->shape || F->shape[0]!=arena->count || I->shape[0]!=arena->count ||
       !F->strides || !I->strides || F->strides[0]!=8 || I->strides[0]!=8 || F->suboffsets || I->suboffsets){
        return rpm_invalid("full native float/int arena views required");
    }
    return 0;
}
/* Private raw program path: copy only the validated used prefix. Reentrant
 * GC can call the same program again, so no scratch pointer survives copying. */
static PyObject *rpm_private_result(const void *bytes,Py_ssize_t slots,int64_t handle,const char *schema,int depth){
    RPMGraph graph={0};PyObject *result=NULL;
    if(slots<=0 || slots>PY_SSIZE_T_MAX/8){rpm_invalid("invalid used native result arena");return NULL;}
    graph.slots=slots;graph.depth=depth;memcpy(graph.schema,schema,(size_t)depth);
    graph.bytes=PyMem_Malloc((size_t)slots*8);
    if(!graph.bytes)return PyErr_NoMemory();
    memcpy(graph.bytes,bytes,(size_t)slots*8);
    if(rpm_validate(&graph,handle,0)==0)result=rpm_build(&graph,handle);
    rpm_clear(&graph);return result;
}
static PyObject *rploader_materialize_heap(PyObject *module,PyObject *args){
    PyObject *floats,*ints,*number,*shape,*result=NULL;
    RPMGraph graph={0};Py_buffer F={0},I={0};
    if(!PyArg_UnpackTuple(args,"materialize_heap",4,4,&floats,&ints,&number,&shape))return NULL;
    if(!PyLong_CheckExact(number)){PyErr_SetString(PyExc_TypeError,"exact native heap handle int required");return NULL;}
    Py_ssize_t handle=PyLong_AsSsize_t(number);if(handle==-1 && PyErr_Occurred())return NULL;
    if(rpm_schema(&graph,shape)<0 || rpm_views(floats,ints,&F,&I)<0)goto done;
    graph.slots=F.len/8;graph.bytes=PyMem_Malloc((size_t)F.len);
    if(!graph.bytes){PyErr_NoMemory();goto done;}
    memcpy(graph.bytes,F.buf,(size_t)F.len);
    /* No later operation reads the views: callbacks may release or mutate them. */
    PyBuffer_Release(&F);PyBuffer_Release(&I);
    if(rpm_validate(&graph,handle,0)==0)result=rpm_build(&graph,handle);
 done:
    if(F.obj)PyBuffer_Release(&F);if(I.obj)PyBuffer_Release(&I);
    rpm_clear(&graph);return result;
}
#endif
