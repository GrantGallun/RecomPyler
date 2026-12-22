/* The adapter and the standalone launcher share the per-user recipe format.
   The caller owns the library handle and releases successful output with LocalFree. */
#pragma once
static BOOL rc_st_recipe_crypt(HMODULE crypt, DATA_BLOB *input, BYTE key[32],
                               int writing, DATA_BLOB *out) {
    DATA_BLOB entropy = {32, key};
    BOOL ok;
    if (writing) {
        typedef BOOL (WINAPI *Seal)(DATA_BLOB *, LPCWSTR, DATA_BLOB *, PVOID,
                                    CRYPTPROTECT_PROMPTSTRUCT *, DWORD, DATA_BLOB *);
        Seal seal = (Seal)GetProcAddress(crypt, "CryptProtectData");
        ok = seal && seal(input, NULL, &entropy, NULL, NULL, CRYPTPROTECT_UI_FORBIDDEN, out);
    } else {
        typedef BOOL (WINAPI *Open)(DATA_BLOB *, LPWSTR *, DATA_BLOB *, PVOID,
                                    CRYPTPROTECT_PROMPTSTRUCT *, DWORD, DATA_BLOB *);
        Open unseal = (Open)GetProcAddress(crypt, "CryptUnprotectData");
        ok = unseal && unseal(input, NULL, &entropy, NULL, NULL, CRYPTPROTECT_UI_FORBIDDEN, out);
    }
    return ok;
}
