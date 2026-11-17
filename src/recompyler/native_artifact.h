/* OS-linked artifact contract; pointer fields are relocated by the platform linker.
 * Trusted build output only. A matching stamp is compatibility, not authentication. */
#ifndef RECOMPYLER_NATIVE_ARTIFACT_H
#define RECOMPYLER_NATIVE_ARTIFACT_H
#include <Python.h>
#include <stdint.h>
#define RECOMPYLER_ARTIFACT_VERSION 1
/* bind returns a new resource owner, or NULL with an exception. It may allocate
 * native guards from the canonical modules but must not retain the function.
 * Tables/constants/deopt metadata stay in the DLL and/or returned resources.
 * No compiler/analysis import or runtime relocation/linking is permitted. */
typedef PyObject *(*RecompylerBindV1)(PyObject *function,PyObject *entry_module,PyObject *heap_module);
typedef struct {
    uint32_t struct_size,entry_offset;
    size_t branch_count;
    const uint32_t *branch_pcs;
} RecompylerFrameV1;
typedef struct {
    uint32_t struct_size,entry_abi;
    const char *name;
    unsigned char code_digest[32];
    void *body,*cold_body;
    RecompylerBindV1 bind;
    const RecompylerFrameV1 *frame;
} RecompylerEntryV1;
typedef struct {
    uint32_t struct_size,version;
    const char *runtime_stamp;
    size_t entry_count;
    const RecompylerEntryV1 *entries;
} RecompylerArtifactV1;
typedef const RecompylerArtifactV1 *(*RecompylerArtifactGetterV1)(void);
/* Raw leaves share the image/stamp/owner, but have no Python source entry.
 * A process-local slot binds a descriptor after checking its expected digest.
 * The code pages remain untouched; these leaves cannot authorize installation. */
typedef int64_t (*RecompylerBufferBodyV1)(double*,int64_t,int64_t*,int64_t,int64_t*,int64_t,uint8_t*,int64_t);
typedef struct {
    uint32_t struct_size,version;
    const char *name;
    unsigned char source_digest[32];
    RecompylerBufferBodyV1 body;
    uint32_t result_schema_size;
    const char *result_schema; /* optional closed list code: L* then f/i/b */
} RecompylerBufferEntryV1;
typedef struct {
    uint32_t struct_size,version;
    const char *runtime_stamp;
    size_t entry_count;
    const RecompylerBufferEntryV1 *entries;
} RecompylerBufferArtifactV1;
typedef const RecompylerBufferArtifactV1 *(*RecompylerBufferGetterV1)(void);

/* Canonical callback_free_owner returns this loader-owned object for ABI4.
 * The borrowed resources field is valid until entry retirement; tail-transfer
 * to the canonical pinned cold helper before callbacks/owner retirement. */
typedef struct {
    PyObject_HEAD
    void *image;
    PyObject *resources;
} RecompylerOwnerV1;
static inline PyObject *Recompyler_ResourcesV1(PyObject *owner){
    return ((RecompylerOwnerV1*)owner)->resources;
}
/* Export Recompyler_ArtifactV1 with C linkage. ABI5 uses the canonical pinned
 * five-argument VectorBody dispatcher. ABI4 uses certified callback-free direct
 * vectorcall with canonical guards and musttail saved/cold transfer. ABI4 bodies
 * must use the canonical owner/guard/cold addresses from entry_module; these
 * ABI3 uses the canonical real-frame JIT executor installer and frame metadata.
 * These contracts are identical to existing ir._entry_native, never a new registry. */
#endif
