#include "hb1.h"

#include <string.h>

bool hb1_is_frame(const char *line) {
    return line != NULL && strncmp(line, "HB1|", 4) == 0;
}

bool hb1_find(const char *line, const char *key, const char **value, size_t *len) {
    if (line == NULL || key == NULL || key[0] == '\0') return false;
    const size_t key_len = strlen(key);
    // A field starts after a '|' and its key ends at the first '='. The leading "HB1" has no '=' and is skipped.
    for (const char *p = strchr(line, '|'); p != NULL; p = strchr(p, '|')) {
        p++;
        if (strncmp(p, key, key_len) == 0 && p[key_len] == '=') {
            const char *v = p + key_len + 1;
            const char *end = strchr(v, '|');
            if (value != NULL) *value = v;
            if (len != NULL) *len = end != NULL ? (size_t)(end - v) : strlen(v);
            return true;
        }
    }
    return false;
}

bool hb1_get(const char *line, const char *key, char *out, size_t out_size) {
    if (out == NULL || out_size == 0) return false;
    out[0] = '\0';
    const char *value = NULL;
    size_t len = 0;
    if (!hb1_find(line, key, &value, &len)) return false;
    if (len >= out_size) len = out_size - 1;
    memcpy(out, value, len);
    out[len] = '\0';
    return true;
}

bool hb1_get_u32(const char *line, const char *key, unsigned long *out) {
    const char *value = NULL;
    size_t len = 0;
    if (!hb1_find(line, key, &value, &len) || len == 0 || len > 10) return false;
    unsigned long long n = 0;
    for (size_t i = 0; i < len; i++) {
        if (value[i] < '0' || value[i] > '9') return false;
        n = n * 10ULL + (unsigned long long)(value[i] - '0');
    }
    if (n > 0xFFFFFFFFULL) return false;
    if (out != NULL) *out = (unsigned long)n;
    return true;
}

void hb1_sanitize(char *text) {
    if (text == NULL) return;
    for (char *p = text; *p != '\0'; p++) {
        if (*p == '|') *p = '/';
        else if (*p == '\r' || *p == '\n') *p = ' ';
    }
}
