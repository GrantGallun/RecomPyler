// Locale-independent double conversion for the interpreter-free launcher.
// Keep the C boundary in raw slot bits, including the sign of zero.
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstring>

extern "C" int rc_parse_double(const wchar_t *text, int64_t *bits) {
    char decimal[128];
    char *end = decimal;
    if (*text == L'+') {
        ++text;
        if (*text == L'-' || *text == L'+') return 0;
    }
    for (; *text; ++text) {
        if (end == decimal + sizeof(decimal) || *text > 127) return 0;
        *end++ = static_cast<char>(*text);
    }
    double value;
    auto parsed = std::from_chars(decimal, end, value, std::chars_format::general);
    if (parsed.ec != std::errc{} || parsed.ptr != end || !std::isfinite(value)) return 0;
    std::memcpy(bits, &value, sizeof(value));
    return 1;
}

extern "C" int rc_format_double(int64_t bits, char *output, int precision) {
    double value;
    std::memcpy(&value, &bits, sizeof(value));
    // Ordinary arithmetic on finite arguments may produce infinity or
    // NaN. Python prints every NaN as "nan", regardless of its sign.
    if (std::isnan(value)) {
        std::memcpy(output, "nan", 4);
        return 1;
    }
    if (std::isinf(value)) {
        if (std::signbit(value)) std::memcpy(output, "-inf", 5);
        else std::memcpy(output, "inf", 4);
        return 1;
    }
    if (precision >= 0) {
        // At most 309 integer digits, sign, point, 17 decimals and NUL.
        if (precision > 17) return 0;
        auto fixed = std::to_chars(output, output + 335, value, std::chars_format::fixed, precision);
        if (fixed.ec != std::errc{}) return 0;
        *fixed.ptr = 0;
        return 1;
    }
    // Request the shortest round-tripping significand independently of
    // the format threshold. Python switches at exponents -5 and +16.
    char scientific[32];
    auto result = std::to_chars(scientific, scientific + sizeof(scientific),
                                std::fabs(value), std::chars_format::scientific);
    if (result.ec != std::errc{}) return 0;
    char digits[17];
    int count = 0;
    char *e = scientific;
    for (; e != result.ptr && *e != 'e'; ++e) {
        if (*e == '.') continue;
        if (count == 17) return 0;
        digits[count++] = *e;
    }
    if (!count || result.ptr - e < 4) return 0;
    int exponent = 0;
    for (char *p = e + 2; p < result.ptr; ++p) exponent = exponent * 10 + *p - '0';
    if (e[1] == '-') exponent = -exponent;

    // Maximum output is 25 characters plus NUL. The caller supplies 32.
    char *out = output;
    if (std::signbit(value)) *out++ = '-';
    if (exponent < -4 || exponent >= 16) {
        for (char *p = scientific; p != result.ptr; ++p) *out++ = *p;
    } else if (exponent < 0) {
        *out++ = '0';
        *out++ = '.';
        for (int i = -1; i > exponent; --i) *out++ = '0';
        for (int i = 0; i < count; ++i) *out++ = digits[i];
    } else {
        for (int i = 0; i <= exponent; ++i) *out++ = i < count ? digits[i] : '0';
        *out++ = '.';
        if (exponent + 1 >= count) *out++ = '0';
        for (int i = exponent + 1; i < count; ++i) *out++ = digits[i];
    }
    *out = '\0';
    return 1;
}

extern "C" int rc_hex_double(int64_t bits, char *output) {
    // Binary64 stores exactly 13 hexadecimal fraction digits. CPython
    // keeps every digit, even for subnormals, except for signed zeros.
    uint64_t raw = static_cast<uint64_t>(bits);
    int biased = static_cast<int>((raw >> 52) & 0x7ff);
    if (biased == 0x7ff) return rc_format_double(bits, output, -1);
    char *out = output;
    if (raw >> 63) *out++ = '-';
    if (!(raw << 1)) {
        std::memcpy(out, "0x0.0p+0", sizeof("0x0.0p+0"));
        return 1;
    }
    std::memcpy(out, biased ? "0x1." : "0x0.", 4);
    out += 4;
    for (int shift = 48; shift >= 0; shift -= 4)
        *out++ = "0123456789abcdef"[(raw >> shift) & 15];
    *out++ = 'p';
    int power = biased ? biased - 1023 : -1022;
    if (power >= 0) *out++ = '+';
    auto exponent = std::to_chars(out, output + 31, power);
    if (exponent.ec != std::errc{}) return 0;
    *exponent.ptr = '\0';
    return 1;
}
