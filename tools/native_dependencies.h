/* The linked driver is valid only when the same local source files still
   win import lookup. This mirrors _native_link.py. No directory search or
   import hook runs inside the worker. Restrict relative names before I/O. */
static int rc_absent(const wchar_t *path) {
    if (GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES) return 0;
    DWORD error = GetLastError();
    return error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND;
}

static int rc_exact_file(const wchar_t *path, const wchar_t *leaf, int directory) {
    WIN32_FIND_DATAW info;
    HANDLE find = FindFirstFileW(path, &info);
    if (find == INVALID_HANDLE_VALUE) return 0;
    FindClose(find);
    return !wcscmp(leaf, info.cFileName) &&
           !(info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) &&
           !!(info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) == directory;
}

static int rc_module_absent(wchar_t *path, size_t root, const wchar_t *name) {
    const wchar_t *suffixes[] = {L"", L".py", L".pyc", L".pyd", L".cp314-win_amd64.pyd"};
    for (size_t i = 0; i < _countof(suffixes); i++) {
        if (swprintf_s(path + root, 4096 - root, L"%ls%ls", name, suffixes[i]) < 0 ||
            !rc_absent(path)) return 0;
    }
    return 1;
}

static int rc_link_file(wchar_t *path, size_t root, const BYTE *name, size_t size,
                        BYTE *buffer, DWORD *total, BYTE *digest) {
    /* An authenticated absence dependency. Recheck the script directory
       on every hit, including resident hits and identical sources elsewhere.
       The release ABI binds the bundled module. Its optional provider must
       also stay absent. The manifest uses an empty file body for this edge. */
    /* A packed list of top-level import names. Only the ASCII identifier
       subset enters the path, and the manifest binds the whole list. */
    if (size > 2 && size <= 512 && !memcmp(name, "!+", 2)) {
        if (root + 64 >= 4096) return 0;
        wchar_t module[40];
        size_t length = 0;
        for (size_t i = 2; i <= size; i++) {
            BYTE ch = i == size ? '.' : name[i];
            if (ch == '.') {
                if (!length) return 0;
                module[length] = 0;
                if (!rc_module_absent(path, root, module)) return 0;
                length = 0;
            } else {
                if (length + 1 >= _countof(module) ||
                    !(ch == '_' || (ch >= 'a' && ch <= 'z') ||
                      (length && ch >= '0' && ch <= '9'))) return 0;
                module[length++] = ch;
            }
        }
        return BCryptHash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0, buffer, 0, digest, 32) == 0;
    }
    int counters = size == 12 && !memcmp(name, "!collections", 12);
    int annotations = size == 11 && !memcmp(name, "!__future__", 11);
    int decimal = size == 8 && !memcmp(name, "!decimal", 8);
    if (decimal || annotations || counters || (size == 8 && !memcmp(name, "!hashlib", 8))) {
        if (root + 64 >= 4096) return 0;
        const wchar_t *hash_modules[] = {L"hashlib", L"_hashlib"};
        const wchar_t *count_modules[] = {L"collections", L"keyword", L"operator", L"reprlib", L"__future__"};
        const wchar_t *decimal_modules[] = {L"collections", L"keyword", L"operator", L"reprlib",
                                            L"decimal", L"_decimal", L"numbers"};
        const wchar_t **modules = decimal ? decimal_modules : (annotations || counters) ? count_modules : hash_modules;
        size_t count = decimal ? _countof(decimal_modules) : annotations ? _countof(count_modules) :
                       counters ? _countof(count_modules) - 1 : _countof(hash_modules);
        for (size_t i = 0; i < count; i++)
            if (!rc_module_absent(path, root, modules[i])) return 0;
        return BCryptHash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0, buffer, 0, digest, 32) == 0;
    }
    if (size < 4 || size > 512 || root + size + 64 >= 4096 ||
        memcmp(name + size - 3, ".py", 3)) return 0;
    wchar_t *at = path + root, *leaf = at;
    for (size_t i = 0; i < size - 3; ++i) {
        BYTE ch = name[i];
        if (ch == '/') {
            if (leaf == at) return 0;
            *at = 0;
            if (!rc_exact_file(path, leaf, 1)) return 0;
            *at++ = L'\\';
            leaf = at;
        } else if (ch == '_' || (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') ||
                   (at != leaf && ch >= '0' && ch <= '9')) {
            *at++ = ch;
        } else return 0;
    }
    if (leaf == at) return 0;
    *at = 0;
    int package = !wcscmp(leaf, L"__init__");
    if (!package && !rc_absent(path)) return 0;  /* a package could shadow the file */
    /* CPython 3.14 release extension_suffixes() on this Windows x64 target. */
    wcscpy(at, L".cp314-win_amd64.pyd");
    if (!rc_absent(path)) return 0;
    wcscpy(at, L".pyd");
    if (!rc_absent(path)) return 0;
    wchar_t alternate[4096];
    *at = 0;
    if (swprintf_s(alternate, _countof(alternate), L"%.*ls__pycache__\\%ls.cpython-314.pyc",
                   (int)(leaf - path), path, leaf) < 0 || !rc_absent(alternate)) return 0;
    wcscpy(at, L".py");
    DWORD length;
    if (!rc_exact_file(path, leaf, 0) ||
        !rc_read_file(path, buffer, 262144, &length) || length > (1u << 20) - *total) return 0;
    *total += length;
    return BCryptHash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0, buffer, length, digest, 32) == 0;
}

/* RPL1 is followed by sorted NUL-terminated dependency names. The
   authenticated digest of that manifest binds names, order and count.
   Include every package initializer, including empty files. */
static int rc_graph_key(const wchar_t *script, const RcPlan *plan, BYTE *buffer, BYTE *key) {
    /* A different host may share this cache. Never assume it has the
       planner's import environment when user startup hooks can run. */
    if (!rc_enabled(L"PYTHONNOUSERSITE", L'1')) return 0;
    const wchar_t *custom[] = {L"PYTHONSAFEPATH", L"PYTHONCASEOK", L"PYTHONPYCACHEPREFIX",
                               L"PYTHONPLATLIBDIR"};
    for (int i = 0; i < _countof(custom); ++i)
        if (GetEnvironmentVariableW(custom[i], NULL, 0)) return 0;
    wchar_t path[4096], *base;
    DWORD n = GetFullPathNameW(script, _countof(path), path, &base);
    if (!n || n >= _countof(path) || !base) return 0;
    DWORD attrs = GetFileAttributesW(path);
    if (attrs == INVALID_FILE_ATTRIBUTES || (attrs & FILE_ATTRIBUTE_REPARSE_POINT)) return 0;
    *base = 0;
    attrs = GetFileAttributesW(path);
    if (attrs == INVALID_FILE_ATTRIBUTES || (attrs & FILE_ATTRIBUTE_REPARSE_POINT)) return 0;
    BYTE material[32 * (2 + 16)];
    memcpy(material, plan->key, 32);
    memcpy(material + 32, plan->dependencies.pbData, 32);
    DWORD used = 64, total = 0;
    const BYTE *p = plan->dependencies.pbData + 36;
    const BYTE *end = plan->dependencies.pbData + plan->dependencies.cbData;
    while (p < end) {
        const BYTE *zero = memchr(p, 0, end - p);
        if (!zero || used == sizeof(material) ||
            !rc_link_file(path, base - path, p, zero - p, buffer, &total, material + used)) return 0;
        used += 32;
        p = zero + 1;
    }
    return used > 64 &&
           BCryptHash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0, material, used, key, 32) == 0;
}
